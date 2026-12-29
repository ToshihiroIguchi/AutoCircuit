"""Experiment E4 of ``docs/VARPRO_PLAN.md`` section 8: tier 1 again, with a corrected bar.

Arm ``A`` is ``discover(mode="exhaustive")`` as shipped; arm ``B`` replaces the screen by
``varpro.eliminated_screen`` at a lower ``ABANDON_FACTOR``. Tier 2 is untouched.

* ``trace`` (step 1): both arms on seeds 0-1 at factor 100, recording every screen.
* ``tune``: no fitting; replays the abandon rule offline at smaller factors and picks one.
* ``confirm --factor F`` (step 2, gate V9): 13 cells on fresh seeds.
* ``analyze``: the V9 clauses for a ``confirm`` file.

Run from the repository root::

    python benchmarks/speedup/varpro_e4.py trace --out v9_trace.jsonl
    python benchmarks/speedup/varpro_e4.py tune --out v9_trace.jsonl
    python benchmarks/speedup/varpro_e4.py confirm --factor F --out v9.jsonl
    python benchmarks/speedup/varpro_e4.py analyze --out v9.jsonl
"""

from __future__ import annotations

import os

# Set before numpy is imported, here and in every spawned worker.
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"

import argparse
import importlib
import math
import sys
import time
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.append(str(_HERE))

import numpy as np  # noqa: E402
import varpro  # noqa: E402
import varpro_e1 as e1  # noqa: E402
import varpro_e3 as e3  # noqa: E402
from discovery_v2 import REFERENCES, _truth_verdict  # noqa: E402
from scipy.optimize import least_squares  # noqa: E402

from autocircuit.core import fit as fit_module  # noqa: E402
from autocircuit.core.circuit import Circuit  # noqa: E402

LIMIT = 5
ARMS = ("A", "B")
SHIPPED_FACTOR = 100.0
FACTORS = (100.0, 30.0, 10.0, 5.0, 3.0, 2.0)
TRACE_SEEDS = (0, 1)
CONFIRM_SEEDS = {0: (2, 3, 4), 1: (2, 3, 4, 5, 6), 2: (2, 3, 4, 5, 6)}
TOTAL_TIME_BAR = 0.9
REFERENCE_TIME_BAR = 1.0
COST_RTOL = 1e-6
#: Arm A's instrumented screen is compared with ``fit.screen`` on these calls.
CHECKED_CALLS = frozenset(range(5))
CHECK_EVERY = 500


def _discover_module() -> Any:
    return importlib.import_module("autocircuit.core.discover")


# =============================================================================================
# trace
# =============================================================================================


def trace_keys() -> list[tuple[str, int, int, str]]:
    return [
        (f"trace:ref{i}:seed{seed}:{arm}", i, seed, arm)
        for i in range(len(REFERENCES))
        for seed in TRACE_SEEDS
        for arm in ARMS
    ]


def traced_screen(arm: str, rows: list[dict[str, Any]]) -> Any:
    """``fit.screen`` (arm A) or ``varpro.eliminated_screen`` (arm B), recording each call."""

    def screen(
        circuit: str,
        spectrum: Any,
        *,
        weighting: Any = "modulus",
        seed: int = 0,
        popsize: int = 8,
        maxiter: int = 40,
        tol: float = 1e-4,
        abandon_above: float = math.inf,
        restarts: int = 1,
        context: Any = None,
    ) -> float:
        if restarts != 1:
            raise RuntimeError("the trace assumes one screen restart")
        row: dict[str, Any] = {
            "text": circuit,
            "abandon_above": abandon_above,
            "raw": math.inf,
            "polished": False,
            "polished_cost": None,
            "global_s": 0.0,
            "polish_s": 0.0,
        }
        rows.append(row)
        started = time.process_time()
        try:
            problem = fit_module._Problem(
                Circuit.parse(circuit), spectrum, weighting, None, {}, None, 3.0, context
            )
            budget = {"seed": seed, "popsize": popsize, "maxiter": maxiter, "tol": tol}
            if arm == "A":
                x = fit_module._global_stage(problem, workers=1, time_limit=None, x0=None, **budget)
            else:
                x = varpro.eliminated_global_stage(problem, **budget)
            cost = problem.cost(x)
            row["raw"] = cost
            row["global_s"] = time.process_time() - started
            if not math.isfinite(cost) or cost > abandon_above:
                return min(math.inf, cost)
            started = time.process_time()
            local = least_squares(
                problem.residuals,
                problem.canonicalize(x),
                bounds=(problem.lower_x, problem.upper_x),
                method="trf",
                xtol=fit_module.SCREEN_LOCAL.xtol,
                ftol=fit_module.SCREEN_LOCAL.ftol,
                gtol=fit_module.SCREEN_LOCAL.gtol,
                max_nfev=fit_module.SCREEN_LOCAL.max_nfev,
            )
            polished = float(np.dot(local.fun, local.fun))
            row["polish_s"] = time.process_time() - started
            row["polished"] = True
            row["polished_cost"] = polished
            return min(math.inf, polished if math.isfinite(polished) else cost)
        except Exception:
            row["raised"] = True
            raise

    return screen


def trace_cell(reference_index: int, seed: int, arm: str, limit: int) -> dict[str, Any]:
    module = _discover_module()
    reference = REFERENCES[reference_index]
    data = reference.spectrum(seed)
    real_screen, real_shortlist = module.screen, module._shortlist
    rows: list[dict[str, Any]] = []
    shortlist: dict[str, Any] = {}
    checked = [0]
    inner = traced_screen(arm, rows)

    def screen(circuit: str, spectrum: Any, **kwargs: Any) -> float:
        index = len(rows)
        cost = inner(circuit, spectrum, **kwargs)
        if arm == "A" and (index in CHECKED_CALLS or index % CHECK_EVERY == 0):
            expected = real_screen(circuit, spectrum, **kwargs)
            if not (cost == expected or (math.isnan(cost) and math.isnan(expected))):
                raise AssertionError(f"instrumented screen differs: {circuit} {cost} {expected}")
            checked[0] += 1
        return cost

    def recording_shortlist(scored: Any, n_refine: int, n_data: int, criterion: str) -> Any:
        texts = real_shortlist(scored, n_refine, n_data, criterion)
        shortlist.update(n_refine=n_refine, n_data=n_data, criterion=criterion, texts=texts)
        return texts

    module.screen, module._shortlist = screen, recording_shortlist
    try:
        module.discover(
            data,
            pool=reference.pool,
            mode="exhaustive",
            exhaustive_limit=limit,
            workers=1,
            seed=seed,
        )
    finally:
        module.screen, module._shortlist = real_screen, real_shortlist
    if not rows or not shortlist or (arm == "A" and not checked[0]):
        raise RuntimeError("a patch never took effect")
    return {
        "kind": "trace",
        "ref_index": reference_index,
        "seed": seed,
        "arm": arm,
        "limit": limit,
        "checked": checked[0],
        "rows": rows,
        "shortlist": shortlist,
    }


# =============================================================================================
# tune
# =============================================================================================


def replay(rows: list[dict[str, Any]], factor: float) -> dict[str, Any]:
    """The sequential screen at ``factor``, using ``discover.screen_plan`` for the thresholds.

    A candidate the replay would polish but the trace never polished keeps its raw cost, is
    charged no polish time and is counted in ``missing``.
    """
    module = _discover_module()
    shipped = module.ABANDON_FACTOR
    module.ABANDON_FACTOR = factor
    seconds = 0.0
    missing: list[str] = []
    thresholds: list[float] = []
    try:
        plan = module.screen_plan([row["text"] for row in rows], chunk=1)
        tasks = next(plan)
        scored: list[tuple[float, str]] = []
        for row in rows:
            (task,) = tasks
            thresholds.append(task.abandon_above)
            raw = row["raw"]
            cost = math.inf if row.get("raised") else min(math.inf, raw)
            seconds += row["global_s"]
            if not row.get("raised") and math.isfinite(raw) and raw <= task.abandon_above:
                if row["polished"]:
                    polished = row["polished_cost"]
                    cost = min(math.inf, polished if math.isfinite(polished) else raw)
                    seconds += row["polish_s"]
                else:
                    missing.append(row["text"])
            try:
                tasks = plan.send([cost])
            except StopIteration as done:
                scored = list(done.value)
    finally:
        module.ABANDON_FACTOR = shipped
    return {"scored": scored, "s": seconds, "missing": missing, "thresholds": thresholds}


def truth_listed(texts: list[str], reference_index: int) -> bool:
    canonical = REFERENCES[reference_index].canonical
    return any(Circuit.parse(text).canonical_form() == canonical for text in texts)


def qualifies(total_ratio: float, ratios: list[float], listed: list[bool]) -> bool:
    return (
        total_ratio <= TOTAL_TIME_BAR
        and all(r <= REFERENCE_TIME_BAR for r in ratios)
        and all(listed)
    )


def select_factor(passing: dict[float, bool]) -> float | None:
    """The largest qualifying factor, or None."""
    return max((factor for factor, ok in passing.items() if ok), default=None)


def tune(records: dict[str, dict[str, Any]]) -> None:
    keys = trace_keys()
    cells = {k: r for k, r in records.items() if r.get("kind") == "trace" and "rows" in r}
    missing = sum(k not in records for k, _, _, _ in keys)
    crashed = sum("error" in records.get(k, {}) for k, _, _, _ in keys)
    off_limit = sum(r["limit"] != LIMIT for r in cells.values())
    incomplete = e3._incomplete(missing, crashed + off_limit)

    pairs = [
        (i, seed, cells[a], cells[a[:-1] + "B"])
        for a, i, seed, arm in keys
        if arm == "A" and a in cells and a[:-1] + "B" in cells
    ]
    if not pairs:
        return
    module = _discover_module()
    cpu_a: dict[int, float] = {}
    for i, seed, a, b in pairs:
        cpu_a[i] = cpu_a.get(i, 0.0) + sum(r["global_s"] + r["polish_s"] for r in a["rows"])
        for cell in (a, b):
            again = replay(cell["rows"], SHIPPED_FACTOR)
            if again["thresholds"] != [r["abandon_above"] for r in cell["rows"]]:
                print(f"  WARNING: replay at {SHIPPED_FACTOR:g} differs from the run, "
                      f"ref{i} seed{seed} {cell['arm']}")  # fmt: skip
        print(
            f"  ref{i} seed{seed}: A has the truth on its shortlist: "
            f"{truth_listed(a['shortlist']['texts'], i)}"
        )

    passing: dict[float, bool] = {}
    print(f"  {'factor':>6s} {'ref':>4s} {'A cpu s':>8s} {'B cpu s':>8s} {'B/A':>5s} "
          f"{'no polish':>9s}  truth listed (per seed)")  # fmt: skip
    for factor in FACTORS:
        cpu_b: dict[int, float] = {}
        listed: dict[int, list[bool]] = {}
        unpolished: dict[int, list[str]] = {}
        for i, _seed, _a, b in pairs:
            out = replay(b["rows"], factor)
            short = b["shortlist"]
            texts = module._shortlist(
                out["scored"], short["n_refine"], short["n_data"], short["criterion"]
            )
            cpu_b[i] = cpu_b.get(i, 0.0) + out["s"]
            listed.setdefault(i, []).append(truth_listed(texts, i))
            unpolished.setdefault(i, []).extend(out["missing"])
        for i in sorted(cpu_b):
            print(
                f"  {factor:6g} {i:4d} {cpu_a[i]:8.1f} {cpu_b[i]:8.1f} {cpu_b[i] / cpu_a[i]:5.2f} "
                f"{len(unpolished[i]):9d}  {listed[i]}"
            )
            if unpolished[i]:
                print(f"         no traced polish: {unpolished[i][:10]}")
        total = sum(cpu_b.values()) / sum(cpu_a.values())
        passing[factor] = qualifies(
            total, [cpu_b[i] / cpu_a[i] for i in cpu_b], [x for v in listed.values() for x in v]
        )
        print(f"  {factor:6g}  all total B/A {total:.2f} -> qualifies: {passing[factor]}")
    chosen = select_factor(passing)
    if incomplete:
        print("  no factor is selected from an incomplete trace")
    elif chosen is None:
        print("  NO FACTOR QUALIFIES: E4 stops and fails on time")
    else:
        print(f"  chosen factor: {chosen:g}")


# =============================================================================================
# confirm
# =============================================================================================


def confirm_keys() -> list[tuple[str, int, int]]:
    return [
        (f"confirm:ref{i}:seed{seed}", i, seed)
        for i, seeds in CONFIRM_SEEDS.items()
        for seed in seeds
    ]


def confirm_cell(
    reference_index: int, seed: int, index: int, factor: float, limit: int
) -> dict[str, Any]:
    """Both arms of one cell in one process, order alternating with ``index``."""
    e1.require_tier2_is_plain_fit("V9 (varpro_e4.py confirm)")
    module = _discover_module()
    reference = REFERENCES[reference_index]
    data = reference.spectrum(seed)
    real_screen, real_all = module.screen, module._screen_all
    real_abandon, real_factor = module._abandon_at, module.ABANDON_FACTOR

    warm = e1.spectrum_of("par5")
    for function in (real_screen, varpro.eliminated_screen, fit_module.fit):
        function(e1.truth_cases()["par5"], warm, seed=99)

    state: dict[str, Any] = {}

    def screen_all(*args: Any, **kwargs: Any) -> Any:
        cpu, wall = time.process_time(), time.perf_counter()
        out = real_all(*args, **kwargs)
        state["tier1_cpu_s"] = time.process_time() - cpu
        state["tier1_wall_s"] = time.perf_counter() - wall
        return out

    def patched_screen(*args: Any, **kwargs: Any) -> float:
        state["patched"] += 1
        return varpro.eliminated_screen(*args, **kwargs)

    def checked_abandon(best: dict[float, float], complexity: float) -> float:
        out = real_abandon(best, complexity)
        if math.isfinite(out):
            if out != best[complexity] * state["factor"]:
                raise RuntimeError("ABANDON_FACTOR patch did not take effect")
            state["thresholds"] += 1
        return out

    arms: dict[str, Any] = {}
    order = ARMS if index % 2 == 0 else ARMS[::-1]
    for arm in order:
        state.clear()
        state.update(patched=0, thresholds=0, factor=factor if arm == "B" else real_factor)
        module._screen_all, module._abandon_at = screen_all, checked_abandon
        if arm == "B":
            module.screen, module.ABANDON_FACTOR = patched_screen, factor
        try:
            cpu, wall = time.process_time(), time.perf_counter()
            result = module.discover(
                data,
                pool=reference.pool,
                mode="exhaustive",
                exhaustive_limit=limit,
                workers=1,
                seed=seed,
            )
            cpu, wall = time.process_time() - cpu, time.perf_counter() - wall
        finally:
            module.screen, module.ABANDON_FACTOR = real_screen, real_factor
            module._screen_all, module._abandon_at = real_all, real_abandon
        if not state["thresholds"] or (arm == "B") != bool(state["patched"]):
            raise RuntimeError(f"arm {arm}: patches did not behave as intended")
        verdict = _truth_verdict(result, reference)
        rec = result.recommended
        truth = next(
            (c for c in result.candidates if c.circuit.canonical_form() == reference.canonical),
            None,
        )
        arms[arm] = {
            "cpu_s": cpu,
            "wall_s": wall,
            "tier1_cpu_s": state["tier1_cpu_s"],
            "tier1_wall_s": state["tier1_wall_s"],
            "reported": verdict.reported,
            "on_front": verdict.on_front,
            "recommended": verdict.is_recommendation,
            "recommendation": None
            if rec is None
            else {
                "circuit": rec.circuit.to_string(),
                "complexity": rec.complexity,
                "ssr": rec.result.statistics.ssr,
                "aicc": rec.aicc,
            },
            "truth_ssr": None if truth is None else truth.result.statistics.ssr,
            "candidates": [
                {
                    "circuit": c.circuit.to_string(),
                    "complexity": c.complexity,
                    "ssr": c.result.statistics.ssr,
                }
                for c in result.candidates
            ],
            "front_complexities": [c.complexity for c in result.pareto],
        }
    refit = fit_module.fit(reference.circuit, data, restarts=10, seed=0)
    return {
        "kind": "confirm",
        "ref_index": reference_index,
        "seed": seed,
        "factor": factor,
        "limit": limit,
        "order": list(order),
        "truth_complexity": Circuit.parse(reference.circuit).complexity,
        "truth_ten_restart_ssr": refit.statistics.ssr,
        "arms": arms,
    }


# =============================================================================================
# analyze
# =============================================================================================


def judge_loss(cell: dict[str, Any]) -> dict[str, Any] | None:
    """None unless B loses ``recommended``; otherwise the loss and whether it is excused."""
    a, b = cell["arms"]["A"], cell["arms"]["B"]
    if not a["recommended"] or b["recommended"]:
        return None
    known = [a["truth_ssr"], b["truth_ssr"], cell["truth_ten_restart_ssr"]]
    best = min(c for c in known if c is not None)
    rec = b["recommendation"]
    excused = (
        rec is not None
        and rec["complexity"] <= cell["truth_complexity"]
        and rec["ssr"] <= best * (1 + COST_RTOL)
    )
    return {"replacement": rec, "truth_best_ssr": best, "excused": excused}


def front_levels(cell: dict[str, Any]) -> tuple[int, int]:
    """``(levels where B is >1% above A, levels where A is >1% above B)``."""
    arms = cell["arms"]
    levels = set(arms["A"]["front_complexities"]) | set(arms["B"]["front_complexities"])
    b_worse = a_worse = 0
    for level in levels:
        best = {
            arm: min(
                (c["ssr"] for c in arms[arm]["candidates"] if c["complexity"] <= level),
                default=math.inf,
            )
            for arm in ARMS
        }
        b_worse += best["B"] > 1.01 * best["A"]
        a_worse += best["A"] > 1.01 * best["B"]
    return b_worse, a_worse


def analyze(records: dict[str, dict[str, Any]]) -> None:
    print("== V9 (tier 1 on fresh seeds) ==")
    keys = confirm_keys()
    cells = {k: records[k] for k, _, _ in keys if k in records and "arms" in records[k]}
    missing = sum(k not in records for k, _, _ in keys)
    crashed = sum("error" in records.get(k, {}) for k, _, _ in keys)
    off_limit = sum(r["limit"] != LIMIT for r in cells.values())
    factors = sorted({r["factor"] for r in cells.values()})
    print(f"  factor(s): {factors}")
    mixed = max(len(factors) - 1, 0)
    incomplete = e3._incomplete(missing, crashed + off_limit + mixed)

    lost_reported: list[str] = []
    real: list[str] = []
    b_worse = a_worse = 0
    cpu = dict.fromkeys(ARMS, 0.0)
    for key, cell in cells.items():
        print(f"  {key} (order {''.join(cell['order'])})")
        for arm in ARMS:
            a = cell["arms"][arm]
            cpu[arm] += a["cpu_s"]
            rec = a["recommendation"] or {"circuit": None, "ssr": math.nan}
            print(
                f"    {arm} cpu {a['cpu_s']:7.1f}s (tier1 {a['tier1_cpu_s']:7.1f}s) "
                f"wall {a['wall_s']:7.1f}s reported={a['reported']} on_front={a['on_front']} "
                f"recommended={a['recommended']} -> {rec['circuit']} ssr={rec['ssr']:.6g}"
            )
        if cell["arms"]["A"]["reported"] and not cell["arms"]["B"]["reported"]:
            lost_reported.append(key)
        loss = judge_loss(cell)
        if loss is not None:
            rec = loss["replacement"] or {"circuit": None, "ssr": math.nan, "complexity": None}
            label = "excused" if loss["excused"] else "REAL"
            print(
                f"    {label} loss of recommended: replacement {rec['circuit']} "
                f"(complexity {rec['complexity']}) ssr={rec['ssr']:.9g}; truth (complexity "
                f"{cell['truth_complexity']}) best known ssr={loss['truth_best_ssr']:.9g}"
            )
            if not loss["excused"]:
                real.append(key)
        worse = front_levels(cell)
        b_worse += worse[0]
        a_worse += worse[1]

    ratio = cpu["B"] / cpu["A"] if cpu["A"] else math.nan
    clauses = (not lost_reported, not real, cpu["B"] <= cpu["A"], b_worse <= a_worse)
    print(f"  (a) no cell loses reported: {e3._status(clauses[0], incomplete)} {lost_reported}")
    print(f"  (b) no real loss of recommended: {e3._status(clauses[1], incomplete)} {real}")
    print(
        f"  (c) summed CPU B {cpu['B']:.1f}s <= A {cpu['A']:.1f}s (ratio {ratio:.2f}): "
        f"{e3._status(clauses[2], incomplete)}"
    )
    print(
        f"  (d) front levels B worse {b_worse} <= A worse {a_worse}: "
        f"{e3._status(clauses[3], incomplete)}"
    )
    print(f"  V9: {e3._status(all(clauses), incomplete)}")


# =============================================================================================
# Command line
# =============================================================================================


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    trace = sub.add_parser("trace")
    confirm = sub.add_parser("confirm")
    confirm.add_argument("--factor", type=float, required=True)
    for run in (trace, confirm):
        run.add_argument("--out", type=Path, required=True)
        run.add_argument("--jobs", type=int, default=6)
        run.add_argument("--limit", type=int, default=None, help="smoke test: first N cells")
        run.add_argument("--only", default=None, help="smoke test: keys containing this text")
        run.add_argument(
            "--exhaustive-limit", type=int, default=LIMIT, help="smoke test: override 5"
        )
    for name in ("tune", "analyze"):
        sub.add_parser(name).add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    if args.command == "tune":
        tune(e1.read_records(args.out))
        return
    if args.command == "analyze":
        analyze(e1.read_records(args.out))
        return
    if args.command == "trace":
        keys = [k for k, _, _, _ in trace_keys()]
        todo = [
            (key, trace_cell, (i, seed, arm, args.exhaustive_limit))
            for key, i, seed, arm in trace_keys()
        ]
    else:
        e1.require_tier2_is_plain_fit("V9 (varpro_e4.py confirm)")
        keys = [k for k, _, _ in confirm_keys()]
        todo = [
            (key, confirm_cell, (i, seed, n, args.factor, args.exhaustive_limit))
            for n, (key, i, seed) in enumerate(confirm_keys())
        ]
    if args.only is not None:
        todo = [cell for cell in todo if args.only in cell[0]]
    e1.write_meta(args.out, args.command, keys)
    e1.run_cells(args.out, todo[: args.limit], args.jobs, fresh_process=True)


if __name__ == "__main__":
    main()
