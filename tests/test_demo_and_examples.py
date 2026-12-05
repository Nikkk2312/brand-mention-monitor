"""The demo, the saved example and the README must agree with each other and with the code."""

from monitor import __version__
from monitor.cli import main
from tests.conftest import REPO


def demo_output(capsys) -> str:
    assert main(["demo"]) == 0
    return capsys.readouterr().out


def test_demo_runs_offline_and_shows_the_whole_pipeline(capsys):
    out = demo_output(capsys)  # the autouse fixture fails the test if anything touches the network
    assert "7 fetched, 6 match the terms, 6 new, 0 held from earlier" in out
    assert "6 new mentions of Kestrel Systems, Kestrel Fleet" in out
    assert "ALERT: 2 negative (matched: cancelled, outage)" in out
    assert "kestrel bird" not in out.lower()
    assert "7 fetched, 6 match the terms, 0 new, 0 held from earlier" in out
    assert not (REPO / "state" / "seen.json.tmp").exists()


def test_demo_writes_nothing(capsys, tmp_path):
    before = (REPO / "state" / "seen.json").read_bytes()
    demo_output(capsys)
    assert (REPO / "state" / "seen.json").read_bytes() == before
    assert list(tmp_path.iterdir()) == []


def test_the_saved_example_is_what_the_demo_prints(capsys):
    assert demo_output(capsys) == (REPO / "examples" / "demo-output.txt").read_text(encoding="utf-8")


def test_the_readme_quotes_the_real_alert_and_names_real_commands():
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    saved = (REPO / "examples" / "demo-output.txt").read_text(encoding="utf-8")
    alert = saved.split("This would be sent:\n\n")[1].split("\n\n  Second run")[0]
    assert alert in readme
    for command in ("python -m monitor demo", "python -m monitor run --dry-run", "python -m monitor fetch --term", "python -m pytest -q"):
        assert command in readme
    for path in ("docs/demo-output.png", "docs/how-it-works.svg", "examples/demo-output.txt", "config.yaml", ".env.example", ".github/workflows/monitor.yml", "LICENSE"):
        assert path in readme and (REPO / path).exists()


def test_version_is_the_same_everywhere(capsys):
    assert f'version = "{__version__}"' in (REPO / "pyproject.toml").read_text(encoding="utf-8")
    try:
        main(["--version"])
    except SystemExit:
        pass
    assert __version__ in capsys.readouterr().out


def test_env_example_holds_placeholders_only_and_names_every_setting():
    from monitor import settings

    found = settings.read_env_file(REPO / ".env.example")
    assert found == {"TELEGRAM_BOT_TOKEN": "put-your-bot-token-here", "TELEGRAM_CHAT_ID": "put-your-chat-id-here"}
    text = (REPO / ".env.example").read_text(encoding="utf-8")
    assert all(name + "=" in text for name in settings.SETTINGS)
    assert settings.telegram_problem(found["TELEGRAM_BOT_TOKEN"], found["TELEGRAM_CHAT_ID"])  # a placeholder is never taken for a real token
