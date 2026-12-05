import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from monitor import settings as settings_module
from monitor.sources import parse_google_news, parse_hn, parse_reddit

FIXTURES = Path(__file__).resolve().parent / "fixtures"
REPO = Path(__file__).resolve().parent.parent
NOON = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def sealed(monkeypatch, tmp_path):
    """No test may reach the network, read a real secret or pick up a stray .env file."""
    for name in settings_module.SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)

    def blocked(*args, **kwargs):
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr("requests.get", blocked)
    monkeypatch.setattr("requests.post", blocked)
    monkeypatch.setattr("monitor.sources.time.sleep", lambda seconds: None)
    monkeypatch.setattr("monitor.cli._now", lambda: NOON)


@pytest.fixture
def news():
    return parse_google_news((FIXTURES / "google_news.xml").read_text(encoding="utf-8"))


@pytest.fixture
def reddit():
    return parse_reddit(json.loads((FIXTURES / "reddit.json").read_text(encoding="utf-8")))


@pytest.fixture
def hn():
    return parse_hn(json.loads((FIXTURES / "hn.json").read_text(encoding="utf-8")))


@pytest.fixture
def rules():
    return {
        "negative": ["outage", "overcharged", "scam", "broken"],
        "positive": ["launch", "great", "best", "love"],
    }


def mention(key: str, title: str, text: str = "", published: str = "2026-12-04T09:00:00+00:00", source: str = "Hacker News") -> dict:
    return {
        "id": f"hn:{key}",
        "source": source,
        "title": title,
        "text": text,
        "url": f"https://news.example/item/{key}",
        "published": published,
        "author": "",
    }


CONFIG = """
terms:
  include: ["Kestrel Systems"]
  exclude: ["falcon"]
sources:
  google_news: false
  reddit: false
  hacker_news: true
classify:
  negative: [outage]
  positive: [great]
notify:
  telegram: true
  slack: false
"""


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A folder with a config file, plus helpers to run the command line against stubbed sources."""

    class Project:
        config = tmp_path / "config.yaml"
        state = tmp_path / "state" / "seen.json"

        def write_config(self, text: str = CONFIG, extra: str = "") -> None:
            self.config.write_text(text + extra, encoding="utf-8")

        def sources(self, **fetchers) -> None:
            """Each keyword is a source name. The value is a list of mentions, or an exception to raise."""

            def make(result):
                def fetch(term, limit, exact):
                    if isinstance(result, Exception):
                        raise result
                    return list(result)

                return fetch

            monkeypatch.setattr("monitor.cli.FETCHERS", {name: make(result) for name, result in fetchers.items()})

        def run(self, *flags: str) -> int:
            from monitor.cli import main

            return main(["run", "--config", str(self.config), *flags])

        def seen(self) -> dict:
            return json.loads(self.state.read_text(encoding="utf-8"))["seen"]

    made = Project()
    made.write_config()
    return made


class FakeResponse:
    """Enough of a requests response for the code under test."""

    def __init__(self, status: int = 200, text: str = "", reason: str = ""):
        self.status_code = status
        self.text = text
        self.reason = reason
        self.encoding = "utf-8"
        self.ok = status < 400

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_content(self, size):
        data = self.text.encode("utf-8")
        for start in range(0, len(data), size):
            yield data[start : start + size]

    def json(self):
        return json.loads(self.text)
