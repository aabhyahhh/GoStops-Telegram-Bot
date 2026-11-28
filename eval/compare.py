"""Two runs side by side: metric deltas, and which cases were fixed, regressed or still fail."""

import argparse
import json
import sys
from pathlib import Path


def load_run(directory):
    """(summary metrics, {case id: passed in every repeat}) of a run folder."""
    directory = Path(directory)
    meta = json.loads((directory / "meta.json").read_text())
    passed = {}
    for line in (directory / "results.jsonl").read_text().splitlines():
        row = json.loads(line)
        passed[row["id"]] = passed.get(row["id"], True) and row["result"]["passed"]
    return meta["summary"]["mean"], passed


def _delta(before, after):
    if isinstance(before, bool) or isinstance(after, bool) or before is None or after is None:
        return None
    return after - before


def compare(a, b) -> dict:
    (metrics_a, passed_a), (metrics_b, passed_b) = load_run(a), load_run(b)
    shared = sorted(set(passed_a) & set(passed_b))
    return {
        "metrics": {name: (value, metrics_b.get(name), _delta(value, metrics_b.get(name)))
                    for name, value in metrics_a.items()},
        "fixed": [c for c in shared if not passed_a[c] and passed_b[c]],
        "regressed": [c for c in shared if passed_a[c] and not passed_b[c]],
        "still_failing": [c for c in shared if not passed_a[c] and not passed_b[c]],
        "only_in_a": sorted(set(passed_a) - set(passed_b)),
        "only_in_b": sorted(set(passed_b) - set(passed_a)),
    }  # fmt: skip


def shown(value) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return f"{value:g}" if value == int(value) else f"{value:.3f}"


def main():
    parser = argparse.ArgumentParser(description="Compare two run folders.")
    parser.add_argument("a")
    parser.add_argument("b")
    args = parser.parse_args()
    for folder in (args.a, args.b):
        if not (Path(folder) / "meta.json").is_file():
            sys.exit(f"no run at {folder}")
    out = compare(args.a, args.b)
    print(f"{'metric':34s} {Path(args.a).name:>9s} {Path(args.b).name:>9s}    delta")
    for name, (before, after, delta) in out["metrics"].items():
        change = "" if not delta else ("+" if delta > 0 else "") + shown(delta)
        print(f"{name:34s} {shown(before):>9s} {shown(after):>9s} {change:>8s}")
    for title, key in [("fixed", "fixed"), ("regressed", "regressed"), ("still failing", "still_failing"),
                       ("only in A", "only_in_a"), ("only in B", "only_in_b")]:  # fmt: skip
        if out[key] or not key.startswith("only"):
            print(f"{title} ({len(out[key])}): {', '.join(out[key])}")


if __name__ == "__main__":
    main()
