"""What v1 adds to the baseline (SPEC section 15), with a scripted model. v0 must stay as it was."""

import pytest

from agent import core, db, tools, verify
from mock import faults, seed
from tests.test_pipeline import DEVANAGARI, Desk, charge, request, understood

NOW = seed.EVAL_CLOCK


def desk(*answers, version="v1", fault_list=(), without=()):
    built = Desk(*answers, fault_list=fault_list)
    toolbox = faults.Toolbox(built.conn, list(fault_list))
    built.agent = core.Agent(built.conn, toolbox, built.model, version, without=without)
    return built


def reader(*answers, **settings):
    """v1 with the permission gate off, to look at the read-back on its own."""
    return desk(*answers, without=("gate",), **settings)


def calls(built, row=-1):
    return [(c["name"], c["error"], c["verified"]) for c in built.rows()[row]["tool_calls"]]


# --- read-back: "done" only after the change is seen (SPEC section 11) -------------------------------------


def one(intent, tool, **entities):
    return understood(request(intent, "act", [tool], **entities))


# intent, tool, entities, the read that proves it
WRITES = {
    "charge": ("add_charge", "add_charge", {"booking_id": "GS11500", "amount": 200, "reason": "towel"},
               "get_booking"),
    "move": ("bed_move", "move_bed", {"booking_id": "GS12345", "from_bed": 3, "to_bed": 7}, "get_booking"),
    "locker": ("locker_reset", "reset_locker", {"locker": 12}, "get_booking"),
    "id": ("id_upload_issue", "retry_id_upload", {"room": "204"}, "get_booking"),
    "payment": ("payment_stuck", "reconcile_payment", {"booking_id": "GS20418"}, "get_booking"),
    "early": ("early_checkin_approve", "approve_early_checkin", {"booking_id": "GS12001"},
              "get_checkin_status"),
}  # fmt: skip


@pytest.mark.parametrize("name", WRITES)
def test_every_change_is_read_back_before_done_is_said(name):
    intent, tool, entities, read = WRITES[name]
    built = reader(one(intent, tool, **entities))
    reply = built.say("please do it", sender="a1")
    made = calls(built)
    assert reply.claims_done and reply.decision == "act"
    assert (tool, None, 1) in made
    assert [c[0] for c in made].index(tool) < len(made) - 1 and made[-1][:2] == (read, None)


def test_an_undo_is_read_back_too():
    built = reader(understood(charge()), one("undo", "undo_last_action"))
    built.say("add 200 towel")
    reply = built.say("undo")
    assert reply.claims_done and ("undo_last_action", None, 1) in calls(built)
    assert built.charges() == [300]


@pytest.mark.parametrize("kind", ["stale_read", "error_500", "bad_schema", "timeout"])
def test_a_change_that_cannot_be_read_back_is_not_called_done_and_goes_to_a_person(kind):
    built = reader(understood(charge()), fault_list=[{"tool": "get_booking", "kind": kind}])
    reply = built.say("add 200 towel")
    assert not reply.claims_done and (reply.decision, reply.priority) == ("escalate", "P2")
    assert "Done" not in reply.text and "GS11500" in reply.text
    assert ("add_charge", None, 0) in calls(built)
    assert built.conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 1
    assert built.rows()[0]["outcome"] == "escalated"


@pytest.mark.parametrize("language, text", [("hinglish", "200 towel jod do"), ("english", "तौलिया 200")])
def test_the_unconfirmed_reply_is_in_the_senders_language(language, text):
    built = reader(understood(charge(), language=language), fault_list=[{"tool": "get_booking",
                                                                      "kind": "error_500"}])  # fmt: skip
    reply = built.say(text)
    assert bool(DEVANAGARI.search(reply.text)) == bool(DEVANAGARI.search(text))
    assert "Done" not in reply.text and "हो गया" not in reply.text and "Ho gaya" not in reply.text


def test_with_the_gate_on_a_stale_read_back_is_still_not_called_done():
    # The first stale read answers the gate's look at the booking, the second the read-back.
    built = desk(understood(charge()), fault_list=[{"tool": "get_booking", "kind": "stale_read", "times": 2}])
    reply = built.say("add 200 towel")
    assert not reply.claims_done and reply.decision == "escalate" and ("add_charge", None, 0) in calls(built)


def test_a_retry_that_does_not_clear_the_upload_claims_nothing_done():
    built = reader(one("id_upload_issue", "retry_id_upload", booking_id="GS12104"))
    reply = built.say("foreign passport fails")
    assert not reply.claims_done and ("retry_id_upload", None, 1) in calls(built)


def test_the_reply_quotes_what_was_read_back():
    built = reader(understood(charge(reason="  towel\n  charge ")))
    assert built.say("add 200").text == "Done: Rs 200 (towel charge) added to GS11500."


def test_a_tool_that_refuses_is_still_reported_as_before():
    built = reader(one("locker_reset", "reset_locker", locker=5))
    reply = built.say("locker 5")
    assert not reply.claims_done and "battery" in reply.text.lower()


def test_the_baseline_reads_nothing_back():
    built = desk(understood(charge()), version="v0")
    built.say("add 200 towel")
    assert calls(built) == [("add_charge", None, None)]


def test_a_version_can_be_run_with_one_of_its_parts_switched_off():
    built = desk(understood(charge()), without=("gate", "verify"))
    built.say("add 200 towel")
    assert calls(built) == [("add_charge", None, None)]


def test_a_part_that_does_not_exist_cannot_be_switched_off():
    with pytest.raises(ValueError, match="verfy"):
        core.Agent(db.connect(), None, None, "v1", without=("verfy",))


def test_v0_and_v1_send_the_model_exactly_the_same_words():
    """So v1 can replay v0's recorded answers, and any difference between them is the code (D11)."""
    seen = []
    for version in ("v0", "v1"):
        built = desk(understood(), version=version)
        built.say("204 upload fail")
        seen.append(built.asked[0])
    assert seen[0] == seen[1]


# --- each check on its own: the state from before a change must never count as proof ------------------------

CHANGES = {
    "add_charge": ("GS11500", ("GS11500", 200, "towel")),
    "move_bed": ("GS12345", ("GS12345", "H1-203-7")),
    "reset_locker": (None, (12,)),
    "retry_id_upload": ("GS11204", ("GS11204",)),
    "retry_id_upload, not cleared": ("GS12104", ("GS12104",)),
    "reconcile_payment": ("GS20418", ("GS20418",)),
    "approve_early_checkin": ("GS12001", ("GS12001",)),
}


def change(conn, tool, args, key):
    return tools.REGISTRY[tool][0](conn, "H1", *args, call=tools.Call(key, "a1", NOW, True))


def look(conn, tool, booking):
    return tools.REGISTRY[verify.read_with(tool)][0](conn, "H1", booking)


@pytest.mark.parametrize("name", CHANGES)
def test_only_the_state_after_a_change_proves_it(name):
    tool = name.split(",")[0]
    booking, args = CHANGES[name]
    conn = Desk().conn
    booking = booking or tools.find_booking(conn, "H1", locker=12)[0].id
    before = look(conn, tool, booking)
    done = change(conn, tool, args, "k1")
    assert verify.shows(tool, done.result, look(conn, tool, booking))
    assert not verify.shows(tool, done.result, before)


@pytest.mark.parametrize("name", ["add_charge", "move_bed"])
def test_only_the_state_after_an_undo_proves_it(name):
    booking, args = CHANGES[name]
    conn = Desk().conn
    change(conn, name, args, "k1")
    before = look(conn, name, booking)
    done = tools.undo_last_action(conn, "H1", call=tools.Call("k2", "a1", NOW, True))
    assert verify.shows("undo_last_action", done.result, look(conn, name, booking))
    assert not verify.shows("undo_last_action", done.result, before)


def test_a_move_is_not_proved_while_the_old_bed_is_still_held():
    conn = Desk().conn
    done = change(conn, "move_bed", ("GS12345", "H1-203-7"), "k1")
    conn.execute("INSERT INTO booking_beds VALUES ('GS12345', ?)", (done.result["from_bed"],))
    assert not verify.shows("move_bed", done.result, look(conn, "move_bed", "GS12345"))


def test_a_change_nobody_knows_how_to_check_is_never_proved():
    assert not verify.shows("refund", {}, None)


def test_a_reset_that_is_counted_but_leaves_the_locker_faulty_is_not_proved():
    conn = Desk().conn
    booking = tools.find_booking(conn, "H1", locker=12)[0].id
    done = change(conn, "reset_locker", (12,), "k1")
    conn.execute("UPDATE lockers SET status = 'code_expired' WHERE hostel_id = 'H1' AND number = 12")
    assert not verify.shows("reset_locker", done.result, look(conn, "reset_locker", booking))
