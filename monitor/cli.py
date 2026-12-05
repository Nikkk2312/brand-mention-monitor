"""Command line entry point.

    python -m monitor demo                # the whole pipeline on saved replies: no network, nothing sent
    python -m monitor run                 # fetch, dedupe, classify, notify, save state
    python -m monitor run --dry-run       # same, but print the alert instead of sending it
    python -m monitor fetch --term "..."  # one off look at the sources, touches nothing
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import __version__
from .classify import classify_all, matches_terms
from .config import MAX_PER_SOURCE, check_config, load_config
from .errors import ConfigError
from .notify import display_title, format_message, in_quiet_hours, send_slack, send_telegram
from .settings import hide_secrets, read_settings, slack_problem, telegram_problem
from .sources import FETCHERS, SourceError, parse_google_news, parse_hn, parse_reddit
from .state import held_mentions, load_state, new_mentions, prune, remember, save_state

HERE = Path(__file__).resolve().parent.parent
FIXTURES = HERE / "tests" / "fixtures"
CLOSED_NOTE = "Reddit closed its public feeds in November 2026, so this source returns nothing now. Switch it off under sources in config.yaml."

# The demo watches the same fictional brand as the sample config and the saved replies.
DEMO_CONFIG = {
    "terms": {"include": ["Kestrel Systems", "Kestrel Fleet"], "exclude": ["kestrel bird", "falcon", "birdwatching"], "strict_match": True},
    "classify": {
        "negative": ["outage", "down", "scam", "lawsuit", "breach", "refund", "broken", "terrible", "worst", "complaint", "bug", "cancelled", "overcharged"],
        "positive": ["love", "great", "recommend", "excellent", "best", "impressed", "award", "launch", "partnership", "growth", "saved us"],
    },
}
DEMO_NOW = datetime(2026, 10, 22, 9, 0, tzinfo=timezone.utc)  # the saved replies are dated 19 to 21 Oct 2026


def collect(cfg: dict, terms: list[str] | None = None, fetchers: dict | None = None) -> tuple[list[dict], dict]:
    """Fetch every enabled source for every term. A source that fails is said and skipped, not fatal.

    Returns (mentions, tally). tally counts the source and term pairs that
    were asked and how many of them failed, so the caller can tell a quiet
    hour from an hour where nothing could be checked.
    """
    terms = terms or cfg["terms"]["include"]
    fetchers = fetchers if fetchers is not None else FETCHERS
    limit = int(cfg["limits"]["per_source"])
    exact = bool(cfg["terms"]["strict_match"])
    found: list[dict] = []
    tally = {"asked": 0, "failed": 0}
    closed: set[str] = set()
    for term in terms:
        for name, enabled in cfg["sources"].items():
            if not enabled or name not in fetchers:
                continue
            tally["asked"] += 1
            if name in closed:  # already refused in this run: do not ask again for the next term
                tally["failed"] += 1
                continue
            try:
                mentions = fetchers[name](term, limit, exact)
            except SourceError as error:
                tally["failed"] += 1
                if error.closed:
                    closed.add(name)
                    print(f"  {name}: {error}. {CLOSED_NOTE}")
                else:
                    print(f"  {name}: failed for '{term}' ({error})")
                continue
            except Exception as error:  # a reply in a shape nobody expected must not stop the other sources
                tally["failed"] += 1
                print(f"  {name}: failed for '{term}' (unexpected reply, {type(error).__name__})")
                continue
            print(f"  {name}: {len(mentions)} results for '{term}'")
            found.extend(mentions)
    return found, tally


def _too_old(mention: dict, cutoff: datetime) -> bool:
    """True when the source dates the mention before the cutoff. A mention with no date is kept."""
    try:
        published = datetime.fromisoformat(mention.get("published") or "")
    except ValueError:
        return False
    if published.tzinfo is None:
        published = published.replace(tzinfo=timezone.utc)
    return published < cutoff


def sift(found: list[dict], cfg: dict, state: dict, now: datetime) -> tuple[list[dict], list[dict], list[dict]]:
    """Return (relevant, fresh, old).

    relevant: holds an include term and no exclude term.
    fresh: relevant, not in the state file, and dated inside keep_days. Classified.
    old: relevant and unseen but dated before keep_days. Ids that old have been
    pruned from the state file, so without this an old article would count as
    new again every time it came back in the results.
    """
    terms = cfg["terms"]
    relevant, ids = [], set()
    for m in found:  # the same item can come back for two terms: count it once
        if m["id"] not in ids and matches_terms(m, terms["include"], terms["exclude"], strict=terms["strict_match"]):
            ids.add(m["id"])
            relevant.append(m)
    cutoff = now - timedelta(days=int(cfg["keep_days"]))
    unseen = new_mentions(relevant, state)
    old = [m for m in unseen if _too_old(m, cutoff)]
    fresh = classify_all([m for m in unseen if not _too_old(m, cutoff)], cfg["classify"])
    return relevant, fresh, old


def _summary(found, relevant, fresh, held, old, keep_days) -> str:
    line = f"  {len(found)} fetched, {len(relevant)} match the terms, {len(fresh)} new, {len(held)} held from earlier"
    if old:
        line += f", {len(old)} older than {keep_days} days left out"
    return line


def _state_path(args, cfg: dict) -> Path:
    """--state is taken as typed. A path from the config file is read from the folder the config file is in."""
    if args.state:
        return Path(args.state)
    path = Path(cfg["state_file"])
    return path if path.is_absolute() else Path(args.config).resolve().parent / path


def _shown(path: Path) -> str:
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def run(args) -> int:
    cfg = load_config(args.config)
    for warning in cfg["warnings"]:
        print(f"Note: {warning}", file=sys.stderr)
    settings = read_settings()
    state_path = _state_path(args, cfg)
    state = load_state(state_path)
    now = _now()
    terms = cfg["terms"]["include"]
    print(f"Checking {len(terms)} term(s) at {now.isoformat(timespec='minutes')}")

    found, tally = collect(cfg)
    relevant, fresh, old = sift(found, cfg, state, now)

    if args.llm and fresh:
        from .llm import llm_sentiment

        verdicts, note = llm_sentiment(fresh, terms, settings)
        if note:
            print(f"  {note}")
        for m in fresh:
            if m["id"] in verdicts:
                m["sentiment"] = verdicts[m["id"]]
                m["matched"] = "llm"

    # Anything held from an earlier quiet hour, or from a send that failed, goes out with this batch.
    held = held_mentions(state, skip={m["id"] for m in fresh})
    to_send = fresh + held
    print(_summary(found, relevant, fresh, held, old, cfg["keep_days"]))

    quiet = in_quiet_hours(now, cfg["quiet_hours"])
    unsent = False
    if not to_send:
        print("  Nothing new. No message sent.")
    elif args.dry_run:
        # A dry run prints at any hour. It records the new mentions as seen, so the next run does not
        # show them again. Held ones stay held: nothing was sent, so a real run still has to send them.
        when = " once quiet hours end" if quiet else ""
        print(f"  Dry run, this would be sent{when}:\n")
        print(format_message(to_send, terms))
        print()
        remember(fresh, state, notified=True, now=now)
    elif quiet:
        print(f"  Quiet hours, holding {len(to_send)} mention(s) until the next run outside them.")
        remember(fresh, state, notified=False, now=now)
    else:
        delivered = _send(cfg, settings, format_message(to_send, terms))
        unsent = not delivered
        if unsent:
            print(f"  The alert was not sent. {len(to_send)} mention(s) are held and go out with the next run that can send.")
        remember(to_send, state, notified=delivered, now=now)

    dropped = prune(state, int(cfg["keep_days"]), now=now)
    save_state(state, state_path)
    print(f"  State saved to {_shown(state_path)} ({len(state['seen'])} ids, {dropped} old ones pruned)")
    sys.stdout.flush()
    if tally["asked"] and tally["failed"] == tally["asked"]:
        print("Error: every source failed, so nothing could be checked this run.", file=sys.stderr)
        return 1
    if unsent:
        print("Error: the alert could not be sent. See the line above for the reason.", file=sys.stderr)
        return 1
    return 0


def _send(cfg: dict, settings: dict[str, str], text: str) -> bool:
    """Send the alert to every channel that is switched on and set up. True when it reached someone.

    With no channel set up at all, the alert is printed and counts as
    delivered: there is nowhere else for it to go, and holding it would only
    print it again on every run.
    """
    notify = cfg["notify"]
    channels = []
    broken = False
    if notify["telegram"]:
        token, chat = settings.get("TELEGRAM_BOT_TOKEN"), settings.get("TELEGRAM_CHAT_ID")
        if not token and not chat:
            print("  Telegram skipped: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are not set")
        elif not token or not chat:  # half set up: the alert must not be quietly dropped
            broken = True
            print(f"  Telegram skipped: {'TELEGRAM_CHAT_ID' if token else 'TELEGRAM_BOT_TOKEN'} is not set")
        elif telegram_problem(token, chat):
            broken = True
            print(f"  Telegram skipped: {telegram_problem(token, chat)}")
        else:
            channels.append(("Telegram", lambda: send_telegram(token, chat, text)))
    if notify["slack"]:
        webhook = settings.get("SLACK_WEBHOOK_URL")
        if not webhook:
            print("  Slack skipped: SLACK_WEBHOOK_URL is not set")
        elif slack_problem(webhook):
            broken = True
            print(f"  Slack skipped: {slack_problem(webhook)}")
        else:
            channels.append(("Slack", lambda: send_slack(webhook, text)))

    if not channels and not broken:
        print("  No alert channel is set up, so the alert is printed here instead:\n")
        print(text)
        print()
        return True
    delivered = False
    for name, send in channels:
        ok, reason = send()
        print(f"  Sent to {name}" if ok else f"  {name} send failed: {hide_secrets(reason, settings)}")
        delivered = delivered or ok
    return delivered


def fetch(args) -> int:
    cfg = load_config(args.config)
    if not args.term.strip():
        raise ConfigError("--term is empty. Give a word or a phrase, for example --term \"Raspberry Pi\".")
    cfg["limits"]["per_source"] = args.limit
    found, tally = collect(cfg, terms=[args.term.strip()])
    shown = classify_all(found, cfg["classify"])
    print()
    for m in shown:
        print(f"[{m['sentiment'].upper()}] {m['source']}: {display_title(m)}")
        print(f"  {m['url']}  ({m['published'] or 'no date'})")
    sys.stdout.flush()
    if tally["asked"] and tally["failed"] == tally["asked"]:
        print("Error: every source failed, so there is nothing to show.", file=sys.stderr)
        return 1
    return 0


def demo(args) -> int:
    """The whole pipeline on the saved replies in tests/fixtures. No network, nothing sent, no file written."""
    try:
        saved = {
            "google_news": parse_google_news((FIXTURES / "google_news.xml").read_text(encoding="utf-8")),
            "reddit": parse_reddit(json.loads((FIXTURES / "reddit.json").read_text(encoding="utf-8"))),
            "hacker_news": parse_hn(json.loads((FIXTURES / "hn.json").read_text(encoding="utf-8"))),
        }
    except OSError:
        raise ConfigError("The demo needs the saved replies in tests/fixtures. Run it from the cloned folder: python -m monitor demo") from None
    cfg = check_config(DEMO_CONFIG, "the demo settings")
    terms = cfg["terms"]["include"]
    state = {"version": 1, "seen": {}}
    print("Demo: saved replies from the three sources. Nothing is fetched, sent or written.")
    found = []
    for name, mentions in saved.items():
        print(f"  {name}: {len(mentions)} results")
        found.extend(mentions)
    relevant, fresh, old = sift(found, cfg, state, DEMO_NOW)
    print(_summary(found, relevant, fresh, [], old, cfg["keep_days"]))
    print("  This would be sent:\n")
    print(format_message(fresh, terms))
    print()
    remember(fresh, state, notified=True, now=DEMO_NOW)
    relevant, fresh, old = sift(found, cfg, state, DEMO_NOW)
    print("  Second run on the same replies:")
    print(_summary(found, relevant, fresh, [], old, cfg["keep_days"]))
    print("  Nothing new. No message sent.")
    print()
    print("Note: the Reddit replies are saved samples. Live, Reddit has refused this search since November 2026.")
    return 0


def _limit(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if not 1 <= value <= MAX_PER_SOURCE:
        raise argparse.ArgumentTypeError(f"'{text}' is not a usable limit. Give a whole number from 1 to {MAX_PER_SOURCE}.")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="brand-mention-monitor", description="Brand mention monitor with no paid tool.")
    parser.add_argument("--version", action="version", version=f"brand-mention-monitor {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run", help="Fetch, dedupe, classify, notify, save state.")
    r.add_argument("--config", default=str(HERE / "config.yaml"))
    r.add_argument("--state", default=None, help="path to seen.json (default from config)")
    r.add_argument("--dry-run", action="store_true", help="print the alert instead of sending it")
    r.add_argument("--llm", action="store_true", help="refine sentiment with Claude or Gemini if a key is set")
    r.set_defaults(func=run)
    f = sub.add_parser("fetch", help="Look at the sources for one term. Touches nothing.")
    f.add_argument("--term", required=True)
    f.add_argument("--limit", type=_limit, default=5)
    f.add_argument("--config", default=str(HERE / "config.yaml"))
    f.set_defaults(func=fetch)
    d = sub.add_parser("demo", help="Run the whole pipeline on saved replies. No network, nothing sent.")
    d.set_defaults(func=demo)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # a title with a character the console cannot show must not stop the run
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 130
