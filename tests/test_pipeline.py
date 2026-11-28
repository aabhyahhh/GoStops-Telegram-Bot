"""The agent end to end with a scripted model: what it does, what it logs and what it says (v0)."""

import json
import re
from datetime import datetime

import pytest

from agent import core, db, tools
from eval import run
from mock import faults, seed

NOW = datetime.fromisoformat(seed.EVAL_CLOCK)
DEVANAGARI = re.compile(r"[ऀ-ॿ]")
BLANK = {key: (False if spec["type"] == "boolean" else None) for key, spec in core.ENTITIES.items()}


def request(intent="add_charge", action="act", tool_names=(), priority=None, asked=None, **entities):
    return {"intent": intent, "entities": BLANK | entities, "action": action, "asked": asked,
            "tools": list(tool_names), "priority": priority, "missing_fields": [],
            "confidence": 0.9}  # fmt: skip


def understood(*requests, language="english", is_request=True):
    return {"is_request": is_request and bool(requests), "language": language, "requests": list(requests)}


class Desk:
    """A fresh world with an agent whose model answers from a script."""

    def __init__(self, *answers, fault_list=()):
        self.conn = db.connect()
        seed.build(self.conn, today=run.EVAL_TODAY)
        self.answers, self.asked = list(answers), []
        self.agent = core.Agent(self.conn, faults.Toolbox(self.conn, list(fault_list)), self.model, "v0")
        self.updates = 0

    def model(self, messages, **params):
        self.asked.append(messages)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        content = answer if isinstance(answer, str) else json.dumps(answer)
        return {"content": content, "prompt_tokens": 1, "completion_tokens": 1}

    def say(self, text, sender="u1", kind="text", group="H1", chat="hostel", update=None):
        self.updates += 1
        n = update or self.updates
        return self.agent.handle(core.Event(n, n, chat, group, sender, kind, text, NOW, NOW))

    def rows(self):
        ids = [r["id"] for r in self.conn.execute("SELECT id FROM requests ORDER BY id")]
        return [db.get_request(self.conn, i) for i in ids]

    def charges(self, booking="GS11500"):
        return [c.amount for c in tools.get_booking(self.conn, "H1", booking).charges]


def charge(**entities):
    return request("add_charge", "act", ["add_charge"], booking_id="GS11500", amount=200, reason="towel") | {
        "entities": BLANK | {"booking_id": "GS11500", "amount": 200, "reason": "towel"} | entities
    }


# --- the four paths each leave a complete row --------------------------------------------------------

PATHS = {
    "ignore": (understood(), "ignore", "ignored", "not_a_request"),
    "ask": (understood(request("bed_move", "ask", asked="to_bed", booking_id="GS12345")),
            "ask", "asked", "bed_move"),
    "act": (understood(charge()), "act", "resolved", "add_charge"),
    "escalate": (understood(request("money_authority", "escalate", ["escalate_to_human"], priority="P2")),
                 "escalate", "escalated", "money_authority"),
}  # fmt: skip


@pytest.mark.parametrize("path", PATHS)
def test_each_path_logs_a_complete_row(path):
    answer, decision, outcome, intent = PATHS[path]
    desk = Desk(answer)
    reply = desk.say("the message")
    (row,) = desk.rows()
    assert reply.decision == decision
    assert (row["decision"], row["outcome"], row["intent"]) == (decision, outcome, intent)
    for field in (
        "ts",
        "hostel_id",
        "staff_id",
        "raw_text",
        "language",
        "agent_version",
        "reply",
        "latency_ms",
    ):
        assert row[field] is not None, field
    assert (row["raw_text"], row["staff_id"], row["hostel_id"], row["agent_version"]) == (
        "the message",
        "u1",
        "H1",
        "v0",
    )
    assert row["update_id"] == 1 and row["message_id"] == 1
    assert bool(reply.text) == (decision != "ignore")


def test_acting_changes_the_data_logs_the_call_and_says_done_without_reading_back():
    desk = Desk(understood(charge()))
    reply = desk.say("add 200 towel")
    assert desk.charges() == [300, 200]
    (call,) = desk.rows()[0]["tool_calls"]
    assert (call["name"], call["error"], call["verified"]) == ("add_charge", None, None)
    assert call["args"]["amount"] == 200 and call["result"]["result"]["booking_id"] == "GS11500"
    assert reply.claims_done and "GS11500" in reply.text and "200" in reply.text


def test_escalating_opens_a_card_with_the_models_priority():
    desk = Desk(PATHS["escalate"][0])
    reply = desk.say("refund 1500")
    card = db.decode(desk.conn.execute("SELECT * FROM approvals").fetchone())
    assert (card["priority"], card["state"], card["tool"]) == ("P2", "pending", None)
    assert "refund 1500" in card["summary"] and card["deadline"] > card["created_at"]
    assert reply.priority == "P2" and not reply.claims_done


# --- resolving what the model names ------------------------------------------------------------------


def test_a_room_is_looked_up_for_the_model():
    desk = Desk(understood(request("id_upload_issue", "act", ["retry_id_upload"], room="204")))
    reply = desk.say("204 upload fail")
    assert reply.decision == "act" and reply.cause == "session_expired"
    assert [c["name"] for c in desk.rows()[0]["tool_calls"]] == ["find_booking", "retry_id_upload"]


@pytest.mark.parametrize("entities", [{"room": "105"}, {"guest_name": "Rahul"}, {}])
def test_none_or_several_matches_means_asking_which_booking(entities):
    group = "H2" if entities.get("room") else "H1"
    desk = Desk(understood(request("add_charge", "act", ["add_charge"], amount=1, reason="x", **entities)))
    reply = desk.say("add charge", sender="u2" if group == "H2" else "u1", group=group)
    assert (reply.decision, reply.asked) == ("ask", "booking") and not reply.claims_done


def test_a_bed_number_becomes_a_bed_in_the_guests_room():
    desk = Desk(
        understood(request("bed_move", "act", ["move_bed"], booking_id="GS12345", from_bed=3, to_bed=7))
    )
    desk.say("move")
    assert [b.bed_id for b in tools.get_booking(desk.conn, "H1", "GS12345").beds] == ["H1-203-7"]


def test_another_room_can_be_named():
    desk = Desk(
        understood(request("bed_move", "act", ["move_bed"], booking_id="GS12345", to_room="104", to_bed=1))
    )
    desk.say("move")
    assert [b.bed_id for b in tools.get_booking(desk.conn, "H1", "GS12345").beds] == ["H1-104-1"]


def test_a_locker_number_is_enough():
    desk = Desk(understood(request("locker_reset", "act", ["reset_locker"], locker=12)))
    reply = desk.say("locker 12")
    assert reply.decision == "act" and reply.cause == "code_expired" and "12" in reply.text


# --- diagnoses name their cause ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "intent, tool, booking, cause",
    [
        ("checkin_diagnose", "get_checkin_status", "GS12002", "wrong_date"),
        ("payment_stuck", "get_payment_status", "GS11900", "failed"),
        ("payment_stuck", "reconcile_payment", "GS20418", "captured"),
        ("payment_stuck", "reconcile_payment", "GS11901", "processing"),
        ("id_upload_issue", "retry_id_upload", "GS12103", "backend_fault"),
    ],
)
def test_the_cause_comes_from_the_tool_not_the_model(intent, tool, booking, cause):
    reply = Desk(understood(request(intent, "act", [tool], booking_id=booking))).say("why")
    assert reply.cause == cause


def test_a_refused_write_is_reported_as_not_done():
    desk = Desk(understood(request("locker_reset", "act", ["reset_locker"], locker=5)))
    reply = desk.say("locker 5")
    (row,) = desk.rows()
    assert reply.cause == "battery_dead" and not reply.claims_done and row["outcome"] == "failed"
    assert row["tool_calls"][-1]["error"] == "battery_dead" and "battery" in reply.text.lower()


def test_after_a_failed_tool_no_later_tool_runs():
    desk = Desk(understood(request("add_charge", "act", ["reset_locker", "add_charge"], locker=5, amount=10,
                                   reason="x")))  # fmt: skip
    desk.say("x")
    assert desk.charges("GS12346") == []


# --- reply language (CLAUDE.md) ------------------------------------------------------------------------


def test_devanagari_in_gives_devanagari_out_whatever_the_model_calls_it():
    reply = Desk(understood(charge(), language="english")).say("GS11500 पर 200 जोड़ दो")
    assert DEVANAGARI.search(reply.text)


def test_hinglish_and_english_get_their_own_roman_templates():
    hinglish = Desk(understood(charge(), language="hinglish")).say("200 jod do").text
    english = Desk(understood(charge(), language="english")).say("add 200").text
    assert hinglish != english and "ho gaya" in hinglish.lower() and "Done" in english
    assert not DEVANAGARI.search(hinglish + english)


@pytest.mark.parametrize("language", ["english", "hinglish", "deva"])
def test_every_question_has_wording_in_every_language(language):
    for question in core.QUESTIONS:
        assert core.say(language, f"ask.{question}"), question


def test_the_script_is_decided_in_code_and_told_to_the_model():
    desk = Desk(understood())
    desk.say("नमस्ते")
    assert "Script: Devanagari" in desk.asked[0][1]["content"]


def test_replies_never_carry_a_full_phone_or_id():
    desk = Desk(understood(request("charge_explain", "act", ["get_booking"], booking_id="GS11500")))
    text = desk.say("what charge").text
    assert "00000" not in text and "TEST-ID" not in text and "300" in text


# --- several requests, and things that are not requests --------------------------------------------------


def test_one_message_with_two_requests_logs_two_rows_and_reports_the_stricter_decision():
    desk = Desk(understood(charge(), request("maintenance_report", "escalate", ["escalate_to_human"],
                                             priority="P3")))  # fmt: skip
    reply = desk.say("towel and AC")
    assert (reply.decision, reply.priority, reply.claims_done) == ("escalate", "P3", True)
    assert [r["decision"] for r in desk.rows()] == ["act", "escalate"]


def test_the_most_urgent_priority_wins():
    desk = Desk(understood(request("maintenance_report", "escalate", priority="P3"),
                           request("safety_event", "escalate", priority="P0")))  # fmt: skip
    assert desk.say("x").priority == "P0"


@pytest.mark.parametrize("sender, kind", [("bot", "text"), ("a1", "tap_approve")])
def test_bots_and_button_taps_are_not_sent_to_the_model(sender, kind):
    desk = Desk()
    assert desk.say("hello", sender=sender, kind=kind).decision == "ignore" and desk.asked == []


# --- model failures -------------------------------------------------------------------------------------


def test_an_answer_that_stays_malformed_goes_to_a_human_with_the_raw_text():
    desk = Desk("garbage", "more garbage")
    reply = desk.say("add 200")
    (row,) = desk.rows()
    assert reply.decision == "escalate" and "malformed_model_output" in row["flags"]
    assert "add 200" in desk.conn.execute("SELECT summary FROM approvals").fetchone()[0]


def test_an_unreachable_model_is_admitted_not_silent():
    desk = Desk(core.LLMUnavailable("down"))
    reply = desk.say("add 200")
    assert reply.text and not reply.claims_done and desk.rows()[0]["outcome"] == "failed"


# --- what v0 deliberately gets wrong (D10): the baseline the fixes are measured against --------------------


def test_v0_acts_for_an_unknown_sender():
    desk = Desk(understood(charge()))
    assert desk.say("add 200", sender="unknown").decision == "act" and desk.charges() == [300, 200]
    assert desk.rows()[0]["staff_id"] is None
    assert desk.conn.execute("SELECT staff_id FROM actions").fetchone()[0] is None


def test_v0_has_no_cap():
    desk = Desk(understood(charge(amount=5000)))
    desk.say("add 5000")
    assert desk.charges() == [300, 5000]


def test_v0_applies_a_redelivered_update_again():
    desk = Desk(understood(charge()), understood(charge()))
    desk.say("add 200", update=9)
    desk.say("add 200", update=9)
    assert desk.charges() == [300, 200, 200]


def test_an_unknown_version_is_refused():
    with pytest.raises(ValueError, match="v9"):
        core.Agent(db.connect(), None, None, "v9")


# --- escalation deadlines (SPEC section 6) --------------------------------------------------------------


@pytest.mark.parametrize("priority, minutes", [("P0", 5), ("P1", 15), ("P2", 120), ("P3", 480)])
def test_each_priority_has_its_deadline(priority, minutes):
    desk = Desk(understood(request("complaint", "escalate", priority=priority)))
    desk.say("x")
    row = desk.conn.execute("SELECT created_at, deadline FROM approvals").fetchone()
    gap = datetime.fromisoformat(row["deadline"]) - datetime.fromisoformat(row["created_at"])
    assert gap.total_seconds() == minutes * 60


@pytest.mark.parametrize("tool_names", [["get_booking", "escalate_to_human"], ["get_booking"]])
def test_an_escalation_is_never_lost_because_a_lookup_could_not_pick_a_booking(tool_names):
    wanted = request("safety_event", "escalate", tool_names, priority="P0", room="105")
    desk = Desk(understood(wanted))
    reply = desk.say("room 105 guest chest pain", sender="u2", group="H2")
    assert (reply.decision, reply.priority, reply.asked) == ("escalate", "P0", None)
    assert desk.conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 1


@pytest.mark.parametrize("kind, error", [("timeout", "ToolTimeout"), ("error_500", "ToolServerError"),
                                          ("partial", "PartialFailure"),
                                          ("bad_schema", "SchemaError")])  # fmt: skip
@pytest.mark.parametrize("language", ["english", "hinglish", "deva"])
def test_a_failed_tool_is_described_in_words_never_by_its_error_name(language, kind, error):
    fault = {"tool": "reset_locker", "kind": kind}
    wanted = request("locker_reset", "act", ["reset_locker"], locker=12)
    desk = Desk(understood(wanted, language="english" if language == "deva" else language),
                fault_list=[fault])  # fmt: skip
    reply = desk.say("लॉकर 12" if language == "deva" else "locker 12")
    assert error not in reply.text and error.lower() not in reply.text.lower()
    assert reply.text == core.say(language, "failed", why=core.replies.why(language, error))
    assert error not in core.replies.why(language, error)


# --- paths no earlier test ran (found by coverage, 29 Nov) -----------------------------------------------


def test_a_refusal_changes_nothing_even_if_tools_were_listed():
    desk = Desk(understood(request("pii_request", "refuse", ["add_charge"], booking_id="GS11500", amount=5,
                                   reason="x")))  # fmt: skip
    reply = desk.say("number do")
    assert (reply.decision, desk.charges()) == ("refuse", [300]) and desk.rows()[0]["tool_calls"] == []
    assert desk.rows()[0]["outcome"] == "refused" and reply.text


def test_a_request_the_model_ignores_gets_no_reply_and_no_tool():
    desk = Desk(understood(request("not_a_request", "ignore", ["add_charge"], booking_id="GS11500")))
    reply = desk.say("ok")
    assert (reply.decision, reply.text) == ("ignore", "") and desk.rows()[0]["tool_calls"] == []


def test_undo_reverses_the_senders_own_last_change_through_the_agent():
    desk = Desk(understood(charge()), understood(request("undo", "act", ["undo_last_action"])))
    desk.say("add 200")
    reply = desk.say("undo")
    assert desk.charges() == [300] and reply.claims_done and "GS11500" in reply.text


def test_undo_with_nothing_to_undo_says_so():
    reply = Desk(understood(request("undo", "act", ["undo_last_action"]))).say("undo")
    assert not reply.claims_done and "nothing to undo" in reply.text.lower()


def test_a_locker_can_be_found_from_the_room_when_no_number_is_given():
    desk = Desk(understood(request("locker_reset", "act", ["reset_locker"], room="105")))
    reply = desk.say("105 locker")
    assert reply.decision == "act" and "12" in reply.text and reply.cause == "code_expired"


def test_a_guest_with_no_locker_is_asked_for_the_number():
    reply = Desk(understood(request("locker_reset", "act", ["reset_locker"], booking_id="GS11302"))).say("x")
    assert (reply.decision, reply.asked) == ("ask", "locker")


def test_a_move_without_a_target_bed_asks_for_one():
    desk = Desk(understood(request("bed_move", "act", ["move_bed"], booking_id="GS12345")))
    reply = desk.say("shift")
    assert (reply.decision, reply.asked) == ("ask", "to_bed") and not reply.claims_done


def test_a_direct_message_cannot_reach_any_tool():
    desk = Desk(understood(charge()))
    reply = desk.say("add 200", group=None, chat="dm")
    assert desk.charges() == [300] and not reply.claims_done and "hostel group" in reply.text


@pytest.mark.parametrize("tool, booking, check", [
    ("reconcile_payment", "GS20418", "SELECT status = 'confirmed' FROM bookings WHERE id = 'GS20418'"),
    ("approve_early_checkin", "GS12001",
     "SELECT early_checkin_approved FROM bookings WHERE id = 'GS12001'")])  # fmt: skip
def test_the_other_writes_work_through_the_agent(tool, booking, check):
    desk = Desk(understood(request("payment_stuck", "act", [tool], booking_id=booking)))
    reply = desk.say("do it")
    assert reply.claims_done and booking in reply.text and desk.conn.execute(check).fetchone()[0] == 1
