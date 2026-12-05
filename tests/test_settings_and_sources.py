"""Secrets handling, the network layer and what is asked of each source. All offline."""

import os

import pytest
import requests

from monitor import settings
from monitor.notify import _chunks, display_title, send_slack, send_telegram
from monitor.sources import (
    SourceError,
    _get,
    _strip_tags,
    fetch_google_news,
    fetch_hacker_news,
    fetch_reddit,
    google_news_url,
    hn_url,
    parse_google_news,
    parse_hn,
    parse_reddit,
    parse_reddit_rss,
    search_phrase,
)
from tests.conftest import FIXTURES, FakeResponse

TOKEN = "111:" + "not-a-real-token-" + "x" * 8


# The .env file

def write_env(tmp_path, text):
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return path


def test_only_the_five_named_settings_are_read_from_env_file(tmp_path):
    path = write_env(
        tmp_path,
        "# my settings\n"
        f"TELEGRAM_BOT_TOKEN={TOKEN}\n"
        'TELEGRAM_CHAT_ID="987654321"\n'
        "export SLACK_WEBHOOK_URL=https://hooks.slack.invalid/services/A/B/C\n"
        "HTTPS_PROXY=http://127.0.0.1:9\n"
        "PYTHONPATH=/tmp/planted\n"
        "ANTHROPIC_BASE_URL=https://elsewhere.invalid\n"
        "REQUESTS_CA_BUNDLE=/tmp/planted.pem\n"
        "GEMINI_API_KEY=\n"
        "a line with no equals sign\n",
    )
    before = dict(os.environ)
    found = settings.read_env_file(path)
    assert found == {
        "TELEGRAM_BOT_TOKEN": TOKEN,
        "TELEGRAM_CHAT_ID": "987654321",
        "SLACK_WEBHOOK_URL": "https://hooks.slack.invalid/services/A/B/C",
    }
    assert dict(os.environ) == before  # nothing at all was written to the environment


def test_reading_settings_never_changes_the_environment_and_the_environment_wins(tmp_path, monkeypatch):
    path = write_env(tmp_path, "TELEGRAM_CHAT_ID=111\nTELEGRAM_BOT_TOKEN=from-file\nHTTPS_PROXY=http://127.0.0.1:9\n")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "222")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "  ")  # blank counts as not set
    before = dict(os.environ)
    found = settings.read_settings(path)
    assert found == {"TELEGRAM_CHAT_ID": "222", "TELEGRAM_BOT_TOKEN": "from-file"}
    assert dict(os.environ) == before
    assert "HTTPS_PROXY" not in os.environ


def test_a_missing_or_unreadable_env_file_is_simply_no_settings(tmp_path):
    assert settings.read_env_file(tmp_path / "absent") == {}
    assert settings.read_env_file(tmp_path) == {}  # a folder
    (tmp_path / "bad").write_bytes(b"\xff\xfe\x00junk")
    assert settings.read_env_file(tmp_path / "bad") == {}


def test_a_run_uses_the_env_file_in_the_folder_it_is_run_from(project, tmp_path, monkeypatch, capsys):
    from tests.conftest import mention

    write_env(tmp_path, f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_CHAT_ID=987654321\nHTTPS_PROXY=http://127.0.0.1:9\n")
    project.sources(hacker_news=[mention("1", "Kestrel Systems wins a great award")])
    calls = []
    monkeypatch.setattr("requests.post", lambda url, **kwargs: calls.append(url) or FakeResponse(200, "{}"))
    assert project.run() == 0
    assert calls == [f"https://api.telegram.org/bot{TOKEN}/sendMessage"]
    assert "HTTPS_PROXY" not in os.environ and "TELEGRAM_BOT_TOKEN" not in os.environ
    assert TOKEN not in capsys.readouterr().out


# Shapes and hiding

@pytest.mark.parametrize("token", ["", "abc", "123456:short", "12:" + "a" * 30, "123456:" + "a" * 30 + "/../x", "123456:" + "a" * 30 + "?x=1", "123456:" + "a" * 30 + "\n"])
def test_a_misshapen_bot_token_is_turned_down_without_being_repeated(token):
    problem = settings.telegram_problem(token, "987654321")
    assert "TELEGRAM_BOT_TOKEN" in problem
    assert not token or token not in problem


@pytest.mark.parametrize("chat", ["", "12 34", "me", "@ab", "123/../x", "1; drop"])
def test_a_misshapen_chat_id_is_turned_down(chat):
    assert "TELEGRAM_CHAT_ID" in settings.telegram_problem("123456789:" + "a" * 35, chat)


@pytest.mark.parametrize("chat", ["987654321", "-1001234567890", "@mychannel"])
def test_real_shapes_pass(chat):
    assert settings.telegram_problem("123456789:" + "a" * 35, chat) == ""


@pytest.mark.parametrize("url", ["", "hooks.slack.invalid/services/A/B/C", "http://hooks.slack.invalid/services/A/B/C", "ftp://x/y", "https://", "https://hooks.slack.invalid/services/A B"])
def test_a_misshapen_slack_address_is_turned_down(url):
    problem = settings.slack_problem(url)
    assert "SLACK_WEBHOOK_URL" in problem and (len(url) < 12 or url not in problem)


def test_secrets_are_cut_out_of_any_text():
    held = {"TELEGRAM_BOT_TOKEN": TOKEN, "SLACK_WEBHOOK_URL": "https://hooks.slack.invalid/services/TFAKE/BFAKE/zzz", "GEMINI_API_KEY": ""}
    text = f"failed for /bot{TOKEN}/sendMessage and url: /services/TFAKE/BFAKE/zzz and https://hooks.slack.invalid/services/TFAKE/BFAKE/zzz"
    cleaned = settings.hide_secrets(text, held)
    assert TOKEN not in cleaned and "TFAKE" not in cleaned and cleaned.count("[hidden]") == 3
    assert settings.hide_secrets("nothing secret here", held) == "nothing secret here"


@pytest.mark.parametrize("error", [requests.ConnectionError, requests.Timeout, requests.exceptions.SSLError, requests.exceptions.InvalidURL])
def test_send_functions_return_a_reason_and_never_the_address(error, monkeypatch):
    def fail(url, **kwargs):
        raise error(f"problem reaching {url}")

    monkeypatch.setattr("requests.post", fail)
    ok, reason = send_telegram(TOKEN, "987654321", "hello")
    assert ok is False and TOKEN not in reason and "api.telegram.org" not in reason
    ok, reason = send_slack("https://hooks.slack.invalid/services/TFAKE/BFAKE/zzz", "hello")
    assert ok is False and "TFAKE" not in reason and "slack" not in reason


def test_long_alerts_are_split_and_every_piece_is_sent(monkeypatch):
    lines = [f"[NEUTRAL] Hacker News: mention number {n} " + "x" * 80 for n in range(120)]
    text = "\n".join(lines)
    pieces = _chunks(text, 3900)
    assert len(pieces) > 2 and all(len(piece) <= 3900 for piece in pieces)
    assert "".join(pieces).split() == text.split()  # nothing lost
    assert all(len(piece) <= 100 for piece in _chunks("y" * 250, 100))  # one very long line is cut, not dropped
    sent = []
    monkeypatch.setattr("requests.post", lambda url, **kwargs: sent.append(kwargs["json"]["text"]) or FakeResponse(200, "{}"))
    assert send_telegram(TOKEN, "1", text) == (True, "")
    assert len(sent) == len(pieces)


def test_the_publisher_is_cut_from_the_end_of_a_google_news_title_for_display_only(news):
    first = news[0]
    assert first["title"].endswith(" - Fleet Weekly (fictional)")  # kept in full for matching
    assert display_title(first) == "Kestrel Systems launches predictive maintenance for mid size fleets"
    assert display_title({"title": "", "text": "a comment  with\nspaces"}) == "a comment with spaces"
    assert display_title({"title": "", "text": ""}) == "(no title)"
    assert display_title({"title": "Plain - Title", "source": "Hacker News", "author": "Title"}) == "Plain - Title"


# What is asked of the sources

def test_a_phrase_is_searched_in_quotes_when_strict_and_a_single_word_is_not():
    assert search_phrase("Kestrel  Systems", True) == '"Kestrel Systems"'
    assert search_phrase("Kestrel Systems", False) == "Kestrel Systems"
    assert search_phrase("Kestrel", True) == "Kestrel"
    assert search_phrase('"already quoted" thing', True) == '"already quoted" thing'
    assert "q=%22Kestrel+Systems%22&" in google_news_url("Kestrel Systems", exact=True)
    assert "query=%22Kestrel+Systems%22&" in hn_url("Kestrel Systems", exact=True)
    assert "q=Kestrel+Systems&" in google_news_url("Kestrel Systems")
    assert "q=R%26D+%2B+caf%C3%A9&" in google_news_url("R&D + caf" + chr(0xE9))


def google_feed(items):
    rows = "".join(f"<item><title>{title}</title><link>https://news.example/{n}</link><pubDate>{date}</pubDate></item>" for n, (title, date) in enumerate(items))
    return f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>{rows}</channel></rss>'


def test_google_news_keeps_the_newest_items_not_the_first_ones():
    feed = google_feed(
        [
            ("Old but relevant", "Mon, 05 Mar 2012 10:00:00 GMT"),
            ("Newest", "Fri, 04 Dec 2026 10:00:00 GMT"),
            ("No date", ""),
            ("Middle", "Tue, 01 Dec 2026 10:00:00 GMT"),
            ("Bad date", "sometime last week"),
        ]
    )
    assert [m["title"] for m in parse_google_news(feed, limit=2)] == ["Newest", "Middle"]
    assert [m["title"] for m in parse_google_news(feed, limit=10)] == ["Newest", "Middle", "Old but relevant", "No date", "Bad date"]
    assert parse_google_news(feed)[0]["id"] == parse_google_news(feed, limit=1)[0]["id"]


@pytest.mark.parametrize(
    "reply",
    [
        '<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]><rss><channel><item><title>&b;</title><link>x</link></item></channel></rss>',
        '<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><rss><channel><item><title>&xxe;</title><link>x</link></item></channel></rss>',
        "<html><body>Blocked</body>",
        "",
    ],
)
def test_a_reply_that_is_not_a_plain_feed_is_turned_down_not_parsed(reply):
    with pytest.raises(SourceError):
        parse_google_news(reply)
    with pytest.raises(SourceError):
        parse_reddit_rss(reply)


def test_odd_replies_do_not_crash_the_parsers():
    assert parse_hn({}) == [] and parse_hn({"hits": None}) == []
    assert parse_hn({"hits": ["junk", {"title": "no id"}, {"objectID": 7, "title": None, "created_at": None}]})[0]["id"] == "hn:7"
    assert parse_reddit({}) == [] and parse_reddit({"data": []}) == [] and parse_reddit({"data": {"children": [None, {"data": {}}]}}) == []
    assert parse_reddit({"data": {"children": [{"data": {"id": "sample9", "created_utc": "soon"}}]}})[0]["published"] == ""
    assert _strip_tags("<p>one</p><p>two &amp; three</p>") == "one two & three"


def test_hacker_news_dates_with_and_without_milliseconds():
    hits = [{"objectID": "990000010", "title": "a", "created_at": "2026-10-21T12:30:00.000Z"}, {"objectID": "990000011", "title": "b", "created_at": "2026-10-21T12:30:00Z"}]
    assert [m["published"] for m in parse_hn({"hits": hits})] == ["2026-10-21T12:30:00+00:00"] * 2


def test_hacker_news_comment_text_is_kept_whole_for_matching(hn):
    long_comment = "word " * 200 + "Kestrel Systems"
    parsed = parse_hn({"hits": [{"objectID": "990000009", "comment_text": long_comment, "story_title": "A story"}]})
    assert parsed[0]["text"].endswith("Kestrel Systems") and len(parsed[0]["text"]) > 1000


# The network layer

def test_get_gives_a_short_reason_without_the_address(monkeypatch):
    address = "https://news.example/feed?q=secret+plan"
    for reply, reason in [(FakeResponse(404), "HTTP 404"), (FakeResponse(429), "HTTP 429 (too many requests)"), (FakeResponse(503), "HTTP 503")]:
        monkeypatch.setattr("requests.get", lambda url, **kwargs: reply)
        with pytest.raises(SourceError) as caught:
            _get(address)
        assert str(caught.value) == reason and caught.value.status == reply.status_code

    for error, reason in [(requests.ConnectionError, "could not connect"), (requests.Timeout, "timed out"), (requests.exceptions.TooManyRedirects, "request failed (TooManyRedirects)")]:
        def fail(url, **kwargs):
            raise error(f"while fetching {url}")

        monkeypatch.setattr("requests.get", fail)
        with pytest.raises(SourceError) as caught:
            _get(address)
        assert str(caught.value) == reason and "secret" not in str(caught.value)


def test_get_retries_once_on_a_server_error_but_not_on_a_refusal(monkeypatch):
    replies = [FakeResponse(502), FakeResponse(200, "fine")]
    monkeypatch.setattr("requests.get", lambda url, **kwargs: replies.pop(0))
    assert _get("https://news.example/x") == "fine"

    calls = []
    monkeypatch.setattr("requests.get", lambda url, **kwargs: calls.append(url) or FakeResponse(403))
    with pytest.raises(SourceError):
        _get("https://news.example/x")
    assert len(calls) == 1


def test_get_refuses_a_reply_far_too_large_to_be_a_feed(monkeypatch):
    monkeypatch.setattr("monitor.sources.MAX_BYTES", 1000)
    monkeypatch.setattr("requests.get", lambda url, **kwargs: FakeResponse(200, "x" * 5000))
    with pytest.raises(SourceError) as caught:
        _get("https://news.example/x")
    assert "too large" in str(caught.value)


def test_fetchers_read_live_shaped_replies(monkeypatch):
    asked = []

    def reply(url, **kwargs):
        asked.append(url)
        if "news.google.com" in url:
            return FakeResponse(200, (FIXTURES / "google_news.xml").read_text(encoding="utf-8"))
        return FakeResponse(200, (FIXTURES / "hn.json").read_text(encoding="utf-8"))

    monkeypatch.setattr("requests.get", reply)
    assert len(fetch_google_news("Kestrel Systems", 25, True)) == 3
    assert [m["id"] for m in fetch_hacker_news("Kestrel Systems", 25, True)] == ["hn:990000001", "hn:990000002"]
    assert "%22Kestrel+Systems%22" in asked[0] and "%22Kestrel+Systems%22" in asked[1]

    monkeypatch.setattr("requests.get", lambda url, **kwargs: FakeResponse(200, "<html>Sign in</html>"))
    with pytest.raises(SourceError) as caught:
        fetch_hacker_news("Kestrel Systems")
    assert str(caught.value) == "the reply was not JSON"


def test_reddit_refused_on_both_addresses_is_reported_as_closed(monkeypatch):
    asked = []
    monkeypatch.setattr("requests.get", lambda url, **kwargs: asked.append(url) or FakeResponse(403 if "search.json" in url else 404))
    with pytest.raises(SourceError) as caught:
        fetch_reddit("Kestrel Systems", 25, True)
    assert caught.value.closed and str(caught.value) == "refused (HTTP 404)"
    assert len(asked) == 2 and "search.json" in asked[0] and "search.rss" in asked[1]


def test_reddit_still_parses_if_it_ever_answers_again(monkeypatch):
    monkeypatch.setattr("requests.get", lambda url, **kwargs: FakeResponse(200, (FIXTURES / "reddit.json").read_text(encoding="utf-8")))
    assert [m["id"] for m in fetch_reddit("Kestrel Systems")] == ["reddit:sample1", "reddit:sample2"]

    def json_refused(url, **kwargs):
        return FakeResponse(403) if "search.json" in url else FakeResponse(200, (FIXTURES / "reddit.atom").read_text(encoding="utf-8"))

    monkeypatch.setattr("requests.get", json_refused)
    assert [m["id"] for m in fetch_reddit("Kestrel Systems")] == ["reddit:sample1", "reddit:sample2"]

    def unreachable(url, **kwargs):
        raise requests.ConnectionError("no route")

    monkeypatch.setattr("requests.get", unreachable)
    with pytest.raises(SourceError) as caught:
        fetch_reddit("Kestrel Systems")
    assert not caught.value.closed and str(caught.value) == "could not connect"
