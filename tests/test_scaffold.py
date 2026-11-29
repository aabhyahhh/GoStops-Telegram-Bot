import importlib
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        "hostel.db",
        "gostops-live.lock",
        "gostops-live.lock-journal",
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
    assert set(pairs) == {"GROQ_API_KEY", "LLM_MODEL", "TELEGRAM_BOT_TOKEN", "OPS_CHAT_ID", "AGENT_VERSION"}
    assert all(value == "" for value in pairs.values()), "example must not carry real values"


def test_env_example_is_not_ignored():
    result = subprocess.run(["git", "check-ignore", "-q", ".env.example"], cwd=ROOT)
    assert result.returncode == 1


@pytest.mark.parametrize("package", ["agent", "mock", "eval"])
def test_layout_packages_are_importable(package):
    module = importlib.import_module(package)
    assert Path(module.__file__).parent == ROOT / package


@pytest.mark.parametrize("target", ["r1", "r2", "r3", "heldout", "stress"])
def test_unbuilt_make_targets_fail_loudly(target):
    result = subprocess.run(["make", target], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode != 0, f"stub target {target} must not report success"
    assert "not built yet" in result.stdout + result.stderr
