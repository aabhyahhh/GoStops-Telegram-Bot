"""`make loop-demo` [design: feedback loop, part 5]: a mistake, a person's correction, an approved lesson, the
same message again, and the lesson taken back. No key, and the same words every time."""

import io
import json
import os
import subprocess
from datetime import datetime, timedelta

import pytest

from agent import db, lessons, replies
from eval import loop, run
from mock import faults, seed
from tests.test_pipeline import request, understood

LINE = '"library" is the name of room 204.'
ASKS = understood(request("id_upload_issue", "ask", asked="booking"))
ACTS = understood(request("id_upload_issue", "act", room="204"))


def scripted(with_lesson=ACTS, without=ASKS):
    """The model reads the room only when it has been given the line."""

    def model(messages, **params):
        answer = with_lesson if LINE in messages[0]["content"] else without
        return {"content": json.dumps(answer), "prompt_tokens": 1, "completion_tokens": 1}

    return model


def played(folder, llm=None, answer="y"):
    """(what the demo printed, the questions it asked)"""
    out, prompts = io.StringIO(), []

    def ask(prompt):
        prompts.append(prompt)
        return answer

    loop.demo(folder, llm or scripted(), ask=ask, out=out)
    return out.getvalue(), prompts


def stored(folder):
    store = lessons.open_store(folder / "lessons.db")
    return [(x.room_name, x.room, x.status) for x in lessons.listed(store)]


def step(text, number):
    """The lines under "Step <number>", up to the next step."""
    return text.split(f"## Step {number}", 1)[1].split("\n## Step ", 1)[0]


def test_the_whole_loop_is_shown_in_order(tmp_path):
    text, prompts = played(tmp_path)
    assert [line.split(":")[0] for line in text.splitlines() if line.startswith("## Step ")] == [
        f"## Step {n}" for n in range(1, 7)]  # fmt: skip
    assert "EXAMPLE DATA" in step(text, 1)
    assert "library room wale guest ka ID upload nahi ho raha" in step(text, 2)
    assert "agent [ask]" in step(text, 2)
    assert replies.say("english", "ask.booking") in step(text, 2) and "presses 👎" in step(text, 2)
    report_page = step(text, 3)
    assert report_page.index("EXAMPLE DATA") < report_page.index("# Weekly report")
    assert "| id_upload_issue | unlabelled | no tool | 1 | 1 | live.db#1 | none |" in report_page
    assert LINE in step(text, 4) and "[proposed]" in step(text, 4) and "[approved]" in step(text, 4)
    assert "cases whose message uses the name: none" in step(text, 4)
    assert "agent [act]" in step(text, 5) and "GS11204" in step(text, 5)
    assert "retry_id_upload: read back and confirmed" in step(text, 5)
    assert "| id_upload_issue | U3 | no tool | 1 | 1 | live.db#1 | lesson approved |" in step(text, 5)
    assert "[rolled_back]" in step(text, 6) and "agent [ask]" in step(text, 6)
    assert len(prompts) == 1 and "[y/N]" in prompts[0]
    assert stored(tmp_path) == [("library", "204", "rolled_back")]


@pytest.mark.parametrize("answer", ["n", "", "later", "yess"])
def test_without_a_yes_nothing_is_approved_and_the_demo_stops(tmp_path, answer):
    text, _ = played(tmp_path, answer=answer)
    assert "Nothing was approved." in step(text, 4) and "## Step 5" not in text
    assert stored(tmp_path) == [("library", "204", "proposed")]


@pytest.mark.parametrize("yes", ["y", "Y", " yes "])
def test_any_plain_yes_will_do(tmp_path, yes):
    assert "## Step 6" in played(tmp_path, answer=yes)[0]


def test_two_runs_print_the_same_words(tmp_path):
    first, second = (played(tmp_path / name)[0] for name in ("one", "two"))
    assert first == second and str(tmp_path) not in first and "/" + "var" not in first


@pytest.mark.parametrize("llm, why", [
    (scripted(without=ACTS), "step 2"),  # it did not ask before the lesson
    (scripted(with_lesson=ASKS), "step 5"),  # the lesson did not help
])  # fmt: skip
def test_a_demo_that_does_not_go_as_told_fails_and_says_where(tmp_path, llm, why):
    with pytest.raises(loop.DemoFailed, match=why):
        played(tmp_path, llm)


def test_the_demo_runs_on_a_clock_of_its_own(tmp_path):
    """Two runs a few seconds apart look alike whatever the clock, so the date itself is checked."""
    assert "# Weekly report, 24 Nov 10:01 to 01 Dec 10:01 (IST)" in played(tmp_path)[0]


def test_the_approval_in_the_demo_is_the_real_check_and_a_refusal_stops_it(tmp_path, monkeypatch):
    seen = []

    def refuses(lesson, others):
        seen.append(lesson.room_name)
        return loop.Gate(False, ["D6"], ["D6"], [], [])

    monkeypatch.setattr(loop, "check_lesson", refuses)
    with pytest.raises(loop.DemoFailed, match="(?s)step 4.*would stop passing: D6"):
        played(tmp_path)
    assert seen == ["library"] and stored(tmp_path) == [("library", "204", "proposed")]


def test_a_change_that_cannot_be_read_back_fails_the_demo(tmp_path, monkeypatch):
    real = faults.Toolbox
    silent = [{"tool": "retry_id_upload", "kind": "silent_noop", "times": 9}]

    class Silent(real):
        def __init__(self, conn, injected=None):  # only the demo's own: the check's cases bring their own
            super().__init__(conn, silent if injected is None else injected)

    monkeypatch.setattr(faults, "Toolbox", Silent)
    with pytest.raises(loop.DemoFailed, match="step 5"):
        played(tmp_path)


def test_a_lesson_still_used_after_the_rollback_fails_the_demo(tmp_path):
    asked_without = []

    def model(messages, **params):
        if LINE in messages[0]["content"]:
            return scripted()(messages)
        asked_without.append(1)
        return scripted(without=ASKS if len(asked_without) == 1 else ACTS)(messages)

    with pytest.raises(loop.DemoFailed, match="step 6"):
        played(tmp_path, model)


def test_the_example_log_is_two_weeks_of_made_up_requests(tmp_path):
    now = datetime.fromisoformat(seed.EVAL_CLOCK)
    loop.example_log(tmp_path / "example.db", now)
    conn = db.connect(tmp_path / "example.db")
    rows = conn.execute("SELECT * FROM requests ORDER BY id").fetchall()
    assert len(rows) >= 20 and {r["agent_version"] for r in rows} == {"example"}
    assert all(r["raw_text"].startswith("(example)") for r in rows)
    times = [datetime.fromisoformat(r["ts"]) for r in rows]
    assert now - timedelta(days=14) <= min(times) and max(times) < now
    assert {t >= now - timedelta(days=7) for t in times} == {True, False}  # both weeks


def test_the_saved_answers_play_the_demo_through_with_no_key(tmp_path):
    text, _ = played(tmp_path, run.RecordedLLM(run.RECORDINGS / "loop"))
    assert "agent [act]" in step(text, 5) and "## Step 6" in text


def test_make_loop_demo_with_a_yes_prints_the_same_thing_twice_with_no_key():
    env = {k: v for k, v in os.environ.items() if k not in ("GROQ_API_KEY", "LLM_MODEL")}
    runs = [subprocess.run(["make", "-s", "loop-demo", "YES=1"], cwd=loop.ROOT, env=env, capture_output=True,
                           text=True) for _ in range(2)]  # fmt: skip
    assert [r.returncode for r in runs] == [0, 0], runs[0].stderr
    assert runs[0].stdout == runs[1].stdout and "## Step 6" in runs[0].stdout and "(YES=1)" in runs[0].stdout


def test_make_loop_demo_left_unanswered_approves_nothing():
    done = subprocess.run(["make", "-s", "loop-demo"], cwd=loop.ROOT, input="", capture_output=True,
                          text=True)  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert "Nothing was approved." in done.stdout and "## Step 5" not in done.stdout


def test_make_loop_demo_is_live_only_when_asked():
    plan = subprocess.run(["make", "-n", "loop-demo"], cwd=loop.ROOT, capture_output=True, text=True).stdout
    assert "--live" not in plan and "--yes" not in plan
    plan = subprocess.run(["make", "-n", "loop-demo", "YES=1", "LIVE=1"], cwd=loop.ROOT, capture_output=True,
                          text=True).stdout  # fmt: skip
    assert "--live" in plan and "--yes" in plan
