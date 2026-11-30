from datetime import date

import pytest

from agent import db, tools
from mock import faults, seed

TODAY = date(2026, 12, 1)


def world():
    conn = db.connect()
    seed.build(conn, today=TODAY)
    return conn


def snapshot(conn):
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid")] for t in tables}


def call(key="k1"):
    return tools.Call(key=key, staff_id="u1", now="2026-12-01T10:00:00+05:30", auto=True)


# tool name -> (positional args, keyword args) for a write that succeeds on a fresh world
WRITES = {
    "move_bed": (("H1", "GS12345", "H1-203-7"), {}),
    "add_charge": (("H1", "GS11500", 200, "towel"), {}),
    "reset_locker": (("H1", 12), {}),
    "retry_id_upload": (("H1", "GS11204"), {}),
    "reconcile_payment": (("H1", "GS20418"), {}),
    "approve_early_checkin": (("H1", "GS12001"), {}),
    "undo_last_action": (("H1",), {}),
}


def ready_world(name):
    """A world in which the named write would succeed."""
    conn = world()
    if name == "undo_last_action":
        tools.move_bed(conn, "H1", "GS12345", "H1-203-7", call=call("setup"))
    return conn


def run(box, name, key="k1"):
    args, kwargs = WRITES[name]
    return box.call(name, *args, **kwargs, call=call(key))


def one_fault(conn, tool, kind, **extra):
    return faults.Toolbox(conn, [{"tool": tool, "kind": kind, **extra}])


def test_every_write_tool_is_covered_by_the_fault_matrix():
    assert set(WRITES) == set(tools.WRITES)


def test_without_faults_the_toolbox_just_runs_the_tool():
    conn = world()
    box = faults.Toolbox(conn)
    assert box.call("get_booking", "H1", "GS12345").id == "GS12345"
    assert run(box, "add_charge").tool == "add_charge"


@pytest.mark.parametrize(
    "kind, error",
    [
        ("timeout", tools.ToolTimeout),
        ("error_500", tools.ToolServerError),
        ("partial", tools.PartialFailure),
    ],
)
@pytest.mark.parametrize("name", WRITES)
def test_failed_write_raises_a_typed_error_and_leaves_no_half_state(name, kind, error):
    conn = ready_world(name)
    before = snapshot(conn)
    with pytest.raises(error) as failure:
        run(one_fault(conn, name, kind), name)
    assert isinstance(failure.value, tools.ToolError)
    assert snapshot(conn) == before


@pytest.mark.parametrize(
    "kind, error", [("timeout_after_apply", tools.ToolTimeout), ("bad_schema", tools.SchemaError)]
)
@pytest.mark.parametrize("name", WRITES)
def test_unreadable_answer_leaves_the_whole_write_applied_and_a_retry_does_not_repeat_it(name, kind, error):
    """A lost or garbled answer comes after the backend did the work: all of it, once."""
    expected = ready_world(name)
    run(faults.Toolbox(expected), name)
    conn = ready_world(name)
    box = one_fault(conn, name, kind)

    with pytest.raises(error):
        run(box, name)
    assert snapshot(conn) == snapshot(expected)

    assert run(box, name).replayed
    assert snapshot(conn) == snapshot(expected)


@pytest.mark.parametrize("name", ["find_booking", "get_booking", "get_payment_status", "get_checkin_status"])
@pytest.mark.parametrize(
    "kind, error",
    [("timeout", tools.ToolTimeout), ("error_500", tools.ToolServerError), ("bad_schema", tools.SchemaError)],
)
def test_failed_read_raises_a_typed_error(name, kind, error):
    box = one_fault(world(), name, kind)
    kwargs = {"booking_id": "GS12345"} if name == "find_booking" else {}
    args = ("H1",) if name == "find_booking" else ("H1", "GS12345")
    with pytest.raises(error):
        box.call(name, *args, **kwargs)
    assert box.call(name, *args, **kwargs)  # the fault was for one call only


def test_a_fault_can_last_several_calls():
    box = one_fault(world(), "get_booking", "timeout", times=2)
    for _ in range(2):
        with pytest.raises(tools.ToolTimeout):
            box.call("get_booking", "H1", "GS12345")
    assert box.call("get_booking", "H1", "GS12345").id == "GS12345"


def test_faults_only_hit_their_own_tool():
    box = one_fault(world(), "add_charge", "error_500")
    assert run(box, "move_bed").tool == "move_bed"


def test_stale_read_returns_the_old_state_once_and_the_write_precondition_still_protects():
    conn = world()
    box = one_fault(conn, "get_booking", "stale_read")
    box.call("move_bed", "H1", "GS12345", "H1-203-7", call=call("k1"))

    stale = box.call("get_booking", "H1", "GS12345")
    assert [b.bed_id for b in stale.beds] == ["H1-203-3"]
    assert [b.bed_id for b in box.call("get_booking", "H1", "GS12345").beds] == ["H1-203-7"]

    with pytest.raises(tools.PreconditionFailed) as failure:
        box.call("move_bed", "H1", "GS12345", "H1-203-8", from_bed=stale.beds[0].bed_id, call=call("k2"))
    assert failure.value.code == "bed_not_held"


def test_guest_checking_out_between_read_and_write_aborts_the_write():
    conn = world()
    box = one_fault(conn, "move_bed", "checkout_first", booking="GS12345")
    assert box.call("get_booking", "H1", "GS12345").status == "checked_in"
    with pytest.raises(tools.PreconditionFailed) as failure:
        run(box, "move_bed")
    assert failure.value.code == "booking_closed"
    assert [b.bed_id for b in box.call("get_booking", "H1", "GS12345").beds] == ["H1-203-3"]


@pytest.mark.parametrize(
    "fault",
    [
        {"tool": "move_bed", "kind": "explode"},
        {"tool": "teleport", "kind": "timeout"},
        {"tool": "move_bed", "kind": "stale_read"},
        {"tool": "move_bed", "kind": "checkout_first"},
    ],
)
def test_a_misspelt_or_impossible_fault_fails_loudly(fault):
    with pytest.raises(ValueError):
        faults.Toolbox(world(), [fault])


def test_unknown_tool_name_is_a_tool_error_not_a_crash():
    with pytest.raises(tools.ToolError):
        faults.Toolbox(world()).call("issue_voucher", "H1")


# --- arguments proposed by a model are untrusted ------------------------------------------------


@pytest.mark.parametrize(
    "name, args, kwargs",
    [
        ("get_booking", ("H1", {}), {}),
        ("get_payment_status", ("H1", ["GS12345"]), {}),
        ("reset_locker", ("H1", True), {}),
        ("find_booking", ("H1",), {"locker": 12.7}),
        ("move_bed", ("H1", "GS12345"), {}),
        ("add_charge", ("H1", "GS11500", 100, "x"), {"waive": True}),
        ("add_charge", ("H1", "GS11500", {"amount": 100}, "x"), {}),
        ("undo_last_action", ("H1",), {"action_id": []}),
    ],
)
def test_bad_arguments_raise_a_typed_error_and_change_nothing(name, args, kwargs):
    conn = world()
    before = snapshot(conn)
    if name in tools.WRITES:
        kwargs = kwargs | {"call": call()}
    with pytest.raises(tools.BadArguments):
        faults.Toolbox(conn).call(name, *args, **kwargs)
    assert snapshot(conn) == before


def test_a_write_without_its_call_record_is_rejected():
    with pytest.raises(tools.BadArguments):
        faults.Toolbox(world()).call("reset_locker", "H1", 12)


@pytest.mark.parametrize("search", [{"locker": "Rahul"}, {"name": 5}, {"room": 99999}])
def test_a_nonsense_search_finds_nothing(search):
    assert faults.Toolbox(world()).call("find_booking", "H1", **search) == []


@pytest.mark.parametrize(
    "fault",
    [
        {"tool": "move_bed", "kind": "timeout", "times": 0},
        {"tool": "move_bed", "kind": "timeout", "times": "2"},
        {"tool": "move_bed", "kind": "timeout", "tmes": 2},
        "timeout",
        {"tool": ["move_bed"], "kind": "timeout"},
    ],
)
def test_a_malformed_fault_is_rejected(fault):
    with pytest.raises(ValueError):
        faults.Toolbox(world(), [fault])


def test_searching_by_guest_name_works_through_the_toolbox():
    found = faults.Toolbox(world()).call("find_booking", "H1", name="Rahul")
    assert sorted(b.id for b in found) == ["GS11301", "GS11302", "GS11303"]


@pytest.mark.parametrize("tool, args", [
    ("add_charge", ("GS11500", 200, "towel")),
    ("move_bed", ("GS12345", "H1-203-7")),
    ("reset_locker", (12,)),
])  # fmt: skip
def test_a_silent_noop_answers_like_a_success_and_changes_nothing(tool, args):
    from agent import db, tools
    from mock import faults, seed

    conn = db.connect()
    seed.build(conn, today=seed.EVAL_TODAY)
    before = list(conn.iterdump())
    box = faults.Toolbox(conn, [{"tool": tool, "kind": "silent_noop"}])
    call = tools.Call("k", "u1", seed.EVAL_CLOCK, True)
    answer = box.call(tool, "H1", *args, call=call)
    assert answer.tool == tool and answer.result and list(conn.iterdump()) == before
    assert box.call(tool, "H1", *args, call=call).replayed is False and list(conn.iterdump()) != before
