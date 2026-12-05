"""Every mistake a person can make with the config, the state file or a flag gets one plain line, never a traceback."""

import json

import pytest

from monitor.cli import main
from monitor.config import check_config
from monitor.errors import ConfigError
from tests.conftest import REPO, mention


def run_cli(*args):
    return main(list(args))


def error_line(capsys) -> str:
    captured = capsys.readouterr()
    assert "Traceback" not in captured.out + captured.err
    lines = [line for line in captured.err.splitlines() if line.strip()]
    assert len(lines) == 1 and lines[0].startswith("Error: ")
    return lines[0]


def test_the_sample_config_is_valid_and_reddit_is_off_in_it():
    import yaml

    cfg = check_config(yaml.safe_load((REPO / "config.yaml").read_text(encoding="utf-8")))
    assert cfg["terms"]["include"] == ["Kestrel Systems", "Kestrel Fleet"]
    assert cfg["sources"] == {"google_news": True, "reddit": False, "hacker_news": True}
    assert cfg["quiet_hours"] == {"timezone": "Asia/Kolkata", "start": 23, "end": 7}
    assert cfg["warnings"] == []


def test_missing_config_file(capsys, tmp_path):
    assert run_cli("run", "--config", str(tmp_path / "nope.yaml")) == 2
    assert "Config file not found" in error_line(capsys)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("terms: [unclosed", "is not valid YAML"),
        ("- just\n- a list\n", "must be a list of settings"),
        ("", "terms.include is empty"),
        ("terms:\n  include: []\n", "terms.include is empty"),
        ("terms:\n  include: {a: 1}\n", "terms.include must be a list of words or phrases"),
        ("terms: nothing\n", "terms must be a block of settings"),
        ("terms: {include: [Acme]}\nlimits: {per_source: many}\n", "limits.per_source must be a whole number from 1 to 100"),
        ("terms: {include: [Acme]}\nlimits: {per_source: 0}\n", "limits.per_source must be a whole number from 1 to 100"),
        ("terms: {include: [Acme]}\nsources: yes please\n", "sources must be a block"),
        ("terms: {include: [Acme]}\nsources: {google_news: false, hacker_news: false}\n", "every source is switched off"),
        ("terms: {include: [Acme]}\nsources: {google_news: maybe}\n", "sources.google_news must be true or false"),
        ("terms: {include: [Acme]}\nquiet_hours: {timezone: UTC, start: late, end: 7}\n", "quiet_hours.start must be a whole number from 0 to 23"),
        ("terms: {include: [Acme]}\nquiet_hours: {timezone: UTC, start: 23}\n", "quiet_hours.end must be a whole number from 0 to 23"),
        ("terms: {include: [Acme]}\nquiet_hours: {timezone: Mars/Olympus, start: 1, end: 2}\n", "'Mars/Olympus' is not a time zone name"),
        ("terms: {include: [Acme]}\nkeep_days: forever\n", "keep_days must be a whole number"),
        ("terms: {include: [Acme]}\nnotify: {telegram: 'yes'}\n", "notify.telegram must be true or false"),
        ("terms: {include: [Acme], strict_match: sometimes}\n", "terms.strict_match must be true or false"),
        ("terms: {include: [Acme]}\nstate_file: 7\n", "state_file must be a file path"),
    ],
)
def test_bad_config_is_named_in_one_line(text, expected, capsys, tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    assert run_cli("run", "--config", str(path), "--dry-run") == 2
    assert expected in error_line(capsys)
    assert not (tmp_path / "state").exists()  # nothing was fetched or written


def test_all_the_problems_are_listed_together():
    with pytest.raises(ConfigError) as caught:
        check_config({"terms": {"include": []}, "limits": {"per_source": "x"}, "keep_days": -1})
    message = str(caught.value)
    assert "terms.include is empty" in message and "limits.per_source" in message and "keep_days" in message


def test_small_slips_are_accepted_or_warned_about_not_fatal():
    cfg = check_config({"terms": {"include": "Acme Tools", "exclude": None}, "sources": ["hacker_news", "mastodon"], "sorces": {}, "limits": None})
    assert cfg["terms"]["include"] == ["Acme Tools"] and cfg["terms"]["exclude"] == []
    assert cfg["sources"] == {"google_news": False, "reddit": False, "hacker_news": True}
    assert cfg["limits"]["per_source"] == 25 and cfg["keep_days"] == 90 and cfg["quiet_hours"] is None
    assert any("sorces" in warning for warning in cfg["warnings"])
    assert any("mastodon" in warning for warning in cfg["warnings"])


def test_a_config_with_no_sources_block_checks_the_two_open_sources():
    assert check_config({"terms": {"include": ["Acme"]}})["sources"] == {"google_news": True, "reddit": False, "hacker_news": True}


def test_a_config_saved_by_notepad_with_a_byte_order_mark_is_read(project, capsys):
    project.config.write_bytes(b"\xef\xbb\xbf" + project.config.read_bytes())
    project.sources(hacker_news=[])
    assert project.run("--dry-run") == 0


@pytest.mark.parametrize(
    "content, expected",
    [
        ("{not json", "is not valid JSON"),
        ("[1, 2, 3]", "is not in the expected shape"),
        ('{"seen": [1, 2]}', "is not in the expected shape"),
    ],
)
def test_a_damaged_state_file_is_explained_and_left_alone(content, expected, project, capsys):
    project.state.parent.mkdir(parents=True)
    project.state.write_text(content, encoding="utf-8")
    project.sources(hacker_news=[mention("1", "Kestrel Systems wins a great award")])
    assert project.run("--dry-run") == 2
    assert expected in error_line(capsys)
    assert project.state.read_text(encoding="utf-8") == content


def test_an_empty_state_file_and_stray_entries_are_fine(project, capsys):
    project.state.parent.mkdir(parents=True)
    project.state.write_text("", encoding="utf-8")
    project.sources(hacker_news=[mention("1", "Kestrel Systems wins a great award")])
    assert project.run("--dry-run") == 0
    project.state.write_text(json.dumps({"seen": {"hn:1": {"notified": True}, "junk": 5}}), encoding="utf-8")
    assert project.run("--dry-run") == 0
    assert "0 new" in capsys.readouterr().out
    assert set(project.seen()) == {"hn:1"}


def test_a_state_path_that_is_a_folder(project, capsys, tmp_path):
    project.sources(hacker_news=[])
    assert project.run("--dry-run", "--state", str(tmp_path)) == 2
    assert "is a folder" in error_line(capsys)


def test_the_state_file_is_written_whole_with_no_scratch_file_left(project):
    project.sources(hacker_news=[mention("1", "Kestrel Systems wins a great award")])
    assert project.run("--dry-run") == 0
    assert [path.name for path in project.state.parent.iterdir()] == ["seen.json"]
    assert project.state.read_bytes().endswith(b"}\n") and b"\r" not in project.state.read_bytes()


@pytest.mark.parametrize("limit", ["0", "-3", "abc", "500"])
def test_fetch_limit_must_be_sensible(limit, capsys):
    with pytest.raises(SystemExit) as caught:
        run_cli("fetch", "--term", "Acme", "--limit", limit)
    assert caught.value.code == 2
    assert "Give a whole number from 1 to 100" in capsys.readouterr().err


def test_fetch_needs_a_term_and_reports_when_nothing_could_be_read(project, capsys, monkeypatch):
    assert run_cli("fetch", "--term", "  ", "--config", str(project.config)) == 2
    assert "--term is empty" in error_line(capsys)

    from monitor.sources import SourceError

    project.sources(hacker_news=SourceError("could not connect"))
    assert run_cli("fetch", "--term", "Acme", "--config", str(project.config)) == 1
    assert "every source failed" in capsys.readouterr().err


def test_fetch_shows_results_and_touches_no_state(project, capsys):
    project.sources(hacker_news=[mention("1", "Kestrel Systems wins a great award"), mention("2", "Something else entirely")])
    assert run_cli("fetch", "--term", "Kestrel Systems", "--limit", "2", "--config", str(project.config)) == 0
    out = capsys.readouterr().out
    assert "[POSITIVE] Hacker News: Kestrel Systems wins a great award" in out
    assert "[NEUTRAL] Hacker News: Something else entirely" in out  # fetch shows everything the source gave
    assert not project.state.exists()


def test_a_title_the_console_cannot_show_does_not_stop_the_run(project, capsys):
    title = "Kestrel Systems " + chr(0x1F680) + " " + chr(0x2014) + " " + chr(0x65E5) + chr(0x672C)
    project.sources(hacker_news=[mention("1", title)])
    assert project.run("--dry-run") == 0
    assert "1 new" in capsys.readouterr().out
