import importlib
import subprocess
from pathlib import Path

import pytest

from tests.chat import run_make

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        "hostel.db",
        "gostops-live.lock",
        "gostops-live.lock-journal",
        "logs/bot.log",
        "logs/bot.log.1",
        ".venv/x",
        ".claude/settings.local.json",
    ],
)
def test_secret_and_local_files_are_ignored(path):
    result = subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT)
    assert result.returncode == 0, f"{path} is not gitignored"


def test_env_example_lists_every_key_with_no_values():
    lines = (ROOT / ".env.example").read_text().splitlines()
    pairs = dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))
    assert set(pairs) == {"GROQ_API_KEY", "LLM_MODEL", "TELEGRAM_BOT_TOKEN", "OPS_CHAT_ID", "AGENT_VERSION",
                          "DEV_CHAT_ID"}  # fmt: skip
    assert all(value == "" for value in pairs.values()), "example must not carry real values"


def test_env_example_is_not_ignored():
    result = subprocess.run(["git", "check-ignore", "-q", ".env.example"], cwd=ROOT)
    assert result.returncode == 1


@pytest.mark.parametrize("package", ["agent", "mock", "eval"])
def test_layout_packages_are_importable(package):
    module = importlib.import_module(package)
    assert Path(module.__file__).parent == ROOT / package


@pytest.mark.parametrize("target", ["stress"])
def test_unbuilt_make_targets_fail_loudly(target):
    result = run_make(target)
    assert result.returncode != 0, f"stub target {target} must not report success"
    assert "not built yet" in result.stdout + result.stderr


def test_the_make_a_test_runs_takes_no_options_from_the_make_that_runs_the_tests(monkeypatch):
    """`make test lint loop-demo YES=1` hands YES to the tests too. With LIVE=1 one of them would call the
    real model."""
    for name, value in (("YES", "1"), ("LIVE", "1"), ("REPEAT", "9"), ("MAKEFLAGS", " -- YES=1 LIVE=1")):
        monkeypatch.setenv(name, value)
    plan = run_make("-n", "loop-demo", "r1").stdout
    assert "eval.loop" in plan and "--yes" not in plan and "--live" not in plan and "--repeat 3" in plan


def planned(*args):
    """The commands make would run, without running them."""
    done = run_make("-n", *args, check=True)
    return done.stdout


def test_r1_replays_the_baseline_over_every_dev_case_three_times():
    commands = planned("r1")
    for part in ("--agent v0", "--set dev", "--repeat 3", "--out runs/r1", "eval.report run runs/r1"):
        assert part in commands, part
    assert "--live" not in commands and "--cases" not in commands
    assert "--live" in planned("r1", "LIVE=1")


def test_a_live_r1_cannot_overwrite_the_answers_the_smoke_run_replays():
    assert "--recordings eval/recordings/r1" in planned("r1")
    assert "--recordings" not in planned("smoke")


def test_r2_runs_v1_on_r1s_answers_and_records_only_what_is_new_somewhere_else():
    commands = planned("r2")
    for part in ("--agent v1", "--set dev", "--repeat 3", "--recordings eval/recordings/r2",
                 "--base eval/recordings/r1", "--out runs/r2", "eval.report run runs/r2"):
        assert part in commands, part
    assert "--live" not in commands and "--live" in planned("r2", "LIVE=1")


def test_r3_replays_v2_from_its_own_answers():
    commands = planned("r3")
    for part in ("--agent v2", "--set dev", "--repeat 3", "--recordings eval/recordings/r3", "--out runs/r3",
                 "eval.report run runs/r3"):
        assert part in commands, part
    assert "--live" not in commands and "--base" not in commands and "--live" in planned("r3", "LIVE=1")


def test_heldout_runs_v2_once_over_the_held_out_set_from_its_own_answers():
    """R4 [TASKS T6.5]: R3's agent over the held-out set, with its own recordings and run folder."""
    commands = planned("heldout")
    for part in ("--agent v2", "--set heldout", "--repeat 3", "--recordings eval/recordings/r4",
                 "--out runs/r4", "eval.report run runs/r4"):
        assert part in commands, part
    assert "--live" not in commands and "--base" not in commands and "--heldout" not in commands
    assert "--live" in planned("heldout", "LIVE=1")


def test_heldout_takes_a_file_kept_outside_the_repo_until_the_run():
    assert "--heldout /somewhere/else.jsonl" in planned("heldout", "HELDOUT=/somewhere/else.jsonl")
