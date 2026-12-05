"""The seen file: which mentions we already know about, and which were sent.

state/seen.json looks like:
{
  "version": 1,
  "seen": {
    "hn:41234567": {
      "first_seen": "2026-10-22T09:00:00+00:00",
      "notified": true,
      "title": "...",
      "sentiment": "neutral",
      "source": "Hacker News",
      "url": "https://news.ycombinator.com/item?id=41234567"
    }
  }
}

The source and the link are kept so that a mention held during quiet hours, or
one whose alert could not be sent, still goes out later with its link.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .errors import ConfigError
from .notify import display_title

VERSION = 1
KEPT_FIELDS = ("source", "url", "published", "matched")


def load_state(path: str | Path) -> dict:
    path = Path(path)
    if path.is_dir():
        raise ConfigError(f"The state file path {path.as_posix()} is a folder. Give a file such as state/seen.json.")
    if not path.exists():
        return {"version": VERSION, "seen": {}}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"Could not read the state file {path.as_posix()}: {getattr(error, 'strerror', None) or type(error).__name__}.") from None
    if not text.strip():
        return {"version": VERSION, "seen": {}}
    try:
        data = json.loads(text)
    except ValueError as error:
        line = getattr(error, "lineno", None)
        where = f" (line {line})" if line else ""
        raise ConfigError(
            f"The state file {path.as_posix()} is not valid JSON{where}. Restore it from git, or delete it to start again. "
            "Starting again means everything the sources show right now counts as new."
        ) from None
    if not isinstance(data, dict) or not isinstance(data.get("seen", {}), dict):
        raise ConfigError(f"The state file {path.as_posix()} is not in the expected shape. Restore it from git, or delete it to start again.")
    data.setdefault("version", VERSION)
    data.setdefault("seen", {})
    data["seen"] = {str(key): entry for key, entry in data["seen"].items() if isinstance(entry, dict)}
    return data


def save_state(state: dict, path: str | Path) -> None:
    """Write the file in one step, so a run that is cut short never leaves half a file behind."""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        scratch = path.with_name(path.name + ".tmp")
        with open(scratch, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(state, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(scratch, path)
    except OSError as error:
        raise ConfigError(f"Could not write the state file {path.as_posix()}: {error.strerror or type(error).__name__}.") from None


def new_mentions(mentions: list[dict], state: dict) -> list[dict]:
    """Mentions whose id is not in the seen file yet. Keeps the first copy of duplicate ids in one batch."""
    seen = state["seen"]
    out = []
    batch = set()
    for mention in mentions:
        if mention["id"] in seen or mention["id"] in batch:
            continue
        batch.add(mention["id"])
        out.append(mention)
    return out


def remember(mentions: list[dict], state: dict, notified: bool, now: datetime | None = None) -> None:
    now = now or datetime.now(timezone.utc)
    for mention in mentions:
        entry = state["seen"].get(mention["id"]) or {"first_seen": now.isoformat(timespec="seconds")}
        entry["notified"] = notified
        entry["title"] = display_title(mention)[:120]
        entry["sentiment"] = mention.get("sentiment", "neutral")
        for field in KEPT_FIELDS:
            if mention.get(field):
                entry[field] = mention[field]
        state["seen"][mention["id"]] = entry


def held_back(state: dict) -> list[str]:
    """Ids that were seen but not sent yet (for example during quiet hours)."""
    return [key for key, entry in state["seen"].items() if not entry.get("notified", True)]


def held_mentions(state: dict, skip: set[str] | None = None) -> list[dict]:
    """The held entries as mentions, ready to go into an alert with their source and link."""
    out = []
    for key in held_back(state):
        if skip and key in skip:
            continue
        entry = state["seen"][key]
        out.append(
            {
                "id": key,
                "title": entry.get("title", ""),
                "text": "",
                "sentiment": entry.get("sentiment", "neutral"),
                "matched": entry.get("matched", ""),
                "source": entry.get("source") or "Held from an earlier run",
                "url": entry.get("url", ""),
                "published": entry.get("published", ""),
            }
        )
    return out


def prune(state: dict, keep_days: int = 90, now: datetime | None = None) -> int:
    """Drop entries older than keep_days so the file stays small. Returns how many were dropped."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=keep_days)
    before = len(state["seen"])
    kept = {}
    for key, entry in state["seen"].items():
        try:
            first_seen = datetime.fromisoformat(str(entry.get("first_seen", "")))
        except ValueError:
            kept[key] = entry
            continue
        if first_seen.tzinfo is None:
            first_seen = first_seen.replace(tzinfo=timezone.utc)
        if first_seen >= cutoff or not entry.get("notified", True):
            kept[key] = entry
    state["seen"] = kept
    return before - len(kept)
