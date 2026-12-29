"""Experiment E2 (V4) of ``docs/VARPRO_PLAN.md``: tier-2 refits.

Topologies: from the V2 landscape file, the union over both arms of each arm's top 15 (by its
seed-0 screen cost) per spectrum, plus the 19 truths. Every arm ends in a ``PUBLISH_LOCAL``
full-space polish.

* ``A``  -- ``fit(restarts=5)`` as shipped, seed 0 (run as its restart loop, seeds 0..4).
* ``A'`` -- the same at seed 1000.
* ``S``  -- 5 plain-DE restarts at the screening budget; escalates to ``A`` when fewer than two
  restarts are within 1% of the best (cost = best of both stages, time = S + A).
* ``C``  -- 5 eliminated restarts at the screening budget (seeds 0..4).
* ``D``  -- ``C``; on the same condition 5 more eliminated restarts at the publication budget
  (seeds 5..9), keeping the best of both stages.

Run from the repository root::

    python benchmarks/speedup/varpro_e2.py run --landscape v2.jsonl --out v4.jsonl
    python benchmarks/speedup/varpro_e2.py analyze --out v4.jsonl
"""

from __future__ import annotations

import os

# Set before numpy is imported, here and in every spawned worker.
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"

import argparse
import math
import sys
import time
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import varpro  # noqa: E402
import varpro_e1 as e1  # noqa: E402

from autocircuit.core.circuit import Circuit  # noqa: E402
from autocircuit.core.spectrum import Spectrum  # noqa: E402

RESTARTS = 5
PRIME_SEED = 1000
ESCALATION_SEED = 5
TOP_PER_ARM = 15
SCREEN_STAGE = {"popsize": 8, "maxiter": 40, "tol": 1e-4}
PUBLISH_STAGE = {"popsize": 20, "maxiter": 400, "tol": 1e-8}
ARM_NAMES = ("A", "A'", "S", "C", "D")
CANDIDATE_ARMS = ("S", "C", "D")


def run_stage(
    circuit: str, data: Spectrum, stage: str, seed: int, budget: dict[str, Any]
) -> dict[str, Any]:
    """Five restarts, each timed on its own; a restart that raises scores infinity."""
    costs: list[float] = []
    times: list[float] = []
    exceptions: list[str] = []
    for offset in range(RESTARTS):
        started = time.perf_counter()
        try:
            cost = varpro.refit(
                circuit, data, stage=stage, restarts=1, seed=seed + offset, **budget
            )[0]
        except Exception as error:
            cost = math.inf
            exceptions.append(repr(error))
        times.append(time.perf_counter() - started)
        costs.append(cost)
    out: dict[str, Any] = {"costs": costs, "times": times, "s": sum(times)}
    if exceptions:
        out["exceptions"] = exceptions
    return out


def needs_escalation(costs: list[float]) -> bool:
    """True unless at least two restarts land within 1% of the best."""
    best = min(costs)
    return sum(c <= e1.HIT_FACTOR * best for c in costs) < 2 or not math.isfinite(best)


def cell(spectrum_id: str, circuit: str, index: int, origin: str) -> dict[str, Any]:
    data = e1.spectrum_of(spectrum_id)
    if not getattr(cell, "warmed", False):  # one warm-up call per worker process
        for stage in ("plain", "eliminated"):
            varpro.refit("R1-p(R2,C1)", data, stage=stage, restarts=1, **SCREEN_STAGE)
        cell.warmed = True  # type: ignore[attr-defined]

    plans = {
        "A": ("plain", 0, PUBLISH_STAGE),
        "A'": ("plain", PRIME_SEED, PUBLISH_STAGE),
        "S": ("plain", 0, SCREEN_STAGE),
        "C": ("eliminated", 0, SCREEN_STAGE),
    }
    order = list(plans)
    shift = index % len(order)  # rotate so no arm always runs first
    raw = {name: run_stage(circuit, data, *plans[name]) for name in order[shift:] + order[:shift]}

    s_escalates = needs_escalation(raw["S"]["costs"])
    d_escalates = needs_escalation(raw["C"]["costs"])
    d_extra = (
        run_stage(circuit, data, "eliminated", ESCALATION_SEED, PUBLISH_STAGE)
        if d_escalates
        else None
    )
    arms = {
        "A": {"cost": min(raw["A"]["costs"]), "s": raw["A"]["s"], "escalated": False},
        "A'": {"cost": min(raw["A'"]["costs"]), "s": raw["A'"]["s"], "escalated": False},
        "S": {
            "cost": min(raw["S"]["costs"] + (raw["A"]["costs"] if s_escalates else [])),
            "s": raw["S"]["s"] + (raw["A"]["s"] if s_escalates else 0.0),
            "escalated": s_escalates,
        },
        "C": {"cost": min(raw["C"]["costs"]), "s": raw["C"]["s"], "escalated": False},
        "D": {
            "cost": min(raw["C"]["costs"] + (d_extra["costs"] if d_extra else [])),
            "s": raw["C"]["s"] + (d_extra["s"] if d_extra else 0.0),
            "escalated": d_escalates,
        },
    }
    return {
        "kind": "tier2",
        "spectrum": spectrum_id,
        "circuit": circuit,
        "origin": origin,
        "arms": arms,
        "stages": {**raw, **({"D_extra": d_extra} if d_extra else {})},
    }


def select_topologies(landscape: Path, top: int) -> list[tuple[str, str, str]]:
    """``(spectrum id, circuit, origin)``, deduplicated by (spectrum, canonical form)."""
    records = e1.read_records(landscape)
    missing = e1.missing_keys(records, "landscape")
    if missing:
        print(f"WARNING: landscape file is incomplete ({len(missing)} cells missing)")
    chosen: dict[tuple[str, str], tuple[str, str, str]] = {}

    def add(spectrum_id: str, circuit: str, origin: str) -> None:
        key = (spectrum_id, Circuit.parse(circuit).canonical_form())
        chosen.setdefault(key, (spectrum_id, circuit, origin))

    for truth_id, circuit in e1.truth_cases().items():
        add(truth_id, circuit, "truth")
    cells = [r for r in records.values() if r.get("kind") == "landscape"]
    for spectrum_id in e1.LANDSCAPE_POOLS:
        mine = [r for r in cells if r["spectrum"] == spectrum_id]
        for arm in ("A", "B"):
            ranked = sorted(mine, key=lambda r: (r[arm][0]["cost"], r["circuit"]))
            for record in ranked[:top]:
                add(spectrum_id, record["circuit"], "landscape")
    return list(chosen.values())


def analyze(records: dict[str, dict[str, Any]]) -> None:
    cells = [r for r in records.values() if r.get("kind") == "tier2"]
    errors = [k for k, r in records.items() if "error" in r]
    missing = e1.missing_keys(records, "tier2")
    raised = sum(len(s.get("exceptions", [])) for r in cells for s in r["stages"].values())
    infinite = sum(not r["arms"][a]["cost"] < varpro.PENALTY for r in cells for a in ARM_NAMES)
    print("== V4 (tier 2) ==")
    print(
        f"  {len(cells)} topologies; flags: {len(errors)} crashed cells, {raised} restarts raised,"
        f" {infinite} non-finite/penalty arm costs, {len(missing)} expected cells missing"
    )
    if missing:
        print("  *** INCOMPLETE: verdicts below are not the pre-registered ones ***")
    if not cells:
        return

    def cost(r: dict[str, Any], arm: str) -> float:
        return r["arms"][arm]["cost"]

    time_of = {a: sum(r["arms"][a]["s"] for r in cells) for a in ARM_NAMES}
    worse = {a: sum(cost(r, a) > 1.01 * cost(r, "A") for r in cells) for a in ARM_NAMES}
    worse2 = {a: sum(cost(r, a) > 2.0 * cost(r, "A") for r in cells) for a in ARM_NAMES}
    best = [min(cost(r, a) for a in ARM_NAMES) for r in cells]
    off_best = {
        a: [cost(r, a) > 1.01 * b for r, b in zip(cells, best, strict=True)] for a in ARM_NAMES
    }
    print(
        f"  {'arm':4s} {'>1% vs A':>9s} {'>2x vs A':>9s} {'>1% vs best':>11s} "
        f"{'time s':>9s} {'time/A':>7s} {'escalated':>9s}"
    )
    for a in ARM_NAMES:
        print(
            f"  {a:4s} {worse[a]:9d} {worse2[a]:9d} {sum(off_best[a]):11d} {time_of[a]:9.1f} "
            f"{time_of[a] / time_of['A']:7.2f} {sum(r['arms'][a]['escalated'] for r in cells):9d}"
        )

    passed: dict[str, bool] = {}
    for a in CANDIDATE_ARMS:
        clauses = (
            worse[a] <= worse["A'"],
            worse2[a] <= worse2["A'"],
            time_of[a] <= 0.5 * time_of["A"],
        )
        passed[a] = all(clauses)
        a_only = sum(
            cost(r, a) > 1.01 * cost(r, "A") and not cost(r, "A'") > 1.01 * cost(r, "A")
            for r in cells
        )
        prime_only = sum(
            cost(r, "A'") > 1.01 * cost(r, "A") and not cost(r, a) > 1.01 * cost(r, "A")
            for r in cells
        )
        print(
            f"  {a}: (a) {worse[a]} <= A' {worse['A' + chr(39)]}: {e1.verdict(clauses[0])}  "
            f"(b) {worse2[a]} <= A' {worse2['A' + chr(39)]}: {e1.verdict(clauses[1])}  "
            f"(c) time {time_of[a] / time_of['A']:.2f} <= 0.50: {e1.verdict(clauses[2])}  "
            f"-> {e1.verdict(passed[a])}"
        )
        print(
            f"      discordant with A' on '>1% worse than A': {a} only {a_only}, "
            f"A' only {prime_only}, McNemar p={e1.mcnemar_exact(a_only, prime_only):.3g} "
            "(information only)"
        )
        print(f"      zero-bar reading (no refit >1% worse than A): {e1.verdict(worse[a] == 0)}")

    s_only = sum(s and not d for s, d in zip(off_best["S"], off_best["D"], strict=True))
    d_only = sum(d and not s for s, d in zip(off_best["S"], off_best["D"], strict=True))
    p = e1.mcnemar_exact(s_only, d_only)
    faster = time_of["D"] <= 0.8 * time_of["S"]
    better = s_only > d_only and p < 0.05
    print(
        f"  S vs D on '>1% worse than the best of all arms': S only {s_only}, D only {d_only}, "
        f"p={p:.3g}; D/S time {time_of['D'] / time_of['S']:.2f}"
    )
    if passed["S"] and passed["D"]:
        winner = "D" if better or faster else "S"
        print(
            f"  both S and D pass -> prefer {winner} "
            f"(D better on cost: {better}; D at least 20% faster: {faster})"
        )
    print("  arms passing V4: " + (", ".join(a for a in CANDIDATE_ARMS if passed[a]) or "none"))


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--landscape", type=Path, required=True, help="V2 JSON-lines file")
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--jobs", type=int, default=6)
    run.add_argument("--top", type=int, default=TOP_PER_ARM, help="per arm and spectrum")
    run.add_argument("--limit", type=int, default=None, help="smoke test: first N topologies")
    sub.add_parser("analyze").add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    if args.command == "analyze":
        analyze(e1.read_records(args.out))
        return
    chosen = select_topologies(args.landscape, args.top)
    chosen.sort(key=lambda c: -Circuit.parse(c[1]).n_params)
    if args.limit is not None:
        chosen = chosen[: args.limit]
    cells = [
        (f"tier2:{sid}:{circuit}", cell, (sid, circuit, i, origin))
        for i, (sid, circuit, origin) in enumerate(chosen)
    ]
    e1.write_meta(args.out, "tier2", [c[0] for c in cells])
    e1.run_cells(args.out, cells, args.jobs)


if __name__ == "__main__":
    main()
