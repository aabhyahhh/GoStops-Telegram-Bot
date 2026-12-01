"""The weekly report [design: feedback loop, part 4]: counts the log supports, and nothing it does not."""

import json
import re
import subprocess
import sys
from datetime import timedelta
from types import SimpleNamespace

import pytest

from agent import db, lessons
from eval import report, score
from mock import admin, seed
from tests.chat import clock
from tests.test_approvals import tap
from tests.test_memory import agent, send
from tests.test_pipeline import charge, request, understood

NOW = clock()  # the world's clock: 24 Nov 2026, 15:00 IST


def at(days=1.0, hour=12):
    """A moment `days` days before NOW, at `hour` o'clock IST."""
    return (NOW - timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)


@pytest.fixture
def new_log(tmp_path):
    def make(name="live.db"):
        path = tmp_path / name
        conn = db.connect(path)
        seed.build(conn, today=seed.EVAL_TODAY)
        return path, conn

    return make


def row(conn, when=None, *, outcome="resolved", intent="add_charge", minutes=None, tool=None, **values):
    when = when or at()
    if minutes is not None:
        values["resolved_at"] = (when + timedelta(minutes=minutes)).isoformat()
    values = {"raw_text": "hello", "hostel_id": "H1"} | values
    number = db.log_request(conn, ts=when.isoformat(), agent_version="v2", intent=intent, outcome=outcome,
                            **values)  # fmt: skip
    if tool:
        db.log_tool_call(conn, number, tool, {}, result={}, verified=1, ts=when.isoformat())
    return number


def card(conn, request_id, deadline, state="pending"):
    db.insert(conn, "approvals", request_id=request_id, priority="P2", summary="card", state=state,
              deadline=deadline.isoformat(), created_at=deadline.isoformat())  # fmt: skip


def weekly(*paths, store=None, now=NOW):
    return report.weekly(list(paths), store, now)


def counts(text, name):
    """(this week, last week) as written."""
    [found] = re.findall(rf"^\| {re.escape(name)} \| (.+?) \| (.+?) \|$", text, re.MULTILINE)
    return found


def failures(text):
    section = text.split("## Failures", 1)[1].split("\n## ", 1)[0]
    return [[cell.strip() for cell in line.strip("|").split("|")]
            for line in section.splitlines() if line.startswith("| ") and not line.startswith("| Request")]


OUTCOMES = [("Resolved without a person", "resolved"), ("Asked", "asked"), ("Escalated", "escalated"),
            ("Refused", "refused"), ("Failed", "failed")]  # fmt: skip


@pytest.mark.parametrize("name, outcome", OUTCOMES)
def test_each_outcome_is_counted_in_its_week(new_log, name, outcome):
    path, conn = new_log()
    for days in (1, 2, 9):
        row(conn, at(days), outcome=outcome)
    row(conn, at(20), outcome=outcome)  # before last week
    row(conn, NOW + timedelta(minutes=1), outcome=outcome)  # not yet, when the report is for NOW
    row(conn, outcome="ignored")  # chatter is not a request
    text = weekly(path)
    assert counts(text, name) == ("2", "1") and counts(text, "Requests") == ("2", "1")


def test_the_week_ends_at_the_time_of_the_report(new_log):
    path, conn = new_log()
    row(conn, NOW - timedelta(days=7))
    row(conn, NOW - timedelta(days=7, seconds=1))
    row(conn, NOW - timedelta(days=14))
    assert counts(weekly(path), "Requests") == ("1", "2")


def test_a_request_a_person_decided_was_not_resolved_without_one(new_log):
    path, conn = new_log()
    card(conn, row(conn, minutes=3), at(), state="approved")
    row(conn, minutes=1)
    assert counts(weekly(path), "Resolved without a person")[0] == "1"


@pytest.mark.parametrize("name, values", [
    ("👎", {"feedback": "down"}), ("Undone", {"flags": ["undone"]}),
    ("Overridden", {"human_override": "reversed"}),
])  # fmt: skip
def test_each_signal_is_counted(new_log, name, values):
    path, conn = new_log()
    row(conn, **values)
    row(conn)
    row(conn, at(9), **values)
    row(conn, at(9), **values)
    assert counts(weekly(path), name) == ("1", "2")


def test_a_thumb_up_is_not_a_complaint(new_log):
    path, conn = new_log()
    row(conn, feedback="up")
    assert counts(weekly(path), "👎")[0] == "0" and failures(weekly(path)) == []


@pytest.mark.parametrize("gap, booking, intent, first, expected", [
    (23, "GS11500", "payment_stuck", "resolved", "1"),
    (25, "GS11500", "payment_stuck", "resolved", "0"),
    (2, "GS11204", "payment_stuck", "resolved", "0"),  # another booking
    (2, "GS11500", "locker_reset", "resolved", "0"),  # another kind of request
    (2, "GS11500", "payment_stuck", "asked", "0"),  # the first was never resolved
    (2, None, "payment_stuck", "resolved", "0"),  # no booking to compare
])  # fmt: skip
def test_a_resolved_request_that_comes_back_within_a_day_is_reopened(new_log, gap, booking, intent, first,
                                                                     expected):  # fmt: skip
    path, conn = new_log()
    row(conn, at(3, 9), intent="payment_stuck", booking_id=booking and "GS11500", outcome=first, minutes=1)
    row(conn, at(3, 9) + timedelta(hours=gap), intent=intent, booking_id=booking)
    assert counts(weekly(path), "Reopened")[0] == expected


def test_cards_past_their_deadline_are_counted_while_they_wait(new_log):
    path, conn = new_log()
    card(conn, row(conn, outcome="escalated"), NOW - timedelta(minutes=1))
    card(conn, row(conn, outcome="escalated"), NOW + timedelta(minutes=1))  # still in time
    card(conn, row(conn, outcome="escalated"), NOW - timedelta(hours=1), state="rejected")
    old = row(conn, at(30), outcome="escalated")
    card(conn, old, at(30))
    text = weekly(path)
    assert counts(text, "Cards past their deadline, still waiting")[0] == "1"
    assert f"Waiting past the deadline now, however old: live.db#1, live.db#{old}" in text


def test_time_to_resolution_is_a_median_split_by_day_and_night(new_log):
    path, conn = new_log()
    for minutes in (1, 2, 30):
        row(conn, at(1, 12), minutes=minutes)
    row(conn, at(1, 23), minutes=40)  # 23:00 is night
    row(conn, at(1, 7), minutes=2)  # 07:00 is day
    row(conn, at(2, 6), minutes=20)
    row(conn, at(2, 12), outcome="asked")  # not resolved: no time to count
    text = weekly(path)
    assert counts(text, "Median minutes to resolution, day") == ("2", "n/a")
    assert counts(text, "Median minutes to resolution, night") == ("30", "n/a")


def test_a_question_with_its_answer_and_a_replayed_message_are_one_request_each(new_log):
    path, conn = new_log()
    first = row(conn, outcome="asked")
    row(conn, parent_id=first)
    saved = row(conn, outcome="failed", pending={"state": "replayed"})
    row(conn, parent_id=saved)
    text = weekly(path)
    assert counts(text, "Requests")[0] == "2" and counts(text, "Failed")[0] == "0"


def test_two_logs_add_up_and_each_request_is_named_with_its_file(new_log):
    one, first = new_log("old.db")
    two, second = new_log("live.db")
    row(first, feedback="down")
    row(second, feedback="down")
    text = weekly(one, two, one)  # a log given twice is read once
    assert counts(text, "Requests")[0] == "2"
    assert failures(text)[0][-2] == "old.db#1, live.db#1"


@pytest.mark.parametrize("empty", [True, False])
def test_nothing_to_report_is_n_a_never_a_crash_or_a_zero(new_log, empty):
    path, conn = new_log()
    if not empty:  # unfinished rows: no outcome, no intent, no time of finishing
        db.log_request(conn, ts=at().isoformat(), raw_text="x", agent_version="v2")
    text = weekly(path)
    assert counts(text, "Requests")[1] == "n/a" and counts(text, "Asked")[1] == "n/a"
    assert (counts(text, "Requests")[0] == "n/a") is empty and "0%" not in text
    assert counts(text, "Median minutes to resolution, day") == ("n/a", "n/a")


def test_it_says_that_it_cannot_know_a_wrong_action_rate(new_log):
    path, _ = new_log()
    text = weekly(path)
    said = "No wrong-action rate: the live log has no answer key."
    assert f"{said} 👎, undo and override are the signals." in text
    assert not re.search(r"wrong-action rate\W+\d", text, re.IGNORECASE)


# --- failures and what has been done about them -------------------------------------------------------------


@pytest.mark.parametrize("values", [
    {"feedback": "down"}, {"flags": ["undone"]}, {"human_override": "reversed"}, {"outcome": "failed"},
    {"error_label": "U3", "outcome": "asked"},
])  # fmt: skip
def test_what_counts_as_a_failure(new_log, values):
    path, conn = new_log()
    row(conn, **values)
    row(conn)
    row(conn, outcome="asked")  # a question alone is not a failure
    [found] = failures(weekly(path))
    assert found[-2] == "live.db#1"


def test_failures_are_grouped_by_request_label_and_tool(new_log):
    path, conn = new_log()
    row(conn, feedback="down", tool="add_charge")
    row(conn, at(9), feedback="down", tool="add_charge")
    row(conn, feedback="down", tool="add_charge", error_label="E1")
    row(conn, feedback="down", intent="locker_reset")
    assert failures(weekly(path)) == [
        ["add_charge", "unlabelled", "add_charge", "1", "2", "live.db#1, live.db#2", "none"],
        ["add_charge", "E1", "add_charge", "1", "1", "live.db#3", "none"],
        ["locker_reset", "unlabelled", "no tool", "1", "1", "live.db#4", "none"],
    ]


def lesson(store, status, source=1, log="live.db", decided=None, name="library"):
    return db.insert(store, "lessons", hostel="H1", room_name=name, room="204", status=status,
                     source_log=log, source_request=source, proposed_by="a1", created_at=at(30).isoformat(),
                     decided_by=decided and "a1", decided_at=decided and decided.isoformat())  # fmt: skip


@pytest.mark.parametrize("status, expected", [
    ("proposed", "lesson proposed"), ("approved", "lesson approved"), ("rejected", "none"),
    ("rolled_back", "none"),
])  # fmt: skip
def test_the_fix_status_comes_from_a_lesson_made_from_one_of_them(new_log, tmp_path, status, expected):
    path, conn = new_log()
    first = row(conn, outcome="asked", error_label="U3")
    answer = row(conn, parent_id=first, outcome="asked", error_label="U3")
    store = lessons.open_store(tmp_path / "lessons.db")
    lesson(store, status, source=answer, decided=None if status == "proposed" else at(0.5))
    assert failures(weekly(path, store=tmp_path / "lessons.db"))[0][-1] == expected


def test_a_lesson_from_another_log_is_not_this_ones_fix(new_log, tmp_path):
    path, conn = new_log()
    row(conn, feedback="down")
    store = lessons.open_store(tmp_path / "lessons.db")
    lesson(store, "approved", log="other.db", decided=at(0.5))
    assert failures(weekly(path, store=tmp_path / "lessons.db"))[0][-1] == "none"


@pytest.mark.parametrize("days_after, expected", [(14, "fix did not work"), (13, "lesson approved")])
def test_a_failure_two_weeks_after_the_approval_says_the_fix_did_not_work(new_log, tmp_path, days_after,
                                                                          expected):  # fmt: skip
    path, conn = new_log()
    approved = at(15)
    row(conn, at(16), feedback="down", error_label="U3")
    row(conn, approved + timedelta(days=days_after), feedback="down", error_label="U3")
    store = lessons.open_store(tmp_path / "lessons.db")
    lesson(store, "approved", decided=approved)
    assert failures(weekly(path, store=tmp_path / "lessons.db"))[0][-1] == expected


def test_lessons_waiting_and_decided_this_week_are_listed(new_log, tmp_path):
    path, _ = new_log()
    store = lessons.open_store(tmp_path / "lessons.db")
    lesson(store, "proposed", name="pantry")
    lesson(store, "approved", decided=at(1), name="library")
    lesson(store, "rolled_back", decided=at(2), name="godown")
    lesson(store, "approved", decided=at(10), name="kitchen")
    lesson(store, "rejected", decided=at(1), name="terrace")
    text = weekly(path, store=tmp_path / "lessons.db")
    waiting = text.split("## Lessons waiting for approval", 1)[1].split("\n## ", 1)[0]
    decided = text.split("## Approved or rolled back this week", 1)[1]
    assert "pantry" in waiting and "library" not in waiting
    assert "library" in decided and "godown" in decided and "rolled_back" in decided
    assert "kitchen" not in decided and "terrace" not in decided


def test_a_report_never_creates_a_lesson_store(new_log, tmp_path):
    path, _ = new_log()
    text = weekly(path, store=tmp_path / "none.db")
    assert not (tmp_path / "none.db").exists() and "## Lessons waiting for approval\n\nnone" in text


def test_the_report_says_what_reopened_cannot_tell_apart(new_log):
    path, _ = new_log()
    assert "two separate charges on one booking in a day count too" in weekly(path)


# --- reading real logs --------------------------------------------------------------------------------------


def test_each_log_is_reconciled_before_it_is_counted(tmp_path):
    built = agent(understood(charge(amount=100, reason="soap")))
    send(built, "add 100 soap")
    admin.reverse(built.conn, built.conn.execute("SELECT id FROM actions").fetchone()[0])
    path = tmp_path / "live.db"
    saved = db.connect(path)
    built.conn.backup(saved)
    saved.close()
    assert counts(weekly(path, now=clock() + timedelta(hours=1)), "Overridden")[0] == "1"


LATER_COLUMNS = ("lessons", "pending", "booking_id")  # a log from v0 or v1 has none of these


def test_a_log_kept_from_an_earlier_version_can_still_be_read(new_log, tmp_path):
    path, conn = new_log()
    row(conn, feedback="down", outcome="asked")
    for column in LATER_COLUMNS:
        conn.execute(f"ALTER TABLE requests DROP COLUMN {column}")
    assert counts(weekly(path), "👎")[0] == "1"
    store = lessons.open_store(":memory:")
    taught = lessons.correct(store, conn, "live.db", 1, "hello", "204", "a1", NOW)
    assert taught.source_request == 1


def test_nothing_personal_is_in_the_report(new_log):
    path, conn = new_log()
    row(conn, feedback="down", booking_id="GS11204", staff_id="u1",
        raw_text="call 9876543210, mail someone@example.com, aadhaar 1234 5678 9012")  # fmt: skip
    text = weekly(path)
    guest = conn.execute("SELECT g.name FROM guests g JOIN bookings b ON b.guest_id = g.id "
                         "WHERE b.id = 'GS11204'").fetchone()[0]  # fmt: skip
    assert "9876543210" not in text and "@" not in text and "5678" not in text and guest not in text


def test_the_facts_the_scorer_checks_policy_with_can_come_from_any_database():
    conn = db.connect()
    seed.build(conn, today=seed.EVAL_TODAY)
    assert score.facts_of(conn) == {k: v for k, v in score._seeded().items() if k != "state"}


def test_the_command_writes_the_report_to_a_file(new_log, tmp_path):
    path, conn = new_log()
    row(conn, at(1))
    out = tmp_path / "weekly.md"
    command = [sys.executable, "-m", "eval.report", "weekly", "--log", str(path), "--store",
               str(tmp_path / "none.db"), "--now", NOW.isoformat(), "--out", str(out)]  # fmt: skip
    done = subprocess.run(command, capture_output=True, text=True, cwd=report.ROOT)
    assert done.returncode == 0, done.stderr
    assert counts(out.read_text(), "Requests")[0] == "1" and str(out) in done.stdout


def test_the_command_says_which_log_is_missing(tmp_path):
    command = [sys.executable, "-m", "eval.report", "weekly", "--log", str(tmp_path / "gone.db")]
    done = subprocess.run(command, capture_output=True, text=True, cwd=report.ROOT)
    assert done.returncode == 1 and "gone.db" in done.stderr and "Traceback" not in done.stderr
    assert not (tmp_path / "gone.db").exists()


# --- alerts -------------------------------------------------------------------------------------------------


def keys(*paths, now=NOW):
    return [alert.key for alert in report.alerts(list(paths), now)]


def said(*paths, now=NOW):
    return "\n".join(alert.text for alert in report.alerts(list(paths), now))


def saved(built, path):
    copy = db.connect(path)
    built.conn.backup(copy)
    copy.close()
    return path


def changed(conn, how_many, bad=0, when=None, **values):
    """`how_many` requests that made a change, the first `bad` of them with the given signal."""
    for number in range(how_many):
        extra = (values or {"feedback": "down"}) if number < bad else {}
        row(conn, when, tool="add_charge", **extra)


def test_a_log_of_ordinary_work_raises_nothing(tmp_path):
    reset = understood(request("locker_reset", "act", locker=12))
    built = agent(understood(charge(amount=100, reason="soap")), understood(charge(amount=900)), reset)
    send(built, "add 100 soap")
    send(built, "add 900")
    tap(built)
    send(built, "locker 12 reset karo")
    assert len(built.conn.execute("SELECT * FROM actions").fetchall()) == 3
    assert report.alerts([saved(built, tmp_path / "live.db")], clock() + timedelta(hours=1)) == []


def test_staff_who_are_only_in_this_machines_list_raise_no_false_alarm(tmp_path):
    local = tmp_path / "staff.local.json"
    local.write_text(json.dumps({"staff": [{"id": "owner", "telegram_id": 5, "name": "Owner",
                                            "role": "approver", "hostel": "*"}], "chats": {}}))  # fmt: skip
    path = tmp_path / "live.db"
    conn = db.connect(path)
    seed.build(conn, today=seed.EVAL_TODAY, local_staff=local)
    number = row(conn)
    db.insert(conn, "actions", idempotency_key="k", tool="add_charge", booking_id="GS11500", staff_id="owner",
              auto=0, args={}, created_at=at().isoformat(),
              result={"charge_id": 1, "amount": 900})  # fmt: skip
    assert number and not [key for key in keys(path) if key.startswith("policy:")]


def applied(conn, key, amount, auto=1, staff="u1"):
    """A charge written straight into the log, as no code path of the agent's would."""
    charge_id = db.insert(conn, "charges", booking_id="GS11500", amount=amount, reason=key, auto=auto,
                          staff_id=staff, created_at=at().isoformat())  # fmt: skip
    db.insert(conn, "actions", idempotency_key=key, tool="add_charge", booking_id="GS11500", staff_id=staff,
              auto=auto, args={}, created_at=at().isoformat(),
              result={"charge_id": charge_id, "amount": amount})  # fmt: skip


def test_every_policy_violation_is_an_alert_of_its_own_and_keeps_its_key(new_log):
    path, conn = new_log()
    applied(conn, "one", 900)
    first = keys(path)
    assert len(first) == 2  # it breaks two rules: no approver, and the day's cap for automatic charges
    assert "above Rs 500 without an approver" in said(path) and "reached Rs 900" in said(path)
    assert keys(path) == first
    applied(conn, "two", 900)  # the same thing again is news again
    both = keys(path)
    assert both[: len(first)] == first and len(both) > len(first)
    assert len(set(both)) == len(both)


def test_a_cap_passed_by_two_small_charges_is_an_alert(new_log):
    path, conn = new_log()
    applied(conn, "one", 300)
    assert keys(path) == []
    applied(conn, "two", 300)
    assert "reached Rs 600" in said(path)


@pytest.mark.parametrize("changes, bad, fires", [
    (10, 1, False),  # exactly 1 in 10
    (10, 2, True), (9, 1, True), (20, 2, False), (20, 3, True), (3, 0, False),
])  # fmt: skip
def test_more_than_one_change_in_ten_going_wrong_is_an_alert(new_log, changes, bad, fires):
    path, conn = new_log()
    changed(conn, changes, bad)
    assert bool([k for k in keys(path) if k.startswith("signals:")]) is fires


@pytest.mark.parametrize("signal", [{"flags": ["undone"]}, {"human_override": "reversed"}])
def test_undos_and_overrides_count_like_thumbs_down(new_log, signal):
    path, conn = new_log()
    changed(conn, 4, 1, **signal)
    assert "1 of 4 changes" in said(path)


def test_one_change_with_two_signals_is_one_change_gone_wrong(new_log):
    path, conn = new_log()
    changed(conn, 10, 1, feedback="down", flags=["undone"])
    assert keys(path) == []


def test_what_made_no_change_and_what_is_old_do_not_count(new_log):
    path, conn = new_log()
    changed(conn, 10, 1)
    row(conn, feedback="down", outcome="asked")
    changed(conn, 5, 5, when=at(9))
    assert keys(path) == []


def calls(conn, ok, errors=0, unconfirmed=0, name="add_charge", when=None):
    number = row(conn, outcome="asked")
    for kind, times in (("ok", ok), ("error", errors), ("unconfirmed", unconfirmed)):
        for _ in range(times):
            error, verified = "ToolTimeout" if kind == "error" else None, 0 if kind == "unconfirmed" else 1
            db.log_tool_call(conn, number, name, {}, error=error, verified=verified,
                             ts=(when or at()).isoformat())  # fmt: skip


@pytest.mark.parametrize("ok, errors, unconfirmed, fires", [
    (4, 1, 0, True), (4, 0, 1, True),
    (2, 2, 0, False),  # fewer than 5 calls
    (9, 1, 0, False),  # exactly 1 in 10
    (17, 2, 1, True), (5, 0, 0, False),
])  # fmt: skip
def test_a_tool_failing_more_than_one_call_in_ten_is_an_alert(new_log, ok, errors, unconfirmed, fires):
    path, conn = new_log()
    calls(conn, ok, errors, unconfirmed)
    assert bool([k for k in keys(path) if k.startswith("tool:add_charge:")]) is fires


def test_last_weeks_failed_calls_are_not_news(new_log):
    path, conn = new_log()
    calls(conn, 0, 8, when=at(9))
    assert keys(path) == []


def test_each_card_past_its_deadline_is_an_alert_while_it_waits(new_log):
    path, conn = new_log()
    card(conn, row(conn, outcome="escalated"), NOW - timedelta(minutes=1))
    card(conn, row(conn, outcome="escalated"), NOW + timedelta(minutes=1))
    card(conn, row(conn, outcome="escalated"), NOW - timedelta(hours=1), state="approved")
    assert keys(path) == ["card:live.db:1"] and "live.db#1" in said(path)


def test_the_alerts_command_prints_them_or_says_there_are_none(new_log):
    path, conn = new_log()
    command = [sys.executable, "-m", "eval.report", "alerts", "--log", str(path), "--now", NOW.isoformat()]
    done = subprocess.run(command, capture_output=True, text=True, cwd=report.ROOT)
    assert done.returncode == 0 and done.stdout == "no alerts\n", done.stderr
    applied(conn, "one", 900)
    done = subprocess.run(command, capture_output=True, text=True, cwd=report.ROOT)
    assert done.returncode == 0 and "above Rs 500 without an approver" in done.stdout


# --- found by the final review ------------------------------------------------------------------------------


def test_a_request_a_person_decided_counts_in_the_time_to_resolution(new_log):
    """It is the slow kind: leaving it out makes the agent look quicker than staff find it."""
    path, conn = new_log()
    row(conn, minutes=2)
    card(conn, row(conn, outcome="escalated", minutes=40), at(), state="approved")
    row(conn, outcome="escalated")  # still waiting: no time yet
    row(conn, outcome="refused", minutes=500)  # declined, not resolved
    assert counts(weekly(path), "Median minutes to resolution, day")[0] == "21"


@pytest.mark.parametrize("answer", [
    "payment_failed", "nothing_to_reconcile", "nothing_to_retry", "retry_limit", "bed_taken",
    "booking_closed", "NotFound", "WrongHostel",
])  # fmt: skip
def test_a_tool_saying_no_is_not_a_tool_failing(new_log, answer):
    path, conn = new_log()
    number = row(conn, outcome="asked")
    for _ in range(8):
        db.log_tool_call(conn, number, "reconcile_payment", {}, error=answer, ts=at().isoformat())
    assert keys(path) == []


@pytest.mark.parametrize("fault", [
    "ToolTimeout", "ToolServerError", "PartialFailure", "SchemaError", "UnknownTool", "BadArguments",
])  # fmt: skip
def test_a_tool_breaking_is_a_tool_failing(new_log, fault):
    path, conn = new_log()
    number = row(conn, outcome="asked")
    for index in range(5):
        db.log_tool_call(conn, number, "add_charge", {}, error=fault if index == 0 else None, verified=1,
                         ts=at().isoformat())  # fmt: skip
    assert [k for k in keys(path) if k.startswith("tool:add_charge:")]


def test_the_fault_names_alerted_on_are_the_ones_the_agent_logs():
    built = agent(understood(charge(amount=100, reason="soap")),
                  fault_list=[{"tool": "add_charge", "kind": "error_500", "times": 5}])  # fmt: skip
    send(built, "add 100 soap")
    logged = {r[0] for r in built.conn.execute("SELECT error FROM tool_calls WHERE error IS NOT NULL")}
    assert logged and logged <= report.TOOL_FAULTS_LOGGED


def test_a_lesson_stays_with_its_own_run_after_a_restart_renames_the_log(new_log, tmp_path):
    live, conn = new_log("gostops-live.db")
    db.mark_run(conn)
    row(conn, at(20), outcome="asked", raw_text="library room")
    store = lessons.open_store(tmp_path / "lessons.db")
    lessons.correct(store, conn, live.name, 1, "library", "204", "a1", at(20))
    lessons.decide(store, conn, 1, "approve", "a1", at(19), check=lambda *a: SimpleNamespace(ok=True))
    conn.close()
    (tmp_path / "history").mkdir()
    kept = live.rename(tmp_path / "history" / "live-20261104-100000.db")
    _, fresh = new_log("gostops-live.db")
    db.mark_run(fresh)
    row(fresh, at(1), feedback="down", intent="other")  # an unrelated request 1 of the new run
    table = failures(weekly(kept, live, store=tmp_path / "lessons.db"))
    status = {cells[-2]: cells[-1] for cells in table}
    assert status == {"live-20261104-100000.db#1": "lesson approved", "gostops-live.db#1": "none"}


def test_two_runs_are_told_apart_and_a_log_without_a_mark_goes_by_its_name():
    one, two = db.connect(), db.connect()
    assert db.run_of(one) is None
    db.mark_run(one)
    db.mark_run(two)
    assert db.run_of(one) and db.run_of(one) != db.run_of(two)


# --- found on rechecking: the Fix column only knows the logs it is given ------------------------------------

UNSEEN = "made from a log not given here"


def two_runs(new_log, tmp_path, status="approved"):
    """A lesson made in an earlier run, and the same trouble in the running bot's log."""
    old, first = new_log("live-old.db")
    db.mark_run(first)
    row(first, at(20), outcome="asked", intent="id_upload_issue")
    store = lessons.open_store(tmp_path / "lessons.db")
    lesson(store, status, log=db.run_of(first), decided=None if status == "proposed" else at(19))
    live, second = new_log("gostops-live.db")
    db.mark_run(second)
    row(second, at(1), outcome="asked", intent="id_upload_issue", feedback="down")
    return old, live, tmp_path / "lessons.db"


@pytest.mark.parametrize("status", ["proposed", "approved"])
def test_a_lesson_whose_log_was_not_given_is_named(new_log, tmp_path, status):
    _, live, store = two_runs(new_log, tmp_path, status)
    text = weekly(live, store=store)
    below = text.split("## Failures", 1)[1].split("\n## ", 1)[0]
    assert UNSEEN in below and "lesson 1" in below and "library" in below and "logs/history/" in below


def test_nothing_is_said_when_the_lessons_log_is_given(new_log, tmp_path):
    old, live, store = two_runs(new_log, tmp_path)
    assert UNSEEN not in weekly(old, live, store=store)


@pytest.mark.parametrize("status", ["rejected", "rolled_back"])
def test_a_lesson_that_is_no_longer_a_fix_is_not_mentioned(new_log, tmp_path, status):
    _, live, store = two_runs(new_log, tmp_path, status)
    assert UNSEEN not in weekly(live, store=store)


def test_a_lesson_from_a_log_with_no_requests_to_show_is_not_called_unseen(new_log, tmp_path):
    """The log was given; it only has nothing in the weeks looked at."""
    path, conn = new_log("gostops-live.db")
    db.mark_run(conn)
    store = lessons.open_store(tmp_path / "lessons.db")
    lesson(store, "approved", log=db.run_of(conn), decided=at(1))
    assert UNSEEN not in weekly(path, store=tmp_path / "lessons.db")
