"""The bot's logging, observed from outside its real startup path (see tests/fake_bot.py)."""

import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Made up, and assembled so that secret scanners don't flag the source.
SECRET = "x" * 35
TOKEN = f"123456789:{SECRET}"
TIMESTAMP = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d"


@dataclass(frozen=True, slots=True)
class Run:
    returncode: int
    stdout: str
    stderr: str
    log_file: str


def run_bot(case: str, tmp_path: Path) -> Run:
    log_file = tmp_path / "bot.log"
    process = subprocess.run(
        [sys.executable, "-m", "tests.fake_bot", case],
        cwd=ROOT,
        env={
            "TELEGRAM_BOT_TOKEN": TOKEN,
            "ALLOWED_USER_IDS": "1",
            "NOTIFY_DAYS_AHEAD": "7",
            "STATE_DIR": str(tmp_path / "state"),
            "LOG_FILE": str(log_file),
            "PYTHONUTF8": "1",
        },
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )
    return Run(
        process.returncode,
        process.stdout,
        process.stderr,
        log_file.read_text(encoding="utf-8"),
    )


def assert_token_absent(run: Run) -> None:
    for output in (run.stdout, run.stderr, run.log_file):
        assert SECRET not in output


@pytest.mark.parametrize(
    ("case", "redacted_line"),
    [
        ("request", "/bot<redacted>/sendMessage"),
        ("message", "token: <redacted>"),
        ("traceback", "RuntimeError: failed with <redacted>"),
    ],
)
def test_token_is_redacted(case, redacted_line, tmp_path):
    run = run_bot(case, tmp_path)

    assert run.returncode == 0, run.stderr
    assert_token_absent(run)
    assert redacted_line in run.stdout
    assert redacted_line in run.log_file


def test_rejected_token_does_not_reach_the_uncaught_traceback(tmp_path):
    run = run_bot("rejected-token", tmp_path)

    assert run.returncode == 1
    assert_token_absent(run)
    for output in (run.stdout, run.log_file):
        assert "Uncaught exception" in output
        assert "InvalidToken: The token `<redacted>` was rejected by the server." in output


def test_log_call_with_bad_arguments_does_not_print_them(tmp_path):
    run = run_bot("bad-args", tmp_path)

    assert run.returncode == 0, run.stderr
    assert_token_absent(run)
    assert "logger: dropped a line after TypeError: INFO fake_bot" in run.stderr


def test_polling_requests_are_not_logged(tmp_path):
    run = run_bot("message", tmp_path)

    for output in (run.stdout, run.log_file):
        assert "/getMe" in output  # request lines are logged at all
        assert "getUpdates" not in output


@pytest.mark.parametrize(
    ("case", "line_start"),
    [("message", ""), ("terminal", "\x1b[32m")],
    ids=["docker-logs", "terminal"],
)
def test_deploy_finds_the_started_line(case, line_start, tmp_path):
    deploy_script = (ROOT / "deploy.sh").read_text(encoding="utf-8")
    marker = re.search(r'grep -q \\"(.+?)\\"', deploy_script).group(1)

    run = run_bot(case, tmp_path)

    started = rf"^{re.escape(line_start)}{TIMESTAMP} INFO .*{re.escape(marker)}"
    assert re.search(started, run.stdout, re.MULTILINE), run.stdout
