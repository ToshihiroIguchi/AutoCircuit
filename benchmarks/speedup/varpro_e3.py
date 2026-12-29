"""Experiment E3 of ``docs/VARPRO_PLAN.md`` section 7: the open checks on arm D.

* ``pipeline`` (V5): ``discover(mode="exhaustive")`` end to end. Arm ``A`` records every tier-1
  screen; ``A'`` (tier 2 reseeded by +1000) and ``D`` (tier 2 through ``fit_d``) replay them.
* ``refits`` (V6 and V7): V4's 129 topologies under four weightings, arms ``A``, ``A'``, ``D``,
  plus an independent reference panel under ``modulus``.
* ``analyze``: no fitting; prints every V5-V7 clause for whatever the ``--out`` files hold.
* ``pyodide-cases`` (V8): writes the eight cases that ``varpro_pyodide.mjs`` runs.

Results are appended to ``--out`` as JSON lines and a rerun skips finished cells. Run from the
repository root::

    python benchmarks/speedup/varpro_e3.py pipeline --out v5.jsonl
    python benchmarks/speedup/varpro_e3.py refits --out v6.jsonl
    python benchmarks/speedup/varpro_e3.py analyze --out v5.jsonl v6.jsonl
    python benchmarks/speedup/varpro_e3.py pyodide-cases --out v8_cases.json
    node benchmarks/speedup/varpro_pyodide.mjs v8_cases.json
"""

from __future__ import annotations

import os

# Set before numpy is imported, here and in every spawned worker.
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"

import argparse
import importlib
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
for _path in (_HERE, _HERE.parent / "measured"):
    if str(_path) not in sys.path:
        sys.path.append(str(_path))

import numpy as np  # noqa: E402
import varpro_e1 as e1  # noqa: E402
import varpro_e2 as e2  # noqa: E402
import varpro_fit  # noqa: E402
from datasets import DATASETS  # noqa: E402
from discovery_v2 import REFERENCES, _truth_verdict  # noqa: E402

from autocircuit.core import fit as fit_module  # noqa: E402
from autocircuit.core.circuit import Circuit  # noqa: E402
from autocircuit.core.spectrum import Spectrum  # noqa: E402
from autocircuit.io import read  # noqa: E402

LANDSCAPE = _HERE / "varpro_v2.jsonl"

#: V5: seeds per index into ``REFERENCES`` (cap, mw2, randles).
REFERENCE_SEEDS = {0: 2, 1: 4, 2: 4}
REFERENCE_LIMIT = 5
MEASURED_LIMIT = 4
MEASURED_POOL = ("R", "C", "L", "CPE")

WEIGHTINGS = ("modulus", "unit", "proportional", "auto")
ARMS = ("A", "A'", "D")
PRIME_SEED = 1000
PANEL_PLAIN_SEED = 2000
PANEL_ELIMINATED_SEED = 2005
V8_CASES = 8


# =============================================================================================
# V5: the pipeline
# =============================================================================================


def pipeline_keys() -> list[tuple[str, str, int | str, int]]:
    """``(key, kind, reference index or dataset id, seed)`` for every registered cell."""
    cells: list[tuple[str, str, int | str, int]] = [
        (f"pipeline:ref{i}:seed{seed}", "reference", i, seed)
        for i, count in REFERENCE_SEEDS.items()
        for seed in range(count)
    ]
    cells += [(f"pipeline:measured:{d.id}", "measured", d.id, 0) for d in DATASETS]
    return cells


def _spread_warns(result: fit_module.FitResult) -> bool:
    return any(s > fit_module._RESTART_SPREAD_WARNING for s in result.restart_spread.values())


def pipeline_cell(kind: str, source: int | str, seed: int, limit: int) -> dict[str, Any]:
    """Arms A, A' and D of one ``discover`` cell; runs in its own process."""
    e1.require_tier2_is_plain_fit("V5 (varpro_e3.py pipeline)")
    module = importlib.import_module("autocircuit.core.discover")
    reference = None
    if kind == "reference":
        reference = REFERENCES[int(source)]
        data, pool = reference.spectrum(seed), reference.pool
    else:
        dataset = next(d for d in DATASETS if d.id == source)
        data = read(dataset.path, format=dataset.format, **dataset.reader_hints)
        pool = MEASURED_POOL

    real_screen, real_fit = module.screen, module.fit
    warm = e1.spectrum_of("par5")
    for function in (fit_module.fit, varpro_fit.fit_d):
        function(e1.truth_cases()["par5"], warm, seed=99)
    real_screen(e1.truth_cases()["par5"], warm, seed=99)

    recorded: dict[tuple[Any, ...], tuple[float, BaseException | None, float]] = {}
    state: dict[str, Any] = {}

    def screen_key(circuit: Any, kwargs: dict[str, Any]) -> tuple[Any, ...]:
        text = circuit if isinstance(circuit, str) else circuit.to_string()
        names = ("weighting", "seed", "popsize", "maxiter", "tol", "abandon_above", "restarts")
        return (text, *(kwargs.get(name) for name in names))

    def patched_screen(circuit: Any, spectrum: Spectrum, **kwargs: Any) -> float:
        key = screen_key(circuit, kwargs)
        if state["arm"] == "A":
            started = time.perf_counter()
            cost, error = math.inf, None
            try:
                cost = real_screen(circuit, spectrum, **kwargs)
            except Exception as exc:
                error = exc
            recorded[key] = (cost, error, time.perf_counter() - started)
        if key not in recorded:
            raise RuntimeError(f"replay lookup missed: {key}")
        cost, error, elapsed = recorded[key]
        state["screens"] += 1
        state["tier1_s"] += elapsed
        if error is not None:
            raise error
        return cost

    def patched_fit(circuit: Any, spectrum: Spectrum, **kwargs: Any) -> fit_module.FitResult:
        text = circuit if isinstance(circuit, str) else circuit.to_string()
        row: dict[str, Any] = {"circuit": text}
        state["refits"].append(row)
        if state["arm"] == "A'":
            kwargs["seed"] = kwargs.get("seed", 0) + PRIME_SEED
        function = varpro_fit.fit_d if state["arm"] == "D" else real_fit
        started = time.perf_counter()
        try:
            result = function(circuit, spectrum, **kwargs)
        except Exception as exc:
            row["exception"] = repr(exc)
            raise
        finally:
            row["s"] = time.perf_counter() - started
        row.update(
            ssr=result.statistics.ssr,
            spread_warning=_spread_warns(result),
            n_warnings=len(result.warnings),
            n_restarts=result.n_restarts,
        )
        return result

    module.screen, module.fit = patched_screen, patched_fit  # type: ignore[attr-defined]
    arms: dict[str, Any] = {}
    try:
        for arm in ARMS:
            state.update(arm=arm, screens=0, tier1_s=0.0, refits=[])
            result = module.discover(
                data, pool=pool, mode="exhaustive", exhaustive_limit=limit, workers=1, seed=seed
            )
            if not state["screens"] or not state["refits"]:
                raise RuntimeError(f"arm {arm}: a patch never took effect")
            rec = result.recommended
            out: dict[str, Any] = {
                "tier1_s": state["tier1_s"],
                "tier2_s": sum(row["s"] for row in state["refits"]),
                "n_screens": state["screens"],
                "refits": state["refits"],
                "recommendation": None if rec is None else rec.circuit.to_string(),
                "front": [
                    {
                        "circuit": c.circuit.to_string(),
                        "complexity": c.complexity,
                        "cost": c.result.statistics.ssr,
                    }
                    for c in result.pareto
                ],
            }
            if rec is not None:
                out.update(
                    canonical=rec.circuit.canonical_form(),
                    chi2=rec.result.statistics.chi2_reduced,
                    complexity=rec.complexity,
                    aicc=rec.aicc,
                )
            if reference is not None:
                verdict = _truth_verdict(result, reference)
                out.update(
                    reported=verdict.reported,
                    on_front=verdict.on_front,
                    recommended=verdict.is_recommendation,
                )
            arms[arm] = out
    finally:
        module.screen, module.fit = real_screen, real_fit  # type: ignore[attr-defined]
    return {
        "kind": "pipeline",
        "cell_kind": kind,
        "source": source,
        "seed": seed,
        "limit": limit,
        "arms": arms,
    }


# =============================================================================================
# V6 and V7: refits
# =============================================================================================


def topologies() -> list[tuple[str, str, str]]:
    """V4's ``(spectrum id, circuit, origin)``, in V4's order."""
    chosen = e2.select_topologies(LANDSCAPE, e2.TOP_PER_ARM)
    chosen.sort(key=lambda c: -Circuit.parse(c[1]).n_params)
    return chosen


def refit_key(weighting: str, spectrum_id: str, circuit: str) -> str:
    return f"refits:{weighting}:{spectrum_id}:{circuit}"


_WARMED = False


def run_arm(arm: str, circuit: str, data: Spectrum, weighting: Any) -> dict[str, Any]:
    """One arm on one topology; an exception is recorded with an infinite cost."""
    started = time.perf_counter()
    try:
        if arm == "D":
            result = varpro_fit.fit_d(circuit, data, weighting=weighting, seed=0)
        else:
            seed = PRIME_SEED if arm == "A'" else 0
            result = fit_module.fit(circuit, data, weighting=weighting, restarts=5, seed=seed)
    except Exception as error:
        return {"cost": math.inf, "s": time.perf_counter() - started, "exception": repr(error)}
    seconds = time.perf_counter() - started
    return {
        "cost": float(result.residuals @ result.residuals),
        "s": seconds,
        "max_spread": max(result.restart_spread.values(), default=0.0),
        "spread_warning": _spread_warns(result),
        "n_warnings": len(result.warnings),
        "escalated": arm == "D" and result.n_restarts > 5,
    }


def run_panel(circuit: str, data: Spectrum) -> dict[str, Any]:
    """Five plain and five eliminated publication-budget restarts, independent of every arm."""
    try:
        runs = [
            varpro_fit.run_restarts(
                circuit,
                data,
                eliminated=eliminated,
                weighting="modulus",
                restarts=5,
                seed=seed,
                budget=varpro_fit.PUBLISH_STAGE,
            )
            for eliminated, seed in ((False, PANEL_PLAIN_SEED), (True, PANEL_ELIMINATED_SEED))
        ]
        costs, spread = varpro_fit.pooled_spread(runs)
    except Exception as error:
        return {"exception": repr(error)}
    top = max(spread.values(), default=0.0)
    return {
        "best": costs[0],
        "costs": costs,
        "max_spread": top,
        "flag": top > fit_module._RESTART_SPREAD_WARNING,
    }


def refit_cell(
    weighting: str, spectrum_id: str, circuit: str, index: int, origin: str
) -> dict[str, Any]:
    global _WARMED
    data = e1.spectrum_of(spectrum_id)
    if not _WARMED:  # one warm-up per worker process
        for arm in ARMS:
            run_arm(arm, "R1-p(R2,C1)", data, "modulus")
        _WARMED = True
    shift = index % len(ARMS)  # rotate so no arm always runs first
    arms = {arm: run_arm(arm, circuit, data, weighting) for arm in ARMS[shift:] + ARMS[:shift]}
    record = {
        "kind": "refits",
        "weighting": weighting,
        "spectrum": spectrum_id,
        "circuit": circuit,
        "origin": origin,
        "arms": arms,
    }
    if weighting == "modulus":
        record["panel"] = run_panel(circuit, data)
    return record


# =============================================================================================
# Analysis
# =============================================================================================


def _incomplete(missing: int, crashed: int) -> bool:
    if missing or crashed:
        print(f"  *** INCOMPLETE: {missing} cells missing, {crashed} crashed/failed ***")
        print("  *** verdicts below are not the pre-registered ones ***")
        return True
    return False


def _status(passed: bool, incomplete: bool) -> str:
    return "INCOMPLETE" if incomplete else e1.verdict(passed)


def analyze_pipeline(records: dict[str, dict[str, Any]]) -> None:
    print("\n== V5 (discover end to end) ==")
    cells = {k: r for k, r in records.items() if r.get("kind") == "pipeline" and "arms" in r}
    keys = [k for k, _, _, _ in pipeline_keys()]
    missing = sum(k not in records for k in keys)
    crashed = sum("error" in records.get(k, {}) for k in keys)
    off_limit = [
        k
        for k, r in cells.items()
        if r["limit"] != (REFERENCE_LIMIT if r["cell_kind"] == "reference" else MEASURED_LIMIT)
    ]
    if off_limit:
        print(f"  {len(off_limit)} cells were run at a non-registered exhaustive limit")
    incomplete = _incomplete(missing, crashed + len(off_limit))

    lost: list[str] = []
    differs: dict[str, list[str]] = {"A'": [], "D": []}
    totals = {a: [0.0, 0.0] for a in ARMS}
    for key in keys:
        if key not in cells:
            continue
        arms = cells[key]["arms"]
        print(f"  {key} (limit {cells[key]['limit']})")
        for name in ARMS:
            a = arms[name]
            totals[name][0] += a["tier1_s"]
            totals[name][1] += a["tier2_s"]
            truth = (
                f" reported={a['reported']} on_front={a['on_front']} recommended={a['recommended']}"
                if "reported" in a
                else ""
            )
            failed = sum("exception" in row for row in a["refits"])
            flagged = sum(row.get("spread_warning", False) for row in a["refits"])
            print(
                f"    {name:2s} tier1 {a['tier1_s']:7.1f}s tier2 {a['tier2_s']:7.1f}s{truth} "
                f"-> {a['recommendation']} chi2={a.get('chi2', math.nan):.4g} "
                f"aicc={a.get('aicc', math.nan):.6g} front={len(a['front'])} "
                f"refits={len(a['refits'])} (raised {failed}, spread-warned {flagged})"
            )
        if cells[key]["cell_kind"] == "reference":
            lost += [
                f"{key}:{field}"
                for field in ("reported", "recommended")
                if arms["A"][field] and not arms["D"][field]
            ]
        else:
            for name in ("A'", "D"):
                if arms[name].get("canonical") != arms["A"].get("canonical"):
                    differs[name].append(key)

    print(
        f"  clause (a) D loses no reported/recommended that A has: "
        f"{_status(not lost, incomplete)} {lost}"
    )
    extra = [k for k in differs["D"] if k not in differs["A'"]]
    unexplained = []
    for key in extra:
        arms = cells[key]["arms"]
        ssr = {
            name: {row["circuit"]: row["ssr"] for row in arms[name]["refits"] if "ssr" in row}
            for name in ("A", "D")
        }
        print(f"    extra difference {key}:")
        for source in ("A", "D"):
            text = arms[source]["recommendation"]
            print(
                f"      {source}'s choice {text}: ssr A={ssr['A'].get(text, math.nan):.6g} "
                f"D={ssr['D'].get(text, math.nan):.6g}"
            )
        chosen = arms["D"]["recommendation"]
        if not ssr["D"].get(chosen, math.inf) < ssr["A"].get(chosen, math.nan) * (1 - 1e-6):
            unexplained.append(key)
    fewer = len(differs["D"]) <= len(differs["A'"])
    second = fewer or not unexplained
    print(
        f"  clause (b) measured cells differing from A: D {len(differs['D'])}, "
        f"A' {len(differs[PRIME])}; extra without a lower D chi2: {unexplained}: "
        f"{_status(second, incomplete)}"
    )
    for name in ARMS:
        print(f"  summed {name:2s}: tier1 {totals[name][0]:.1f}s tier2 {totals[name][1]:.1f}s")
    ratio = totals["D"][1] / totals["A"][1] if totals["A"][1] else math.nan
    print(
        f"  clause (c) D tier-2 time / A = {ratio:.2f} <= 0.50: {_status(ratio <= 0.5, incomplete)}"
    )
    print(f"  V5: {_status(not lost and second and ratio <= 0.5, incomplete)}")


PRIME = "A'"


def _weighting_cells(
    records: dict[str, dict[str, Any]], expected: list[str]
) -> tuple[list[dict[str, Any]], bool]:
    """The usable cells of one weighting and whether the set is incomplete."""
    present = [records[k] for k in expected if k in records and "arms" in records[k]]
    cells = [r for r in present if not any("exception" in a for a in r["arms"].values())]
    for r in present:
        for name, a in r["arms"].items():
            if "exception" in a:
                print(f"    exception {name} {r['spectrum']}:{r['circuit']}: {a['exception']}")
    missing = sum(k not in records for k in expected)
    crashed = len(expected) - missing - len(cells)
    return cells, _incomplete(missing, crashed)


def analyze_warnings(cells: list[dict[str, Any]], incomplete: bool) -> None:
    print("\n== V6 (the uniqueness warning, modulus) ==")
    usable = [r for r in cells if "exception" not in r["panel"]]
    if len(usable) != len(cells):
        incomplete = _incomplete(0, len(cells) - len(usable))
    flagged = sum(r["panel"]["flag"] for r in usable)
    print(f"  {len(usable)} topologies, panel flags {flagged} as non-unique")

    def on_panel(r: dict[str, Any], arm: str) -> bool:
        return r["arms"][arm]["cost"] <= 1.01 * r["panel"]["best"]

    def missed(r: dict[str, Any], arm: str) -> bool:
        return r["panel"]["flag"] and not r["arms"][arm]["spread_warning"]

    def silent_on(r: dict[str, Any], arm: str) -> bool:
        return missed(r, arm) and r["arms"][arm]["n_warnings"] == 0

    silent: dict[str, int] = {}
    print(f"  {'arm':3s} {'off panel':>9s} {'misses':>6s} {'silent':>6s}  (all-n misses/silent)")
    for arm in ARMS:
        near = [r for r in usable if on_panel(r, arm)]
        silent[arm] = sum(silent_on(r, arm) for r in near)
        print(
            f"  {arm:3s} {len(usable) - len(near):9d} {sum(missed(r, arm) for r in near):6d} "
            f"{silent[arm]:6d}  ({sum(missed(r, arm) for r in usable)}/"
            f"{sum(silent_on(r, arm) for r in usable)})"
        )
    paired = [
        (missed(r, "A"), missed(r, "D")) for r in usable if on_panel(r, "A") and on_panel(r, "D")
    ]
    a_only, d_only, p = e1.discordant(paired)
    quiet = silent["D"] <= max(silent["A"], silent[PRIME])
    no_worse = not (d_only > a_only and p < 0.05)
    print(
        f"  clause (a) D silent {silent['D']} <= max(A {silent['A']}, A' {silent[PRIME]}): "
        f"{_status(quiet, incomplete)}"
    )
    print(
        f"  clause (b) misses over {len(paired)} pairs: D only {d_only}, A only {a_only}, "
        f"McNemar p={p:.3g}: {_status(no_worse, incomplete)}"
    )
    print(f"  V6: {_status(quiet and no_worse, incomplete)}")


def analyze_weighting(weighting: str, cells: list[dict[str, Any]], incomplete: bool) -> str:
    print(f"\n  -- {weighting} ({len(cells)} topologies) --")
    if not cells:
        return "INCOMPLETE"

    def cost(r: dict[str, Any], arm: str) -> float:
        return r["arms"][arm]["cost"]

    time_of = {a: sum(r["arms"][a]["s"] for r in cells) for a in ARMS}
    worse = {a: sum(cost(r, a) > 1.01 * cost(r, "A") for r in cells) for a in ARMS}
    worse2 = {a: sum(cost(r, a) > 2.0 * cost(r, "A") for r in cells) for a in ARMS}
    print(
        f"  {'arm':3s} {'>1% vs A':>9s} {'>2x vs A':>9s} {'time s':>9s} {'time/A':>7s} {'esc':>4s}"
    )
    for a in ARMS:
        print(
            f"  {a:3s} {worse[a]:9d} {worse2[a]:9d} {time_of[a]:9.1f} "
            f"{time_of[a] / time_of['A']:7.2f} {sum(r['arms'][a]['escalated'] for r in cells):4d}"
        )
    for a in (PRIME, "D"):
        for r in cells:
            if cost(r, a) > 1.01 * cost(r, "A"):
                print(
                    f"    {a} loses {r['spectrum']}:{r['circuit']}: "
                    f"{cost(r, a):.6g} vs A {cost(r, 'A'):.6g}"
                )
    clauses = (
        worse["D"] <= worse[PRIME],
        worse2["D"] <= worse2[PRIME],
        time_of["D"] <= 0.5 * time_of["A"],
    )
    print(
        f"  (a) >1%: {worse['D']} <= {worse[PRIME]}: {_status(clauses[0], incomplete)}  "
        f"(b) >2x: {worse2['D']} <= {worse2[PRIME]}: {_status(clauses[1], incomplete)}  "
        f"(c) time {time_of['D'] / time_of['A']:.2f} <= 0.50: {_status(clauses[2], incomplete)}"
    )
    return _status(all(clauses), incomplete)


def analyze_refits(records: dict[str, dict[str, Any]]) -> None:
    chosen = topologies()
    outcomes = {}
    for weighting in WEIGHTINGS:
        expected = [refit_key(weighting, sid, circuit) for sid, circuit, _ in chosen]
        if weighting == "modulus":
            print("\n== modulus cells ==")
            cells, incomplete = _weighting_cells(records, expected)
            analyze_warnings(cells, incomplete)
            continue
        if weighting == WEIGHTINGS[1]:
            print("\n== V7 (other weightings) ==")
        cells, incomplete = _weighting_cells(records, expected)
        outcomes[weighting] = analyze_weighting(weighting, cells, incomplete)
    overall = (
        "INCOMPLETE"
        if "INCOMPLETE" in outcomes.values()
        else e1.verdict(all(v == "PASS" for v in outcomes.values()))
    )
    print(f"  V7: {overall} {outcomes}")


# =============================================================================================
# V8: cases for Pyodide
# =============================================================================================


def write_cases(path: Path, limit: int | None) -> None:
    ordered = sorted(topologies(), key=lambda c: (Circuit.parse(c[1]).n_params, c[1], c[0]))
    picks = [ordered[int(round(i))] for i in np.linspace(0, len(ordered) - 1, V8_CASES)]
    cases = []
    for spectrum_id, circuit, _ in picks[:limit]:
        data = e1.spectrum_of(spectrum_id)
        case: dict[str, Any] = {
            "spectrum": spectrum_id,
            "circuit": circuit,
            "f": data.f.tolist(),
            "re": data.z.real.tolist(),
            "im": data.z.imag.tolist(),
        }
        for name, function in (("fit", fit_module.fit), ("fit_d", varpro_fit.fit_d)):
            started = time.perf_counter()
            result = function(circuit, data, seed=0)
            case[name] = {
                "ssr": float(result.residuals @ result.residuals),
                "s": time.perf_counter() - started,
            }
        cases.append(case)
        print(f"  {spectrum_id}:{circuit} done", flush=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"expected": V8_CASES, "cases": cases}), encoding="utf-8")
    print(f"{len(cases)} of {V8_CASES} cases -> {path}")


# =============================================================================================
# Command line
# =============================================================================================


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    pipeline = sub.add_parser("pipeline")
    refits = sub.add_parser("refits")
    for run in (pipeline, refits):
        run.add_argument("--out", type=Path, required=True)
        run.add_argument("--jobs", type=int, default=6)
        run.add_argument("--limit", type=int, default=None, help="smoke test: first N cells")
    pipeline.add_argument("--only", default=None, help="smoke test: keys containing this text")
    pipeline.add_argument(
        "--exhaustive-limit", type=int, default=None, help="smoke test: override 5 and 4"
    )
    refits.add_argument("--weighting", choices=WEIGHTINGS, default=None, help="one only")
    sub.add_parser("analyze").add_argument("--out", type=Path, nargs="+", required=True)
    cases = sub.add_parser("pyodide-cases")
    cases.add_argument("--out", type=Path, required=True)
    cases.add_argument("--limit", type=int, default=None, help="smoke test: first N cases")
    args = parser.parse_args()

    if args.command == "pyodide-cases":
        write_cases(args.out, args.limit)
        return
    if args.command == "analyze":
        records: dict[str, dict[str, Any]] = {}
        for path in args.out:
            records.update(e1.read_records(path))
        kinds = {r.get("of") or r.get("kind") for r in records.values()}
        if "pipeline" in kinds:
            analyze_pipeline(records)
        if "refits" in kinds:
            analyze_refits(records)
        return

    if args.command == "pipeline":
        e1.require_tier2_is_plain_fit("V5 (varpro_e3.py pipeline)")
        todo = []
        for key, kind, source, seed in pipeline_keys():
            registered = REFERENCE_LIMIT if kind == "reference" else MEASURED_LIMIT
            limit = args.exhaustive_limit or registered
            if args.only is None or args.only in key:
                todo.append((key, pipeline_cell, (kind, source, seed, limit)))
        e1.write_meta(args.out, "pipeline", [k for k, _, _, _ in pipeline_keys()])
        e1.run_cells(args.out, todo[: args.limit], args.jobs, fresh_process=True)
        return

    chosen = topologies()
    weightings = WEIGHTINGS if args.weighting is None else (args.weighting,)
    todo = [
        (refit_key(w, sid, circuit), refit_cell, (w, sid, circuit, i, origin))
        for w in weightings
        for i, (sid, circuit, origin) in enumerate(chosen)
    ]
    keys = [refit_key(w, sid, c) for w in WEIGHTINGS for sid, c, _ in chosen]
    e1.write_meta(args.out, "refits", keys)
    e1.run_cells(args.out, todo[: args.limit], args.jobs)


if __name__ == "__main__":
    main()
