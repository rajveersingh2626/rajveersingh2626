# Dual-Gmail Triage & Slack Digest Setup

Automated, strictly read-only workflow that checks `jasraj2626@gmail.com` and `rajveer.marwah26@gmail.com` three times daily (**08:30, 13:30, 18:30 IST**), classifies new messages with Gemini, deduplicates across runs, and posts a structured Slack digest.

## Security & Privacy Design (Public Repo Safe)
- **Strictly Read-Only IMAP:** Uses `EXAMINE` (`readonly=True`) and `BODY.PEEK[]` so messages are never marked read, archived, deleted, or replied to.
- **Zero-PII CI Logs:** Workflow logs only print per-account counts and tag totals—never email subjects, senders, or bodies.
- **Private Deduplication State:** `state/triage_state.json` is persisted via `actions/cache` rather than committed to git.
- **Untrusted Input Isolation:** Email bodies are stripped of HTML/quotes/signatures, truncated (`MAX_BODY_CHARS=1500`), and wrapped in `<untrusted_email>` delimiters.

## 1. Required Credentials (GitHub Secrets)
Add these in **Settings → Secrets and variables → Actions → Secrets**:

| Secret | Description |
| :--- | :--- |
| `GMAIL_APP_PASSWORD_1` | 16-char Google App Password for `jasraj2626@gmail.com` |
| `GMAIL_APP_PASSWORD_2` | 16-char Google App Password for `rajveer.marwah26@gmail.com` |
| `GEMINI_API_KEY` | Google AI Studio / Gemini API key |
| `SLACK_WEBHOOK_URL` | Slack Incoming Webhook URL for your target digest channel |

> **Creating Gmail App Passwords:** Enable 2-Step Verification on each Google account, then go to **Google Account → Security → App passwords** and generate a password for "Mail".

## 2. Optional Variables (GitHub Variables or `.env`)
| Variable | Default | Description |
| :--- | :--- | :--- |
| `GMAIL_ACCOUNT_1` | `jasraj2626@gmail.com` | First Gmail address |
| `GMAIL_ACCOUNT_2` | `rajveer.marwah26@gmail.com` | Second Gmail address |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Gemini model ID |
| `TIMEZONE` | `Asia/Kolkata` | Schedule/display timezone |
| `VIP_CRITERIA` | *(empty)* | Optional custom VIP/opportunity rules |
| `LOOKBACK_HOURS` | `12` | First-run lookback window |
| `MAX_BODY_CHARS` | `1500` | Max sanitized body characters sent to Gemini |

## 3. Local Development & Dry-Run
```bash
cp .env.example .env
# Populate .env for live local runs, or run offline with fixtures:
python -m src.triage --dry-run
```

## 4. Running Tests
```bash
pip install -r requirements.txt
pytest
```
