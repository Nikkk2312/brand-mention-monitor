"""The run command from start to finish, on stubbed sources. Nothing here uses the network."""

import json
from datetime import datetime, timezone

import requests

from monitor.sources import SourceError
from tests.conftest import FakeResponse, mention

# Made up, and built in pieces so that no scanner takes it for a real token.
TOKEN = "111:" + "not-a-real-token-" + "x" * 8
WEBHOOK = "https://hooks.slack.invalid/services/TFAKE/BFAKE/not-a-real-webhook"

GOOD = mention("1", "Kestrel Systems wins a great award")
BAD = mention("2", "Outage at Kestrel Systems", published="2026-12-04T11:00:00+00:00")
OFF_TOPIC = mention("3", "A kestrel was seen over the bay")
EXCLUDED = mention("4", "Kestrel Systems names its new drone Falcon")


def test_finds_dedupes_and_a_second_run_reports_nothing_new(project, capsys):
    project.sources(hacker_news=[GOOD, BAD, OFF_TOPIC, EXCLUDED, GOOD])
    assert project.run("--dry-run") == 0
    out = capsys.readouterr().out
    assert "5 fetched, 2 match the terms, 2 new, 0 held from earlier" in out
    assert "2 new mentions of Kestrel Systems" in out
    assert "ALERT: 1 negative (matched: outage)" in out
    assert out.index("[NEGATIVE] Hacker News: Outage at Kestrel Systems") < out.index("[POSITIVE] Hacker News: Kestrel Systems wins a great award")
    assert "https://news.example/item/2" in out
    assert "kestrel was seen" not in out and "Falcon" not in out

    assert project.run("--dry-run") == 0
    out = capsys.readouterr().out
    assert "5 fetched, 2 match the terms, 0 new, 0 held from earlier" in out
    assert "Nothing new. No message sent." in out


def test_with_no_channel_the_alert_is_printed_once_and_not_repeated(project, capsys):
    project.sources(hacker_news=[GOOD])
    assert project.run() == 0
    out = capsys.readouterr().out
    assert "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are not set" in out
    assert "No alert channel is set up, so the alert is printed here instead" in out
    assert "https://news.example/item/1" in out
    assert project.seen()["hn:1"]["notified"] is True

    assert project.run() == 0
    out = capsys.readouterr().out
    assert "0 new, 0 held from earlier" in out and "Nothing new" in out


def test_quiet_hours_hold_the_alert_and_it_goes_out_later_with_its_link(project, capsys, monkeypatch):
    project.write_config(extra="quiet_hours: {timezone: UTC, start: 22, end: 6}\n")
    project.sources(hacker_news=[BAD])
    monkeypatch.setattr("monitor.cli._now", lambda: datetime(2026, 12, 5, 23, 0, tzinfo=timezone.utc))
    assert project.run() == 0
    out = capsys.readouterr().out
    assert "Quiet hours, holding 1 mention(s)" in out
    assert project.seen()["hn:2"]["notified"] is False

    # Morning. The source no longer returns the item, so everything must come from the state file.
    project.sources(hacker_news=[])
    monkeypatch.setattr("monitor.cli._now", lambda: datetime(2026, 12, 6, 7, 0, tzinfo=timezone.utc))
    assert project.run() == 0
    out = capsys.readouterr().out
    assert "0 new, 1 held from earlier" in out
    assert "[NEGATIVE] Hacker News: Outage at Kestrel Systems" in out
    assert "https://news.example/item/2" in out
    assert "ALERT: 1 negative (matched: outage)" in out
    assert project.seen()["hn:2"]["notified"] is True


def test_a_dry_run_prints_during_quiet_hours_and_leaves_held_mentions_held(project, capsys, monkeypatch):
    project.write_config(extra="quiet_hours: {timezone: UTC, start: 22, end: 6}\n")
    monkeypatch.setattr("monitor.cli._now", lambda: datetime(2026, 12, 5, 23, 0, tzinfo=timezone.utc))
    project.sources(hacker_news=[BAD])
    assert project.run() == 0  # a real run holds it
    capsys.readouterr()
    project.sources(hacker_news=[BAD, GOOD])
    assert project.run("--dry-run") == 0
    out = capsys.readouterr().out
    assert "Dry run, this would be sent once quiet hours end" in out
    assert "Outage at Kestrel Systems" in out and "wins a great award" in out
    seen = project.seen()
    assert seen["hn:2"]["notified"] is False  # nothing was sent, so it is still owed
    assert seen["hn:1"]["notified"] is True


def test_a_failed_telegram_send_holds_the_alert_and_never_prints_the_token(project, capsys, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "987654321")
    project.sources(hacker_news=[GOOD])

    def cut(url, **kwargs):
        raise requests.ConnectionError(f"Max retries exceeded with url: {url}")

    monkeypatch.setattr("requests.post", cut)
    assert project.run() == 1
    captured = capsys.readouterr()
    assert "Telegram send failed: could not connect" in captured.out
    assert "held and go out with the next run" in captured.out
    assert "the alert could not be sent" in captured.err
    assert TOKEN not in captured.out + captured.err and "not-a-real-token" not in captured.out + captured.err
    assert "Traceback" not in captured.out + captured.err
    assert project.seen()["hn:1"]["notified"] is False

    # Next run: the network is back. The held mention goes out once, with its link.
    sent = []
    monkeypatch.setattr("requests.post", lambda url, **kwargs: sent.append((url, kwargs["json"])) or FakeResponse(200, "{}"))
    project.sources(hacker_news=[GOOD])
    assert project.run() == 0
    assert len(sent) == 1
    url, body = sent[0]
    assert url == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert body["chat_id"] == "987654321" and "https://news.example/item/1" in body["text"]
    assert project.seen()["hn:1"]["notified"] is True
    assert TOKEN not in capsys.readouterr().out


def test_a_refused_telegram_send_shows_the_reason_without_the_token(project, capsys, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "987654321")
    project.sources(hacker_news=[GOOD])
    reply = '{"ok":false,"error_code":401,"description":"Unauthorized for bot' + TOKEN + '"}'
    monkeypatch.setattr("requests.post", lambda url, **kwargs: FakeResponse(401, reply))
    assert project.run() == 1
    captured = capsys.readouterr()
    assert "Telegram send failed: Telegram answered 401" in captured.out
    assert TOKEN not in captured.out + captured.err


def test_a_failed_slack_send_never_prints_the_webhook(project, capsys, monkeypatch):
    project.config.write_text(project.config.read_text(encoding="utf-8").replace("telegram: true", "telegram: false").replace("slack: false", "slack: true"), encoding="utf-8")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", WEBHOOK)
    project.sources(hacker_news=[GOOD])

    def cut(url, **kwargs):
        raise requests.ConnectionError("HTTPSConnectionPool(host='hooks.slack.invalid'): Max retries exceeded with url: /services/TFAKE/BFAKE/not-a-real-webhook")

    monkeypatch.setattr("requests.post", cut)
    assert project.run() == 1
    captured = capsys.readouterr()
    assert "Slack send failed: could not connect" in captured.out
    assert "TFAKE" not in captured.out + captured.err and "not-a-real-webhook" not in captured.out + captured.err


def test_a_half_set_up_or_misshapen_telegram_secret_is_said_and_the_alert_is_kept(project, capsys, monkeypatch):
    project.sources(hacker_news=[GOOD])
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    assert project.run() == 1
    assert "Telegram skipped: TELEGRAM_CHAT_ID is not set" in capsys.readouterr().out
    assert project.seen()["hn:1"]["notified"] is False

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "not a token/../../x")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "987654321")
    assert project.run() == 1  # no request is made: the autouse fixture would fail the test if one were
    captured = capsys.readouterr()
    assert "does not look like a bot token" in captured.out
    assert "not a token" not in captured.out + captured.err


def test_every_source_failing_is_an_error_and_one_failing_is_not(project, capsys):
    project.sources(hacker_news=SourceError("could not connect"))
    assert project.run("--dry-run") == 1
    captured = capsys.readouterr()
    assert "hacker_news: failed for 'Kestrel Systems' (could not connect)" in captured.out
    assert "every source failed" in captured.err
    assert "Traceback" not in captured.err

    project.config.write_text(project.config.read_text(encoding="utf-8").replace("google_news: false", "google_news: true"), encoding="utf-8")
    project.sources(hacker_news=SourceError("timed out"), google_news=[GOOD])
    assert project.run("--dry-run") == 0
    out = capsys.readouterr().out
    assert "hacker_news: failed" in out and "1 new" in out


def test_a_source_that_breaks_in_an_unexpected_way_does_not_stop_the_others(project, capsys):
    project.config.write_text(project.config.read_text(encoding="utf-8").replace("google_news: false", "google_news: true"), encoding="utf-8")
    project.sources(google_news=KeyError("boom"), hacker_news=[GOOD])
    assert project.run("--dry-run") == 0
    out = capsys.readouterr().out
    assert "google_news: failed for 'Kestrel Systems' (unexpected reply, KeyError)" in out
    assert "1 new" in out


def test_closed_reddit_is_said_once_and_not_asked_again(project, capsys):
    text = project.config.read_text(encoding="utf-8").replace("reddit: false", "reddit: true").replace('["Kestrel Systems"]', '["Kestrel Systems", "Kestrel Fleet"]')
    project.config.write_text(text, encoding="utf-8")
    calls = []

    def closed(term, limit, exact):
        calls.append(term)
        raise SourceError("refused (HTTP 403)", 403, closed=True)

    project.sources(hacker_news=[GOOD])
    import monitor.cli

    monitor.cli.FETCHERS["reddit"] = closed
    assert project.run("--dry-run") == 0
    out = capsys.readouterr().out
    assert calls == ["Kestrel Systems"]
    assert out.count("Reddit closed its public feeds in November 2026") == 1
    assert "1 new" in out


def test_an_old_article_is_not_announced_as_new(project, capsys):
    old = mention("9", "Kestrel Systems opens its first office", published="2019-03-01T08:00:00+00:00")
    undated = mention("10", "Kestrel Systems names a finance lead", published="")
    project.sources(hacker_news=[old, undated])
    assert project.run("--dry-run") == 0
    out = capsys.readouterr().out
    assert "2 match the terms, 1 new, 0 held from earlier, 1 older than 90 days left out" in out
    assert "first office" not in out and "finance lead" in out


def test_a_phrase_far_into_a_long_comment_still_counts(project, capsys):
    long_text = ("We compared a lot of tools before choosing. " * 30) + "In the end Kestrel Systems had the outage that decided it."
    assert long_text.index("Kestrel Systems") > 500
    project.sources(hacker_news=[mention("11", "", text=long_text)])
    assert project.run("--dry-run") == 0
    out = capsys.readouterr().out
    assert "1 match the terms, 1 new" in out and "[NEGATIVE]" in out


def test_the_state_file_named_in_the_config_sits_beside_the_config(project, tmp_path, monkeypatch, capsys):
    elsewhere = tmp_path / "somewhere" / "else"
    elsewhere.mkdir(parents=True)
    monkeypatch.chdir(elsewhere)
    project.sources(hacker_news=[GOOD])
    assert project.run("--dry-run") == 0
    assert project.state.exists() and not (elsewhere / "state").exists()
    capsys.readouterr()

    other = tmp_path / "try" / "seen.json"
    assert project.run("--dry-run", "--state", str(other)) == 0
    assert other.exists() and "1 new" in capsys.readouterr().out


def test_llm_flag_without_a_key_keeps_the_keyword_verdicts(project, capsys):
    project.sources(hacker_news=[BAD])
    assert project.run("--dry-run", "--llm") == 0
    out = capsys.readouterr().out
    assert "neither ANTHROPIC_API_KEY nor GEMINI_API_KEY is set" in out
    assert "[NEGATIVE]" in out


def test_llm_verdict_overrules_the_keywords_and_a_failure_does_not(project, capsys, monkeypatch):
    key = "test-key-not-real-" + "0" * 12
    monkeypatch.setenv("GEMINI_API_KEY", key)
    project.sources(hacker_news=[BAD])
    seen_requests = []

    def answer(url, **kwargs):
        seen_requests.append((url, kwargs))
        text = '[{"id": "hn:2", "sentiment": "neutral"}, {"id": "hn:999", "sentiment": "negative"}, "junk", {"id": "hn:2"}]'
        return FakeResponse(200, json.dumps({"candidates": [{"content": {"parts": [{"text": text}]}}]}))

    monkeypatch.setattr("requests.post", answer)
    assert project.run("--dry-run", "--llm", "--state", "a.json") == 0
    out = capsys.readouterr().out
    assert "[NEUTRAL] Hacker News: Outage at Kestrel Systems" in out and "ALERT" not in out
    url, kwargs = seen_requests[0]
    assert key not in url and kwargs["headers"]["x-goog-api-key"] == key
    assert "gemini-3.5-flash-lite" in url

    monkeypatch.setattr("requests.post", lambda url, **kwargs: FakeResponse(400, '{"error": {"message": "API key ' + key + ' is not valid"}}'))
    assert project.run("--dry-run", "--llm", "--state", "b.json") == 0
    out = capsys.readouterr().out
    assert "LLM pass skipped: HTTP 400" in out and key not in out
    assert "[NEGATIVE] Hacker News: Outage at Kestrel Systems" in out


def test_a_held_entry_saved_by_the_earlier_version_still_goes_out(project, capsys):
    earlier = {"first_seen": "2026-12-05T10:00:00+00:00", "notified": False, "sentiment": "negative", "title": "Held mention about an outage"}
    project.state.parent.mkdir(parents=True)
    project.state.write_text(json.dumps({"version": 1, "seen": {"hn:7": earlier}}), encoding="utf-8")
    project.sources(hacker_news=[])
    assert project.run() == 0
    out = capsys.readouterr().out
    assert "[NEGATIVE] Held from an earlier run: Held mention about an outage" in out
    assert project.seen()["hn:7"]["notified"] is True
