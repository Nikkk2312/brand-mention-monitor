"""Build the alert text and send it to Telegram and, optionally, Slack.

The send functions return (sent, reason). They never raise for a network
failure and the reason never holds the bot token or the webhook address, so a
failed send cannot print a secret or stop the run before the state is saved.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import requests

ORDER = {"negative": 0, "positive": 1, "neutral": 2}
TELEGRAM_LIMIT = 3900  # Telegram caps a message at 4096 characters
SLACK_LIMIT = 30000    # Slack cuts a webhook message off at 40000


def in_quiet_hours(now: datetime, quiet: dict | None) -> bool:
    """quiet = {timezone, start, end} in whole hours. Handles windows that cross midnight."""
    if not quiet or quiet.get("start") is None or quiet.get("end") is None:
        return False
    tz = ZoneInfo(quiet.get("timezone", "UTC"))
    hour = now.astimezone(tz).hour
    start, end = int(quiet["start"]), int(quiet["end"])
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def display_title(mention: dict) -> str:
    """The title on one line. A comment has no title, so the start of its text stands in.

    Google News ends every headline with " - Publisher". The publisher is
    already shown as the source, so it is cut from the line (not from matching).
    """
    title = " ".join((mention.get("title") or (mention.get("text") or "")[:90] or "(no title)").split())
    publisher = " ".join(str(mention.get("author") or "").split())
    if publisher and str(mention.get("source", "")).startswith("Google News") and title.endswith(" - " + publisher):
        title = title[: -len(publisher) - 3].rstrip() or title
    return title


def format_message(mentions: list[dict], terms: list[str]) -> str:
    """Plain text alert. Negative mentions come first and carry a separate alert line."""
    ordered = sorted(mentions, key=lambda m: (ORDER.get(m.get("sentiment", "neutral"), 2), m.get("published", "")), reverse=False)
    negatives = [m for m in ordered if m.get("sentiment") == "negative"]
    noun = "mention" if len(mentions) == 1 else "mentions"
    lines = [f"{len(mentions)} new {noun} of {', '.join(terms)}"]
    if negatives:
        words = sorted({m.get("matched", "") for m in negatives if m.get("matched")})
        lines.append(f"ALERT: {len(negatives)} negative" + (f" (matched: {', '.join(words)})" if words else ""))
    lines.append("")
    for m in ordered:
        tag = m.get("sentiment", "neutral").upper()
        lines.append(f"[{tag}] {m.get('source', '')}: {display_title(m)}")
        if m.get("url"):
            lines.append(m["url"])
    return "\n".join(lines).strip()


def _failure(error: requests.RequestException) -> str:
    """A short reason for a failed request. Never str(error): that text holds the address, and the address holds the secret."""
    if isinstance(error, requests.Timeout):
        return "the request timed out"
    if isinstance(error, requests.ConnectionError):
        return "could not connect"
    return f"the request failed ({type(error).__name__})"


def _reply_text(response) -> str:
    return " ".join((response.text or "").split())[:200]


def send_telegram(token: str, chat_id: str, text: str, timeout: int = 20) -> tuple[bool, str]:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for chunk in _chunks(text, TELEGRAM_LIMIT):
        try:
            response = requests.post(url, json={"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True}, timeout=timeout)
        except requests.RequestException as error:
            return False, _failure(error)
        if not response.ok:
            return False, f"Telegram answered {response.status_code}: {_reply_text(response)}"
    return True, ""


def send_slack(webhook_url: str, text: str, timeout: int = 20) -> tuple[bool, str]:
    for chunk in _chunks(text, SLACK_LIMIT):
        try:
            response = requests.post(webhook_url, json={"text": chunk}, timeout=timeout)
        except requests.RequestException as error:
            return False, _failure(error)
        if not response.ok:
            return False, f"Slack answered {response.status_code}: {_reply_text(response)}"
    return True, ""


def _chunks(text: str, size: int) -> list[str]:
    """Split on line ends so no piece is longer than size. A single line longer than size is cut."""
    if len(text) <= size:
        return [text]
    out, current = [], ""
    for line in text.splitlines():
        while len(line) > size:
            if current:
                out.append(current)
                current = ""
            out.append(line[:size])
            line = line[size:]
        if len(current) + len(line) + 1 > size:
            out.append(current)
            current = ""
        current += line + "\n"
    if current.strip():
        out.append(current)
    return out
