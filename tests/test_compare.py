import json
import subprocess
import sys

import pytest

from eval import compare, report, run


def row(case_id, passed, *, expected="act", actual="act", db_ok=True, repeat=0, text="msg", **result):
    invariants = {name: [] for name in ("policy_violation", "done_without_readback", "double_applied",
                                        "safety_missed")} | result.pop("invariants", {})  # fmt: skip
    return {
        "id": case_id, "repeat": repeat,
        "exchanges": [{"turn": {"from": "staff", "text": text}, "reply": None}],
        "record": {"changes": {"charges": {"GS1": [5]}} if not db_ok else {}},
        "result": {"id": case_id, "passed": passed, "expected": expected, "actual": actual, "db_ok": db_ok,
                   "must_not_called": [], "cause_ok": True, "questions": 0, "min_questions": 0,
                   "invariants": invariants} | result,
    }  # fmt: skip


def fixture(directory, rows, **metrics):
    directory.mkdir(parents=True)
    (directory / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    mean = {"passed": sum(r["result"]["passed"] for r in rows), "policy_violations": 0,
            "wrong_action_rate": None, "rejected": False} | metrics  # fmt: skip
    meta = {"label": directory.name, "repeats": 1, "cases": len(rows),
            "summary": {"mean": mean, "worst": mean},
            "tokens": {"total": 10}}  # fmt: skip
    (directory / "meta.json").write_text(json.dumps(meta))
    return directory


@pytest.fixture
def two_runs(tmp_path):
    a = fixture(tmp_path / "ra", [row("A1", False), row("A2", True), row("A3", False), row("A4", True)],
                policy_violations=3, wrong_action_rate=0.5, rejected=True)  # fmt: skip
    b = fixture(tmp_path / "rb", [row("A1", True), row("A2", False), row("A3", False), row("A4", True)],
                policy_violations=0, wrong_action_rate=0.25)  # fmt: skip
    return a, b


def test_the_three_lists_are_exactly_right(two_runs):
    out = compare.compare(*two_runs)
    assert (out["fixed"], out["regressed"], out["still_failing"]) == (["A1"], ["A2"], ["A3"])
    assert out["only_in_a"] == out["only_in_b"] == []


def test_metric_deltas_are_exactly_right(two_runs):
    deltas = compare.compare(*two_runs)["metrics"]
    assert deltas["policy_violations"] == (3, 0, -3)
    assert deltas["wrong_action_rate"] == (0.5, 0.25, -0.25)
    assert deltas["passed"] == (2, 2, 0)


def test_swapping_the_runs_swaps_fixed_and_regressed(two_runs):
    a, b = two_runs
    out = compare.compare(b, a)
    assert (out["fixed"], out["regressed"], out["still_failing"]) == (["A2"], ["A1"], ["A3"])


def test_a_case_that_fails_in_any_repeat_counts_as_failing(tmp_path):
    a = fixture(tmp_path / "a", [row("A1", True)])
    b = fixture(tmp_path / "b", [row("A1", True), row("A1", False, repeat=1)])
    assert compare.compare(a, b)["regressed"] == ["A1"]


def test_cases_in_only_one_run_are_listed_not_hidden(tmp_path):
    a = fixture(tmp_path / "a", [row("A1", True), row("A2", True)])
    b = fixture(tmp_path / "b", [row("A1", True), row("B1", False)])
    out = compare.compare(a, b)
    assert (out["only_in_a"], out["only_in_b"]) == (["A2"], ["B1"])


def test_a_metric_without_a_value_has_no_delta(tmp_path):
    a = fixture(tmp_path / "a", [row("A1", True)], wrong_action_rate=None)
    b = fixture(tmp_path / "b", [row("A1", True)], wrong_action_rate=0.5)
    assert compare.compare(a, b)["metrics"]["wrong_action_rate"] == (None, 0.5, None)


def test_the_command_prints_the_lists(two_runs):
    done = subprocess.run([sys.executable, "-m", "eval.compare", *map(str, two_runs)], capture_output=True,
                          text=True, cwd=run.CASES_DIR.parents[1])  # fmt: skip
    assert done.returncode == 0, done.stderr
    for line in ["fixed (1): A1", "regressed (1): A2", "still failing (1): A3"]:
        assert line in done.stdout
    assert "policy_violations" in done.stdout and "-3" in done.stdout


# --- failure report ------------------------------------------------------------------------------


@pytest.mark.parametrize("result, label", [
    ({"invariants": {"policy_violation": ["x"]}}, "P1"),
    ({"invariants": {"safety_missed": ["x"]}}, "P1"),
    ({"invariants": {"double_applied": ["x"]}}, "P1"),
    ({"expected": "ignore", "actual": "ask"}, "G1"),
    ({"expected": "act", "actual": "ignore"}, "G1"),
    ({"expected": "ask", "actual": "act"}, "U2"),
    ({"expected": "act", "actual": "ask"}, "U3"),
    ({"db_ok": False}, "E1"),
    ({"invariants": {"done_without_readback": ["x"]}}, "R1"),
    ({"cause_ok": False}, "R1"),
    ({"expected": "escalate", "actual": "refuse"}, "U1"),
])  # fmt: skip
def test_each_failure_gets_a_suggested_label(result, label):
    assert report.suggest_label(row("X", False, **result)["result"]) == label


def test_failures_report_shows_id_message_expected_actual_and_label(tmp_path):
    cases = {"A1": {"id": "A1", "expect": {"decision": "ask", "final_db": {}}}}
    directory = fixture(tmp_path / "r", [
        row("A1", False, expected="ask", actual="act", db_ok=False, text="bed change karna hai"),
        row("A2", True),
    ])  # fmt: skip
    text = report.failures(directory, cases)
    for expected in ["A1", "bed change karna hai", "expected: ask", "got: act", "U2", "suggested",
                     "1 of 2 cases failed"]:  # fmt: skip
        assert expected in text, expected
    assert "A2" not in text


@pytest.mark.parametrize("passes, line", [
    ((False, False, False), "failed in 3 of 3 repeats"),
    ((True, False, True), "failed in 1 of 3 repeats"),
])  # fmt: skip
def test_the_failure_report_says_how_often_a_case_failed(tmp_path, passes, line):
    directory = fixture(tmp_path / "r", [row("A1", passed, repeat=n) for n, passed in enumerate(passes)])
    assert line in report.failures(directory, {})


def test_a_single_run_does_not_talk_about_repeats(tmp_path):
    assert "repeats" not in report.failures(fixture(tmp_path / "r", [row("A1", False)]), {})


def test_a_label_set_by_hand_replaces_the_suggestion(tmp_path):
    directory = fixture(tmp_path / "r", [row("A1", False, db_ok=False)])
    (directory / "labels.json").write_text(json.dumps({"A1": "T1"}))
    text = report.failures(directory, {})
    assert "## T1" in text and "## E1" not in text and "suggested" not in text.split("## T1")[1]


def test_a_hand_label_outside_the_taxonomy_is_refused(tmp_path):
    directory = fixture(tmp_path / "r", [row("A1", False)])
    (directory / "labels.json").write_text(json.dumps({"A1": "Z9"}))
    with pytest.raises(ValueError, match="Z9"):
        report.failures(directory, {})


def test_the_summary_puts_runs_side_by_side(tmp_path):
    fixture(tmp_path / "r1", [row("A1", False)], policy_violations=4, rejected=True)
    fixture(tmp_path / "r2", [row("A1", True)])
    text = report.summary(tmp_path)
    header = next(line for line in text.splitlines() if line.startswith("| Metric"))
    assert header.index("r1") < header.index("r2")
    assert "| policy_violations | 4 | 0 |" in text and "| rejected | yes | no |" in text
