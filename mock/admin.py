"""A stand-in for the central team's admin tool: it reverses a change without going through the agent.

python -m mock.admin reverse ACTION_ID [--db gostops-live.db]
"""

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from agent import db


class Refused(Exception):
    pass


def reverse(conn, action_id: int) -> str:
    """Take back a charge, or move a guest back. Says what was done."""
    row = conn.execute("SELECT * FROM actions WHERE id = ?", (action_id,)).fetchone()
    if row is None:
        raise Refused(f"there is no change number {action_id}")
    action = db.decode(row)
    if action["tool"] == "add_charge":
        charge = action["result"]["charge_id"]
        changed = conn.execute("UPDATE charges SET removed_at = ? WHERE id = ? AND removed_at IS NULL",
                               (datetime.now(UTC).isoformat(), charge)).rowcount  # fmt: skip
        if not changed:
            raise Refused(f"change {action_id} is already reversed")
        return f"Reversed: the Rs {action['result']['amount']} charge on {action['booking_id']} is removed."
    if action["tool"] == "move_bed":
        came_from, went_to = action["result"]["from_bed"], action["result"]["to_bed"]
        taken = conn.execute("SELECT 1 FROM booking_beds WHERE bed_id = ?", (came_from,)).fetchone()
        if taken:
            raise Refused(f"{came_from} is not free, or change {action_id} is already reversed")
        changed = conn.execute("UPDATE booking_beds SET bed_id = ? WHERE booking_id = ? AND bed_id = ?",
                               (came_from, action["booking_id"], went_to)).rowcount  # fmt: skip
        if not changed:
            raise Refused(f"{action['booking_id']} no longer holds {went_to}")
        return f"Reversed: {action['booking_id']} is back in {came_from}."
    raise Refused(f"a {action['tool']} cannot be reversed")


def main() -> None:
    parser = argparse.ArgumentParser(description="The mock admin tool.")
    parser.add_argument("what", choices=["reverse"])
    parser.add_argument("action_id", type=int)
    parser.add_argument("--db", type=Path, default=Path(__file__).resolve().parent.parent / "gostops-live.db")
    args = parser.parse_args()
    if not args.db.is_file():
        sys.exit(f"no database at {args.db}")
    try:
        print(reverse(db.connect(args.db), args.action_id))
    except Refused as why:
        sys.exit(str(why))


if __name__ == "__main__":
    main()
