"""Gmail drafts through the official API: creates drafts, never sends them.

OAuth scope gmail.compose; the client secret and the token live in
02_automation/.secrets/ (git-ignored). The first run opens the browser to
authorize; later runs refresh the token on their own.
Setup: Google Cloud project + Gmail API + "Desktop app" OAuth client, its JSON
saved as .secrets/gmail_client_secret.json (see CLAUDE.md, "HN Radar").
"""

import base64
import os
import re
from email.message import EmailMessage
from pathlib import Path

import requests

SECRETS_DIR = Path(__file__).with_name(".secrets")
CLIENT_SECRET = SECRETS_DIR / "gmail_client_secret.json"
TOKEN = SECRETS_DIR / "gmail_token.json"
SCOPES = ["https://www.googleapis.com/auth/gmail.compose"]
DRAFTS_URL = "https://gmail.googleapis.com/gmail/v1/users/me/drafts"
TIMEOUT_S = 30

# plain "a@b.io" or HN-style "a [at] b [dot] io" / "(at)" / "{at}"
_AT = r"(?:@|\s*[\[({]at[\])}]\s*)"
_DOT = r"(?:\.|\s*[\[({]dot[\])}]\s*)"
EMAIL = re.compile(
    rf"([\w.+-]+){_AT}([\w-]+(?:{_DOT}[\w-]+)*{_DOT}[a-z]{{2,}})\b", re.IGNORECASE
)
DOT_WORD = re.compile(_DOT, re.IGNORECASE)


def find_email(text: str) -> str | None:
    """First contact address in a post, de-obfuscated; None if there is none."""
    match = EMAIL.search(text)
    if not match:
        return None
    user, domain = match.groups()
    return f"{user}@{DOT_WORD.sub('.', domain)}"


def raw_message(to: str | None, subject: str, body: str) -> str:
    """RFC 2822 message, base64url as the Gmail API wants it."""
    message = EmailMessage()
    if to:
        message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


def create_draft(
    session: requests.Session, to: str | None, subject: str, body: str
) -> str:
    """Draft id; RuntimeError if Gmail answers an error."""
    response = session.post(
        DRAFTS_URL,
        json={"message": {"raw": raw_message(to, subject, body)}},
        timeout=TIMEOUT_S,
    )
    if not response.ok:
        raise RuntimeError(f"gmail {response.status_code}: {response.text[:200]}")
    return response.json()["id"]


def save_token(token_json: str) -> None:
    """Owner-only folder and file (0700/0600): the token can write to your Gmail."""
    SECRETS_DIR.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(TOKEN, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        file.write(token_json)
    os.chmod(TOKEN, 0o600)  # a token written by an older run gets tightened too


def gmail_session() -> requests.Session:  # pragma: no cover - needs a browser
    """Authorized session; opens the OAuth consent page the first time."""
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import AuthorizedSession, Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    creds = (
        Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
        if TOKEN.exists()
        else None
    )
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError:
            # an OAuth app in "Testing" mode revokes refresh tokens after 7 days
            creds = None
    if not creds or not creds.valid:
        if not CLIENT_SECRET.exists():
            raise FileNotFoundError(f"OAuth client missing: {CLIENT_SECRET}")
        flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES)
        creds = flow.run_local_server(port=0)
    save_token(creds.to_json())
    return AuthorizedSession(creds)


def cached_session() -> requests.Session | None:  # pragma: no cover - needs a token
    """Authorized session from the saved token, or None: never opens a browser.

    For scheduled runs (followup.py from outbox.py): no token yet, or a refresh
    token Google revoked, means no Gmail today, not a task stuck on a consent page.
    """
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import AuthorizedSession, Request
    from google.oauth2.credentials import Credentials

    if not TOKEN.exists():
        return None
    creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError:
            return None
        save_token(creds.to_json())
    return AuthorizedSession(creds) if creds.valid else None
