"""CLI entrypoint and orchestration for dual-Gmail triage."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .classifier import EmailClassifier, GeminiClassifier, HeuristicClassifier
from .fixtures import build_dry_run_fixture_results
from .gmail_api import fetch_gmail_api_messages
from .gmail_imap import fetch_account_messages
from .models import (
    AccountConfig,
    AccountFetchResult,
    ClassificationTag,
    ClassifiedEmail,
    EmailMessage,
    TriageDigest,
)
from .slack import format_digest_messages, format_digest_payloads, get_run_period, post_to_slack
from .state import TriageState


def _load_dotenv_if_present(env_path: Path = Path(".env")) -> None:
    """Load key=value pairs from local .env without overwriting existing env vars."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _get_timezone(tz_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def _load_accounts_from_env() -> list[AccountConfig]:
    return [
        AccountConfig(
            label="jasraj2626",
            email=os.environ.get("GMAIL_ACCOUNT_1", "jasraj2626@gmail.com").strip(),
            app_password=os.environ.get("GMAIL_APP_PASSWORD_1", "").strip(),
            oauth_client_id=os.environ.get("GMAIL_OAUTH_CLIENT_ID_1", "").strip(),
            oauth_client_secret=os.environ.get("GMAIL_OAUTH_CLIENT_SECRET_1", "").strip(),
            oauth_refresh_token=os.environ.get("GMAIL_OAUTH_REFRESH_TOKEN_1", "").strip(),
        ),
        AccountConfig(
            label="rajveer.marwah26",
            email=os.environ.get("GMAIL_ACCOUNT_2", "rajveer.marwah26@gmail.com").strip(),
            app_password=os.environ.get("GMAIL_APP_PASSWORD_2", "").strip(),
            oauth_client_id=os.environ.get("GMAIL_OAUTH_CLIENT_ID_2", "").strip(),
            oauth_client_secret=os.environ.get("GMAIL_OAUTH_CLIENT_SECRET_2", "").strip(),
            oauth_refresh_token=os.environ.get("GMAIL_OAUTH_REFRESH_TOKEN_2", "").strip(),
        ),
    ]


def _build_classifier(*, dry_run: bool, use_fixtures: bool = False) -> EmailClassifier:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    vip_criteria = os.environ.get("VIP_CRITERIA", "").strip()
    if use_fixtures:
        return HeuristicClassifier()
    if api_key:
        return GeminiClassifier(api_key=api_key, model=model, vip_criteria=vip_criteria)
    if dry_run:
        return HeuristicClassifier()
    raise RuntimeError("GEMINI_API_KEY is required for live triage runs.")


def run_triage(
    *,
    dry_run: bool = False,
    state_path: Path | None = None,
    since_days: int | None = None,
    filter_keyword: str = "",
    title_override: str = "",
    save_state: bool = True,
    use_fixtures: bool | None = None,
    fetch_results_override: list[AccountFetchResult] | None = None,
    classifier_override: EmailClassifier | None = None,
) -> TriageDigest:
    """Execute a full dual-Gmail triage run and optionally deliver to Slack."""
    _load_dotenv_if_present()
    tz = _get_timezone(os.environ.get("TIMEZONE", "Asia/Kolkata"))
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(tz)
    lookback_hours = int(os.environ.get("LOOKBACK_HOURS", "12"))
    max_body_chars = int(os.environ.get("MAX_BODY_CHARS", "3000"))

    resolved_state_path = state_path or Path(
        os.environ.get("TRIAGE_STATE_PATH", "state/triage_state.json")
    )
    state = TriageState() if not save_state else TriageState.load(resolved_state_path)

    should_use_fixtures = dry_run if use_fixtures is None else use_fixtures

    if should_use_fixtures and fetch_results_override is None:
        # Pre-seed duplicate fixture so --dry-run demonstrates deduplication without mutating live state.
        state.mark_processed(
            EmailMessage(
                account_label="jasraj2626",
                message_id="<msg-dup-1@example.com>",
                thread_id="thr-105",
                sender="notifications@github.com",
                subject="Already processed notification",
                received_at=now_utc,
                body_text="",
                is_unread=False,
            )
        )
        fetch_results = build_dry_run_fixture_results(now=now_utc)
    elif fetch_results_override is not None:
        fetch_results = fetch_results_override
    else:
        accounts = _load_accounts_from_env()
        explicit_since = (
            now_utc - timedelta(days=since_days) if since_days is not None else None
        )
        fetch_results = []
        for acct in accounts:
            since = explicit_since or state.get_checkpoint(acct.label, fallback_hours=lookback_hours)
            if acct.uses_oauth:
                fetch_results.append(
                    fetch_gmail_api_messages(acct, since=since, max_body_chars=max_body_chars)
                )
            else:
                fetch_results.append(
                    fetch_account_messages(
                        acct,
                        since=since,
                        max_body_chars=max_body_chars,
                        search_text=filter_keyword,
                    )
                )

    classifier = classifier_override or _build_classifier(
        dry_run=dry_run, use_fixtures=should_use_fixtures
    )

    account_errors: dict[str, str] = {}
    classified_items: list[ClassifiedEmail] = []
    filtered_items: list[ClassifiedEmail] = []
    filtered_count = 0
    skipped_duplicates = 0
    keyword_lower = filter_keyword.strip().lower()

    for result in fetch_results:
        if result.error:
            account_errors[result.account_label] = result.error
            print(f"[triage] account={result.account_label} status=error", file=sys.stderr)
            continue

        new_count = 0
        for msg in result.messages:
            if keyword_lower and keyword_lower not in f"{msg.sender}\n{msg.subject}\n{msg.body_text}".lower():
                continue
            if save_state and not state.should_process(msg):
                skipped_duplicates += 1
                continue
            classified = classifier.classify(msg)
            if save_state:
                state.mark_processed(msg)
            new_count += 1
            if classified.tag == ClassificationTag.IGNORE:
                filtered_count += 1
                filtered_items.append(classified)
            else:
                classified_items.append(classified)

        if save_state:
            state.set_checkpoint(result.account_label, now_utc)
        # Zero-PII logging: counts only, never subjects/senders/bodies.
        print(
            f"[triage] account={result.account_label} status=ok "
            f"fetched={len(result.messages)} new={new_count}"
        )

    digest = TriageDigest(
        run_at=now_local,
        run_period=get_run_period(now_local.hour),
        items=classified_items,
        account_errors=account_errors,
        filtered_count=filtered_count,
        filtered_items=filtered_items,
        title_override=title_override,
    )

    slack_payloads = format_digest_payloads(digest)
    slack_messages = [p["text"] for p in slack_payloads]
    print(
        f"[triage] summary actionable={sum(1 for i in classified_items if i.tag == ClassificationTag.ACTIONABLE)} "
        f"opportunity={sum(1 for i in classified_items if i.tag == ClassificationTag.GOOD_OPPORTUNITY)} "
        f"fyi={sum(1 for i in classified_items if i.tag == ClassificationTag.OPTIONAL_FYI)} "
        f"filtered={filtered_count} skipped_dups={skipped_duplicates} slack_chunks={len(slack_messages)}"
    )

    if dry_run:
        print("\n--- DRY-RUN SLACK DIGEST PREVIEW ---")
        for idx, chunk in enumerate(slack_messages, start=1):
            print(f"\n[Chunk {idx}/{len(slack_messages)}]\n{chunk}")
    else:
        webhook_url = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
        post_to_slack(webhook_url, slack_payloads)
        if save_state:
            state.save(resolved_state_path)

    return digest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dual-Gmail read-only triage and Slack digest.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print formatted Slack digest without posting to Slack or saving state.",
    )
    parser.add_argument(
        "--live-fetch",
        action="store_true",
        help="Fetch from real Gmail accounts even when --dry-run is set.",
    )
    parser.add_argument(
        "--since-days",
        type=int,
        default=None,
        help="Override lookback window in days (e.g. 14 for past 2 weeks + today).",
    )
    parser.add_argument(
        "--filter-keyword",
        type=str,
        default="",
        help="Optional case-insensitive keyword filter (e.g. Quotely).",
    )
    parser.add_argument(
        "--title",
        type=str,
        default="",
        help="Optional custom Slack digest header title.",
    )
    parser.add_argument(
        "--no-save-state",
        action="store_true",
        help="Do not read/write deduplication state (useful for ad-hoc backfill digests).",
    )
    parser.add_argument(
        "--state-path",
        type=Path,
        default=None,
        help="Override path to JSON deduplication state file.",
    )
    args = parser.parse_args(argv)

    run_triage(
        dry_run=args.dry_run,
        state_path=args.state_path,
        since_days=args.since_days,
        filter_keyword=args.filter_keyword,
        title_override=args.title,
        save_state=not args.no_save_state,
        use_fixtures=False if args.live_fetch else None,
    )
    return 0
