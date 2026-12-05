"""The secrets the monitor uses, and the care taken with them.

They come from the environment (GitHub Actions secrets) or, for a run on your
own machine, from a .env file in the folder you run from.

- Only the names in SETTINGS are read from a .env file. Every other line is
  ignored, so a stray or planted .env cannot set a proxy, a module path or
  anything else for the process.
- Nothing is written to the environment. The values are handed to the code
  that sends the alert and go nowhere else.
- A Telegram token and chat id go into a request address and body, so they are
  checked against the shape Telegram gives them before any request is made.
- A value is never printed. hide_secrets() cuts every one of them out of any
  text before it is shown, including errors that come back from a service.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import urlsplit

SETTINGS = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "SLACK_WEBHOOK_URL", "ANTHROPIC_API_KEY", "GEMINI_API_KEY")
HIDDEN = "[hidden]"

TELEGRAM_TOKEN = re.compile(r"[0-9]{3,20}:[A-Za-z0-9_\-]{20,100}")  # what BotFather hands out: digits, a colon, letters
TELEGRAM_CHAT = re.compile(r"-?[0-9]{1,20}|@[A-Za-z][A-Za-z0-9_]{3,40}")  # a number, or @channelname


def read_env_file(path: str | Path = ".env") -> dict[str, str]:
    """Return the settings in SETTINGS that a .env file gives a value for.

    Every other line in the file is ignored, and nothing is written to the
    environment. A file that is missing or cannot be read gives an empty dict.
    """
    found: dict[str, str] = {}
    try:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError):
        return found
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        if name.startswith("export "):
            name = name[len("export "):].strip()
        value = value.strip().strip('"').strip("'").strip()
        if name in SETTINGS and value:
            found[name] = value
    return found


def read_settings(env_file: str | Path = ".env") -> dict[str, str]:
    """The settings to use: the environment first, then the .env file. Only the names in SETTINGS, only those with a value."""
    from_file = read_env_file(env_file)
    settings = {}
    for name in SETTINGS:
        value = (os.environ.get(name) or "").strip() or from_file.get(name, "")
        if value:
            settings[name] = value
    return settings


def hide_secrets(text: str, settings: dict[str, str] | None) -> str:
    """Cut every secret value out of a piece of text before it is shown to anyone."""
    for name, value in (settings or {}).items():
        if not value:
            continue
        text = text.replace(value, HIDDEN)
        if name == "SLACK_WEBHOOK_URL":  # an error can quote the path without the host
            path = urlsplit(value).path
            if len(path) > 8:
                text = text.replace(path, HIDDEN)
    return text


def telegram_problem(token: str, chat_id: str) -> str:
    """Why the Telegram settings cannot be used, in plain words, without repeating them. Empty when they are fine."""
    if not TELEGRAM_TOKEN.fullmatch(token or ""):
        return "TELEGRAM_BOT_TOKEN does not look like a bot token (digits, a colon, then letters). Copy it again from BotFather."
    if not TELEGRAM_CHAT.fullmatch(chat_id or ""):
        return "TELEGRAM_CHAT_ID must be a number such as 123456789 or -1001234567890, or a channel name such as @mychannel."
    return ""


def slack_problem(webhook_url: str) -> str:
    """Why the Slack webhook cannot be used, without repeating it. Empty when it is fine."""
    try:
        parts = urlsplit(webhook_url or "")
    except ValueError:
        parts = None
    if parts is None or parts.scheme != "https" or not parts.hostname or any(char.isspace() for char in webhook_url):
        return "SLACK_WEBHOOK_URL must be the full https address Slack gave you, starting with https://hooks.slack.com/."
    return ""
