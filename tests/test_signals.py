"""The request log as the feedback loop reads it, and the signals that a request may have gone wrong."""

from datetime import datetime, timedelta

import pytest

from agent import bot, buttons, db, lessons, logs, signals
from mock import admin, seed
from tests.chat import OPS_CHAT, clock
from tests.test_approvals import tap
from tests.test_followups import edit
from tests.test_gate import cards
from tests.test_memory import START, agent, send
from tests.test_outage import retry, saved_while_down
from tests.test_pipeline import charge, request, understood

SOAP = understood(charge(amount=100, reason="soap"))
UNDO = understood(request("undo", "act"))
MOVE = understood(request("bed_move", "act", booking_id="GS12345", to_bed=7))
REFUSED = understood(request("pii_request", "refuse"))


def press(built, data, sender="u1"):
    return buttons.press(built.conn, built.agent.toolbox, sender, data, START + timedelta(minutes=2),
                         agent=built.agent)  # fmt: skip


def row(built, number=0):
    return built.rows()[number]


def listed(built):
    return signals.requests(built.conn, "live.db")


def action_id(built, tool="add_charge"):
    return built.conn.execute("SELECT id FROM actions WHERE tool = ?", (tool,)).fetchone()[0]


# --- when a request was finished ---------------------------------------------------------------------------


@pytest.mark.parametrize("answer, outcome", [(SOAP, "resolved"), (REFUSED, "refused")])
def test_a_request_the_agent_finishes_says_when(answer, outcome):
    built = agent(answer)
    send(built, "please")
    finished = datetime.fromisoformat(row(built)["resolved_at"])
    assert row(built)["outcome"] == outcome
    assert timedelta(0) <= finished - datetime.fromisoformat(row(built)["ts"]) < timedelta(seconds=30)


@pytest.mark.parametrize("answer", [
    understood(request("add_charge", "ask", asked="booking", amount=1, reason="x")),
    understood(charge(amount=900)),  # a card is waiting
])  # fmt: skip
def test_an_unfinished_request_has_no_time_of_finishing(answer):
    built = agent(answer)
    send(built, "please")
    assert row(built)["resolved_at"] is None


@pytest.mark.parametrize("kind", ["tap_approve", "tap_reject"])
def test_deciding_a_card_finishes_its_request(kind):
    built = agent(understood(charge(amount=900)))
    send(built, "add 900")
    tap(built, kind)
    assert row(built)["resolved_at"] is not None


def test_an_approval_on_a_booking_that_changed_leaves_the_request_waiting():
    built = agent(understood(charge(amount=900)))
    send(built, "add 900")
    built.conn.execute("UPDATE bookings SET status = 'checked_out' WHERE id = 'GS11500'")
    tap(built)
    assert row(built)["resolved_at"] is None


def test_an_approval_that_fails_leaves_the_request_unfinished():
    built = agent(understood(charge(amount=900)), fault_list=[{"tool": "add_charge", "kind": "error_500",
                                                               "times": 2}])  # fmt: skip
    send(built, "add 900")
    tap(built)
    assert len(cards(built)) == 2 and row(built)["resolved_at"] is None


# --- thumbs ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("sender", ["u1", "u4", "a1"])
def test_staff_of_the_hostel_can_rate_a_reply(sender):
    built = agent(SOAP)
    send(built, "add 100 soap")
    press(built, "down:1", sender)
    assert row(built)["feedback"] == "down"


@pytest.mark.parametrize("sender", ["u3", "unknown"])
def test_nobody_else_can_and_nothing_is_stored(sender):
    built = agent(SOAP)
    send(built, "add 100 soap")
    pressed = press(built, "down:1", sender)
    assert pressed.alert and "staff" in pressed.notice and row(built)["feedback"] is None


def test_a_thumb_on_a_request_that_does_not_exist_fails_cleanly():
    built = agent(SOAP)
    pressed = press(built, "down:999")
    assert pressed.alert and "no longer points" in pressed.notice


# --- undone, and reversed by the central team --------------------------------------------------------------


@pytest.mark.parametrize("how", ["button", "typed"])
def test_an_undone_change_is_marked_on_the_request_that_made_it(how):
    built = agent(SOAP, UNDO)
    send(built, "add 100 soap")
    if how == "button":
        press(built, f"undo:{action_id(built)}")
    else:
        send(built, "undo")
    assert signals.reconcile(built.conn) == {"undone": 1, "reversed": 0}
    assert "undone" in row(built)["flags"] and row(built)["human_override"] is None
    assert signals.reconcile(built.conn) == {"undone": 0, "reversed": 0}


@pytest.mark.parametrize("answer, tool", [(SOAP, "add_charge"), (MOVE, "move_bed")])
def test_a_change_the_central_team_reverses_is_an_override(answer, tool):
    built = agent(answer)
    send(built, "please")
    assert signals.reconcile(built.conn) == {"undone": 0, "reversed": 0}
    said = admin.reverse(built.conn, action_id(built, tool))
    assert "reversed" in said.lower()
    assert signals.reconcile(built.conn) == {"undone": 0, "reversed": 1}
    assert row(built)["human_override"] == "reversed"
    assert signals.reconcile(built.conn) == {"undone": 0, "reversed": 0}


def test_the_admin_tool_refuses_what_it_cannot_reverse():
    built = agent(SOAP, understood(request("locker_reset", "act", locker=12)))
    send(built, "add 100 soap")
    send(built, "locker 12 reset karo")
    for bad in (action_id(built, "reset_locker"), 999):
        with pytest.raises(admin.Refused):
            admin.reverse(built.conn, bad)
    admin.reverse(built.conn, action_id(built))
    with pytest.raises(admin.Refused):
        admin.reverse(built.conn, action_id(built))  # already reversed


def test_the_admin_tool_will_not_move_a_guest_back_onto_a_taken_bed():
    built = agent(MOVE)
    send(built, "bed 7")
    built.conn.execute("INSERT INTO booking_beds (booking_id, bed_id) VALUES ('GS11500', 'H1-203-3')")
    with pytest.raises(admin.Refused, match="not free"):
        admin.reverse(built.conn, action_id(built, "move_bed"))
    held = built.conn.execute("SELECT bed_id FROM booking_beds WHERE booking_id = 'GS12345'").fetchall()
    assert [r[0] for r in held] == ["H1-203-7"]


def test_a_move_the_agent_itself_changed_later_is_not_an_override():
    again = understood(request("bed_move", "act", booking_id="GS12345", to_bed=8))
    built = agent(MOVE, again)
    send(built, "bed 7")
    send(built, "bed 8")
    assert signals.reconcile(built.conn) == {"undone": 0, "reversed": 0}


def test_a_guest_who_checked_out_has_not_reversed_anything():
    built = agent(MOVE)
    send(built, "bed 7")
    built.conn.execute("UPDATE bookings SET status = 'checked_out' WHERE id = 'GS12345'")
    built.conn.execute("DELETE FROM booking_beds WHERE booking_id = 'GS12345'")
    assert signals.reconcile(built.conn) == {"undone": 0, "reversed": 0}


# --- one request, however many rows ------------------------------------------------------------------------


def test_a_question_and_its_answer_are_one_request():
    built = agent(understood(request("payment_stuck", "ask", asked="booking")))
    send(built, "payment stuck")
    send(built, "GS20418", minutes=3)
    [one] = listed(built)
    assert (one.id, one.outcome, one.intent, one.booking_id) == (1, "resolved", "payment_stuck", "GS20418")
    assert one.ts == START + timedelta(minutes=1) and one.tool == "reconcile_payment"
    assert one.resolved_at is not None and one.log == "live.db"


def test_a_message_that_waited_out_an_outage_is_one_request_from_when_it_was_sent():
    built, _ = saved_while_down(SOAP, text="GS11500 pe 100 soap")
    retry(built, 5)
    [one] = listed(built)
    assert (one.outcome, one.ts) == ("resolved", START + timedelta(minutes=1))


def test_two_requests_in_one_message_stay_two_also_after_an_outage():
    both = understood(charge(amount=100, reason="soap"), request("maintenance_report", "act", room="105"))
    built, _ = saved_while_down(both, text="GS11500 pe 100 soap, AC kharab")
    retry(built)
    assert [r.intent for r in listed(built)] == ["add_charge", "maintenance_report"]


def test_what_was_said_about_any_part_of_a_chain_counts_for_the_request():
    built = agent(understood(request("payment_stuck", "ask", asked="booking")))
    send(built, "payment stuck")
    press(built, "down:1")
    send(built, "GS20418")
    press(built, "up:2")
    assert listed(built)[0].feedback == "down"


@pytest.mark.parametrize("how", ["button", "typed"])
def test_an_undone_request_still_names_the_change_it_made(how):
    """The button's undo is logged under the request it takes back; that must not rename what it did."""
    built = agent(SOAP, UNDO)
    send(built, "add 100 soap")
    if how == "button":
        press(built, f"undo:{action_id(built)}")
    else:
        send(built, "undo")
    tools_named = [one.tool for one in listed(built)]
    assert tools_named == (["add_charge"] if how == "button" else ["add_charge", "undo_last_action"])


def test_a_request_without_a_tool_or_a_time_says_so():
    built = agent(understood(request("add_charge", "ask", asked="booking", amount=1, reason="x")))
    send(built, "add 1")
    [one] = listed(built)
    assert (one.tool, one.resolved_at, one.label, one.override, one.lesson_ids) == (
        None,
        None,
        None,
        None,
        [],
    )


def test_an_edit_is_its_own_row():
    built = agent(SOAP, SOAP)
    send(built, "add 100 soap")
    edit(built, "add 100 soap please")
    assert len(listed(built)) == 2


# --- the log survives a restart ----------------------------------------------------------------------------


def test_archiving_never_overwrites_an_older_log(tmp_path):
    live, history, now = tmp_path / "live.db", tmp_path / "history", clock()
    names = []
    for content in ("first", "second", "third"):
        live.write_text(content)
        names.append(bot.archive(live, history, now))
    assert len({path.name for path in names}) == 3 and not live.exists()
    assert [path.read_text() for path in names] == ["first", "second", "third"]
    assert bot.archive(live, history, now) is None


def test_a_half_finished_write_travels_with_its_database(tmp_path):
    live = tmp_path / "live.db"
    live.write_text("db")
    (tmp_path / "live.db-journal").write_text("journal")
    kept = bot.archive(live, tmp_path / "history", clock())
    assert (kept.parent / (kept.name + "-journal")).read_text() == "journal"


def test_starting_the_bot_keeps_the_old_log(monkeypatch, tmp_path):
    live, history = tmp_path / "live.db", tmp_path / "history"
    old = db.connect(live)
    seed.build(old, today=seed.EVAL_TODAY)
    db.log_request(old, ts=clock().isoformat(), raw_text="yesterday", agent_version="v2")
    old.close()
    monkeypatch.setattr(bot, "LIVE_DB", live)
    monkeypatch.setattr(bot, "HISTORY", history)
    monkeypatch.setattr(bot, "load_dotenv", lambda *a, **k: None)  # keeps real keys out of the test run
    monkeypatch.setattr(logs, "configure", lambda path: None)
    monkeypatch.setattr(lessons, "STORE", tmp_path / "lessons.db")
    monkeypatch.setattr(bot.Application, "run_polling", lambda self, **settings: None)
    pretend = {"TELEGRAM_BOT_TOKEN": "123456:test", "OPS_CHAT_ID": str(OPS_CHAT), "AGENT_VERSION": "v2",
               "GROQ_API_KEY": "test", "LLM_MODEL": "test"}  # fmt: skip
    for name, value in pretend.items():
        monkeypatch.setenv(name, value)
    bot.main()
    [kept] = history.iterdir()
    assert db.run_of(db.connect(live))  # each run's log is marked, so a lesson can say which it came from
    assert db.connect(kept).execute("SELECT raw_text FROM requests").fetchone()[0] == "yesterday"
    assert db.connect(live).execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
