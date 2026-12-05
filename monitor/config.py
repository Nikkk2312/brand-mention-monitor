"""Read config.yaml, fill in defaults and check it before anything is fetched."""

from __future__ import annotations

from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from .errors import ConfigError

KNOWN_SOURCES = ("google_news", "reddit", "hacker_news")
DEFAULT_SOURCES = {"google_news": True, "reddit": False, "hacker_news": True}  # Reddit closed its public feeds
KNOWN_KEYS = ("terms", "sources", "limits", "classify", "notify", "quiet_hours", "state_file", "keep_days")
MAX_PER_SOURCE = 100


def _words(value, where: str, problems: list[str]) -> list[str]:
    """A list of words or phrases. One on its own is accepted and treated as a list of one. Blank entries are dropped."""
    if value is None:
        return []
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        value = [value]
    if isinstance(value, list) and all(isinstance(item, (str, int, float)) and not isinstance(item, bool) for item in value):
        return [str(item).strip() for item in value if str(item).strip()]
    problems.append(f"{where} must be a list of words or phrases")
    return []


def _block(data: dict, key: str, problems: list[str]) -> dict:
    value = data.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        problems.append(f"{key} must be a block of settings")
        return {}
    return value


def _flag(block: dict, key: str, default: bool, where: str, problems: list[str]) -> bool:
    value = block.get(key, default)
    if not isinstance(value, bool):
        problems.append(f"{where} must be true or false")
        return default
    return value


def _whole(value, low: int, high: int, where: str, problems: list[str], default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        problems.append(f"{where} must be a whole number from {low} to {high}")
        return default
    return value


def _has_zone_data() -> bool:
    try:
        ZoneInfo("Europe/London")
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


def check_config(data, name: str = "config.yaml") -> dict:
    """Return the settings with defaults filled in. Raises ConfigError naming every problem found.

    Things that are odd but not fatal (a setting the tool does not know) are
    returned under the "warnings" key for the caller to print.
    """
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError(f"{name} must be a list of settings such as 'terms:' and 'sources:'. See the config.yaml that ships with the tool.")
    problems: list[str] = []
    warnings: list[str] = []

    unknown = sorted(str(key) for key in data if key not in KNOWN_KEYS)
    if unknown:
        warnings.append(f"{name} has {'a setting' if len(unknown) == 1 else 'settings'} the tool does not use: {', '.join(unknown)}. Check the spelling.")

    terms = _block(data, "terms", problems)
    unknown = sorted(str(key) for key in terms if key not in ("include", "exclude", "strict_match"))
    if unknown:
        warnings.append(f"{name}: terms has {'a setting' if len(unknown) == 1 else 'settings'} the tool does not use: {', '.join(unknown)}. Check the spelling.")
    include = _words(terms.get("include"), "terms.include", problems)
    exclude = _words(terms.get("exclude"), "terms.exclude", problems)
    strict = _flag(terms, "strict_match", True, "terms.strict_match", problems)
    if not include and "terms.include must be a list of words or phrases" not in problems:
        problems.append("terms.include is empty, so there is nothing to watch. Add at least one phrase")

    sources_given = data.get("sources")
    if sources_given is None:
        sources = dict(DEFAULT_SOURCES)
    elif isinstance(sources_given, list) and all(isinstance(item, str) for item in sources_given):
        sources = {source: source in sources_given for source in KNOWN_SOURCES}
        strangers = sorted(set(sources_given) - set(KNOWN_SOURCES))
        if strangers:
            warnings.append(f"{name}: sources names {', '.join(strangers)}, which the tool does not have. It has {', '.join(KNOWN_SOURCES)}.")
    elif isinstance(sources_given, dict):
        sources = {}
        for source in KNOWN_SOURCES:
            sources[source] = _flag(sources_given, source, False, f"sources.{source}", problems)
        strangers = sorted(str(key) for key in sources_given if key not in KNOWN_SOURCES)
        if strangers:
            warnings.append(f"{name}: sources names {', '.join(strangers)}, which the tool does not have. It has {', '.join(KNOWN_SOURCES)}.")
    else:
        problems.append("sources must be a block such as 'google_news: true'")
        sources = {}
    if sources and not any(sources.values()):
        problems.append("every source is switched off under sources, so there is nothing to check")

    limits = _block(data, "limits", problems)
    per_source = _whole(limits.get("per_source", 25), 1, MAX_PER_SOURCE, "limits.per_source", problems, 25)

    classify = _block(data, "classify", problems)
    negative = _words(classify.get("negative"), "classify.negative", problems)
    positive = _words(classify.get("positive"), "classify.positive", problems)

    notify = _block(data, "notify", problems)
    telegram = _flag(notify, "telegram", True, "notify.telegram", problems)
    slack = _flag(notify, "slack", False, "notify.slack", problems)

    quiet = None
    quiet_given = data.get("quiet_hours")
    if quiet_given is not None and not isinstance(quiet_given, dict):
        problems.append("quiet_hours must be a block with timezone, start and end")
    elif quiet_given and (quiet_given.get("start") is not None or quiet_given.get("end") is not None):
        zone = quiet_given.get("timezone", "UTC")
        try:
            ZoneInfo(str(zone))
        except (ZoneInfoNotFoundError, ValueError, OSError):
            if _has_zone_data():
                problems.append(f"quiet_hours.timezone '{zone}' is not a time zone name. Use one such as Asia/Kolkata, Europe/London or UTC")
            else:  # Windows has no time zone list of its own
                problems.append("quiet_hours needs the time zone list, which this Python does not have. Run: python -m pip install tzdata")
        start = _whole(quiet_given.get("start"), 0, 23, "quiet_hours.start", problems, 0)
        end = _whole(quiet_given.get("end"), 0, 23, "quiet_hours.end", problems, 0)
        quiet = {"timezone": str(zone), "start": start, "end": end}

    state_file = data.get("state_file", "state/seen.json")
    if not isinstance(state_file, str) or not state_file.strip():
        problems.append("state_file must be a file path such as state/seen.json")
        state_file = "state/seen.json"
    keep_days = _whole(data.get("keep_days", 90), 1, 3650, "keep_days", problems, 90)

    if problems:
        raise ConfigError(f"{name} needs fixing: " + "; ".join(problems) + ".")
    return {
        "terms": {"include": include, "exclude": exclude, "strict_match": strict},
        "sources": sources,
        "limits": {"per_source": per_source},
        "classify": {"negative": negative, "positive": positive},
        "notify": {"telegram": telegram, "slack": slack},
        "quiet_hours": quiet,
        "state_file": state_file,
        "keep_days": keep_days,
        "warnings": warnings,
    }


def load_config(path: str | Path) -> dict:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise ConfigError(f"Config file not found: {path.as_posix()}. Pass --config with the path to your config.yaml.") from None
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"Could not read the config file {path.as_posix()}: {getattr(error, 'strerror', None) or type(error).__name__}.") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = f" near line {mark.line + 1}" if mark is not None else ""
        raise ConfigError(f"{path.name} is not valid YAML{where}. Check the indentation, the colons and that every bracket and quote is closed.") from None
    return check_config(data, path.name)
