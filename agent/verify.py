"""Read-back: whether a change can be seen in freshly read state (SPEC section 11).

"Done" is said only when it can. These are pure checks; the caller does the reading.
"""


def read_with(tool: str) -> str:
    """The read that can prove what `tool` changed."""
    return "get_checkin_status" if tool == "approve_early_checkin" else "get_booking"


def _beds(seen) -> set:
    return {bed.bed_id for bed in seen.beds}


def _moved(seen, gone: str, held: str) -> bool:
    return held in _beds(seen) and gone not in _beds(seen)


def touched(tool: str, seen) -> tuple:
    """The part of a read that `tool` changes. If it is the same as before, the change was not made."""
    if tool == "reset_locker":
        return tuple((k.number, k.status, k.resets) for k in seen.lockers)
    if tool == "retry_id_upload":
        return seen.id_status, seen.id_retries
    if tool == "reconcile_payment":
        return (seen.status,)
    if tool == "approve_early_checkin":
        return seen.early_checkin_approved, seen.early_checkin_date
    charges = tuple((c.id, c.amount, c.reason) for c in seen.charges)
    if tool == "add_charge":
        return charges
    beds = tuple(sorted(_beds(seen)))
    return beds if tool == "move_bed" else (charges, beds)  # an undo changes one or the other


def shows(tool: str, result: dict, seen) -> bool:
    """Whether `seen` (what `read_with(tool)` returned) holds what the write said it did."""
    if tool == "add_charge":
        wanted = (result["charge_id"], result["amount"], result["reason"])
        return any((c.id, c.amount, c.reason) == wanted for c in seen.charges)
    if tool == "move_bed":
        return _moved(seen, result["from_bed"], result["to_bed"])
    if tool == "reset_locker":  # a healthy locker's status does not change, so the count has to match
        wanted = (result["locker"], "ok", result["resets"])
        return any((k.number, k.status, k.resets) == wanted for k in seen.lockers)
    if tool == "retry_id_upload":
        return seen.id_status == "ready_for_upload" if result["cleared"] else seen.id_retries >= 1
    if tool == "reconcile_payment":
        return seen.status == "confirmed"
    if tool == "approve_early_checkin":
        return seen.early_checkin_approved and seen.early_checkin_date == result["date"]
    if tool == "undo_last_action":
        restored = result["restored"]
        if result["undone_tool"] == "add_charge":
            return all(c.id != restored["charge_id"] for c in seen.charges)
        return _moved(seen, restored["to_bed"], restored["from_bed"])
    return False  # a change nobody knows how to check is never called done
