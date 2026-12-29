"""Analyse a ``coverage_e1.py`` run against gate E1's pre-registered [90%, 98%] band.

Usage::

    $env:PYTHONPATH = "C:\\Users\\toshi\\python\\AutoCircuit\\src"
    python benchmarks/uncertainty/analyze_e1.py benchmarks/uncertainty/coverage_e1_full.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

_BENCH_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_BENCH_DIR))

from speedup.harness import wilson  # noqa: E402

LOW, HIGH = 0.90, 0.98


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()

    records = json.loads(args.path.read_text())
    errors = [r for r in records if "error" in r]
    ok_records = [r for r in records if "error" not in r]
    if errors:
        print(f"{len(errors)} draws errored:", flush=True)
        for e in errors[:10]:
            print(f"  {e['case']} draw {e['draw']}: {e['error']}")

    # per (case, param) coverage
    per_case_param: dict[tuple[str, str], list[bool]] = defaultdict(list)
    # per param name aggregated across cases that share it (e.g. "R1.R" in several truths)
    per_param: dict[str, list[bool]] = defaultdict(list)
    overall: list[bool] = []
    per_case: dict[str, list[bool]] = defaultdict(list)

    for r in ok_records:
        for name, covered in zip(r["param_names"], r["covered"], strict=True):
            per_case_param[(r["case"], name)].append(bool(covered))
            per_param[name].append(bool(covered))
            per_case[r["case"]].append(bool(covered))
            overall.append(bool(covered))

    print(f"\n{len(ok_records)} successful draws, {len(overall)} parameter checks total\n")

    print("=== per (case, parameter) ===")
    print(f"{'case':<35} {'param':<10} {'n':>4} {'coverage':>9} {'wilson 95%':>16}  flag")
    rows = sorted(per_case_param.items())
    flagged = []
    for (case, param), covs in rows:
        n = len(covs)
        hits = sum(covs)
        rate = hits / n
        lo, hi = wilson(hits, n)
        # Flag only if the Wilson interval fails to overlap the [LOW, HIGH] band at all --
        # matches this repo's own "not significant if intervals overlap" convention.
        outside = hi < LOW or lo > HIGH
        flag = "OUT" if outside else ("borderline" if not (LOW <= rate <= HIGH) else "")
        if outside:
            flagged.append((case, param, rate, lo, hi))
        print(f"{case:<35} {param:<10} {n:>4} {rate:>8.1%} [{lo:.1%}, {hi:.1%}]  {flag}")

    print("\n=== per case, all parameters pooled ===")
    for case, covs in sorted(per_case.items()):
        n = len(covs)
        hits = sum(covs)
        lo, hi = wilson(hits, n)
        print(f"{case:<35} n={n:>4} coverage={hits / n:.1%} wilson=[{lo:.1%}, {hi:.1%}]")

    print("\n=== overall ===")
    n = len(overall)
    hits = sum(overall)
    lo, hi = wilson(hits, n)
    print(f"n={n} coverage={hits / n:.1%} wilson=[{lo:.1%}, {hi:.1%}]")

    print("\n=== gate E1 verdict ===")
    if flagged:
        print(
            f"FAIL (by this script's Wilson-CI rule): {len(flagged)} (case, parameter) cells "
            f"have a 95% CI entirely outside [{LOW:.0%}, {HIGH:.0%}]:"
        )
        for case, param, rate, lo, hi in flagged:
            print(f"  {case} / {param}: {rate:.1%} [{lo:.1%}, {hi:.1%}]")
    else:
        print(
            f"PASS: every (case, parameter) cell's 95% CI overlaps [{LOW:.0%}, {HIGH:.0%}]. "
            "Per IMPACT_PLAN section 7's rule, this ships nothing but the measurement."
        )


if __name__ == "__main__":
    main()
