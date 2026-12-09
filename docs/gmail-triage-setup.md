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
| `GMAIL_OAUTH_CLIENT_ID_2` | Google OAuth2 Client ID for `rajveer.marwah26@gmail.com` (or use `GMAIL_APP_PASSWORD_2`) |
| `GMAIL_OAUTH_CLIENT_SECRET_2` | Google OAuth2 Client Secret for `rajveer.marwah26@gmail.com` |
| `GMAIL_OAUTH_REFRESH_TOKEN_2` | Google OAuth2 Refresh Token (`https://www.googleapis.com/auth/gmail.readonly` scope) |
| `GEMINI_API_KEY` | Google AI Studio / Gemini API key |
| `SLACK_WEBHOOK_URL` | Slack Incoming Webhook URL for your target digest channel |

> **Creating Gmail App Passwords:** Enable 2-Step Verification on the Google account, then go to **Google Account → Security → App passwords** and generate a password for "Mail".
>
> **Getting a `gmail.readonly` OAuth2 Refresh Token (for Account 2):**
> 1. In Google Cloud Console, enable the **Gmail API** and create an **OAuth Client ID** (Web application, redirect URI `https://developers.google.com/oauthplayground`).
> 2. Open [OAuth 2.0 Playground](https://developers.google.com/oauthplayground), click the gear icon → check **Use your own OAuth credentials**, and enter your Client ID & Client Secret.
> 3. Select scope `https://www.googleapis.com/auth/gmail.readonly`, authorize `rajveer.marwah26@gmail.com`, and exchange the authorization code for a **Refresh Token**.

## 2. Optional Variables (GitHub Variables or `.env`)
| Variable | Default | Description |
| :--- | :--- | :--- |
| `GMAIL_ACCOUNT_1` | `jasraj2626@gmail.com` | First Gmail address |
| `GMAIL_ACCOUNT_2` | `rajveer.marwah26@gmail.com` | Second Gmail address |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model ID |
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
