"""Experiment E5 of ``docs/VARPRO_PLAN.md`` section 11: arm D as shipped in the core.

* ``equivalence`` (V10): ``fit.refit`` against ``varpro_fit.fit_d`` on V8's eight topologies, and
  against ``fit.fit`` (bit for bit) under every other weighting.
* ``pipeline`` (V11): ``discover(mode="exhaustive")`` end to end on 20 cells. Tier 1 runs once per
  cell (arm ``A``) and is replayed. Tier 2 is ``A`` plain ``fit()``, ``A'`` the same reseeded by
  +1000, ``D`` the production ``refit()``.
* ``refits`` (V12): V4's 129 topologies under ``modulus`` on new noise draws and search seeds.
* ``analyze``: no fitting; prints every V11 and V12 clause for whatever the ``--out`` files hold.

Results are appended to ``--out`` as JSON lines and a rerun skips finished cells. Run from the
repository root::

    python benchmarks/speedup/varpro_e5.py equivalence
    python benchmarks/speedup/varpro_e5.py pipeline --out v11.jsonl
    python benchmarks/speedup/varpro_e5.py refits --out v12.jsonl
    python benchmarks/speedup/varpro_e5.py analyze --out v11.jsonl v12.jsonl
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
import varpro_e1 as e1  # noqa: E402
import varpro_e3 as e3  # noqa: E402
import varpro_e4 as e4  # noqa: E402
import varpro_fit  # noqa: E402
from datasets import DATASETS  # noqa: E402
from discovery_v2 import LARGE_REFERENCES, REFERENCES, _truth_verdict  # noqa: E402

from autocircuit.core import fit as fit_module  # noqa: E402
from autocircuit.core.circuit import Circuit  # noqa: E402
from autocircuit.core.spectrum import Spectrum  # noqa: E402
from autocircuit.io import read  # noqa: E402

#: V11: noise and search seeds per index into ``REFERENCES`` (cap, mw2, randles).
REFERENCE_SEEDS = {0: (2, 3, 4), 1: (4, 5, 6, 7, 8), 2: (4, 5, 6, 7, 8)}
MEASURED_SEED = 1
ARMS = e3.ARMS  # ("A", "A'", "D")
PRIME = e3.PRIME
#: V12: noise seed of every spectrum, and each arm's search seed.
NOISE_SEED = 1
SEARCH_SEEDS = {"A": 100, "A'": 1100, "D": 100}
RTOL = 1e-9


# =============================================================================================
# V10: equivalence to what was measured
# =============================================================================================


def v8_cases() -> list[tuple[str, str]]:
    """The eight ``(spectrum id, circuit)`` pairs ``varpro_e3.py pyodide-cases`` picks."""
    ordered = sorted(e3.topologies(), key=lambda c: (Circuit.parse(c[1]).n_params, c[1], c[0]))
    picks = [ordered[int(round(i))] for i in np.linspace(0, len(ordered) - 1, e3.V8_CASES)]
    return [(spectrum_id, circuit) for spectrum_id, circuit, _ in picks]


def relative_difference(a: Any, b: Any) -> float:
    a, b = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
    if a.shape != b.shape:
        return math.inf
    scale = np.maximum(np.abs(a), np.abs(b))
    return float(np.max(np.where(a == b, 0.0, np.abs(a - b) / np.where(scale > 0, scale, 1.0))))


def same_as_measured(mine: fit_module.FitResult, theirs: fit_module.FitResult) -> tuple[bool, str]:
    differences = {
        "ssr": relative_difference(mine.statistics.ssr, theirs.statistics.ssr),
        "values": relative_difference(mine.values, theirs.values),
        "spread": relative_difference(
            list(mine.restart_spread.values()), list(theirs.restart_spread.values())
        )
        if list(mine.restart_spread) == list(theirs.restart_spread)
        else math.inf,
    }
    passed = max(differences.values()) <= RTOL and mine.n_restarts == theirs.n_restarts
    detail = ", ".join(f"{k} {v:.1e}" for k, v in differences.items())
    return passed, f"restarts {mine.n_restarts}/{theirs.n_restarts}, {detail}"


def bit_identical(a: fit_module.FitResult, b: fit_module.FitResult) -> bool:
    return (
        np.array_equal(a.values, b.values)
        and np.array_equal(a.residuals, b.residuals)
        and np.array_equal(a.statistics.stderr, b.statistics.stderr, equal_nan=True)
        and a.restart_spread == b.restart_spread
        and (a.n_restarts, a.message, a.success) == (b.n_restarts, b.message, b.success)
    )


def equivalence() -> bool:
    print("== V10 (refit against fit_d under modulus, against fit otherwise) ==")
    passed = True
    for spectrum_id, circuit in v8_cases():
        data = e1.spectrum_of(spectrum_id)
        ok, detail = same_as_measured(
            fit_module.refit(circuit, data, seed=0), varpro_fit.fit_d(circuit, data, seed=0)
        )
        passed &= ok
        print(f"  {e1.verdict(ok)} {spectrum_id}:{circuit} modulus: {detail}", flush=True)
        for weighting in e3.WEIGHTINGS[1:]:
            ok = bit_identical(
                fit_module.refit(circuit, data, weighting=weighting, seed=0),
                fit_module.fit(circuit, data, weighting=weighting, seed=0),
            )
            passed &= ok
            print(
                f"  {e1.verdict(ok)} {spectrum_id}:{circuit} {weighting}: bit-identical {ok}",
                flush=True,
            )
    print(f"  V10: {e1.verdict(passed)}")
    return passed


# =============================================================================================
# V11: the pipeline
# =============================================================================================


def pipeline_keys() -> list[tuple[str, str, int | str, int]]:
    """``(key, kind, reference index or dataset id, seed)`` for the 20 registered cells."""
    cells: list[tuple[str, str, int | str, int]] = [
        (f"v11:ref{i}:seed{seed}", "reference", i, seed)
        for i, seeds in REFERENCE_SEEDS.items()
        for seed in seeds
    ]
    cells += [
        (f"v11:measured:{d.id}:seed{MEASURED_SEED}", "measured", d.id, MEASURED_SEED)
        for d in DATASETS
    ]
    return cells


def _check_arm(arm: str, state: dict[str, Any], result: Any) -> None:
    """Raise unless every number in the report came from this arm's patched tier 2."""
    if not state["screens"] or not state["refits"]:
        raise RuntimeError(f"arm {arm}: a patch never took effect")
    recorded = {(row["circuit"], row["ssr"]) for row in state["refits"] if "ssr" in row}
    for candidate in result.candidates:
        key = (candidate.circuit.to_string(), candidate.result.statistics.ssr)
        if key not in recorded:
            raise RuntimeError(f"arm {arm}: a reported fit bypassed the patch: {key[0]}")
    allowed = {5, 10} if arm == "D" else {5}
    counts = {row["n_restarts"] for row in state["refits"] if "n_restarts" in row}
    if not counts <= allowed:
        raise RuntimeError(f"arm {arm}: unexpected restart counts {sorted(counts)}")


def pipeline_cell(kind: str, source: int | str, seed: int, limit: int) -> dict[str, Any]:
    """Arms A, A' and D of one ``discover`` cell; runs in its own process."""
    module = importlib.import_module("autocircuit.core.discover")
    if getattr(module, "refit", None) is not fit_module.refit:
        raise RuntimeError("discover does not call fit.refit: this core has no arm D to measure")
    reference = None
    if kind == "reference":
        reference = REFERENCES[int(source)]
        data, pool = reference.spectrum(seed), reference.pool
    else:
        dataset = next(d for d in DATASETS if d.id == source)
        data = read(dataset.path, format=dataset.format, **dataset.reader_hints)
        pool = e3.MEASURED_POOL

    real_screen, real_refit = module.screen, module.refit
    warm, warm_circuit = e1.spectrum_of("par5"), e1.truth_cases()["par5"]
    for function in (fit_module.fit, fit_module.refit):
        function(warm_circuit, warm, seed=99)
    real_screen(warm_circuit, warm, seed=99)

    recorded: dict[tuple[Any, ...], tuple[float, BaseException | None, float]] = {}
    state: dict[str, Any] = {}

    def patched_screen(circuit: Any, spectrum: Spectrum, **kwargs: Any) -> float:
        text = circuit if isinstance(circuit, str) else circuit.to_string()
        names = ("weighting", "seed", "popsize", "maxiter", "tol", "abandon_above", "restarts")
        key = (text, *(kwargs.get(name) for name in names))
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

    def patched_refit(circuit: Any, spectrum: Spectrum, **kwargs: Any) -> fit_module.FitResult:
        row: dict[str, Any] = {
            "circuit": circuit if isinstance(circuit, str) else circuit.to_string()
        }
        state["refits"].append(row)
        if state["arm"] == PRIME:
            kwargs["seed"] = kwargs.get("seed", 0) + e3.PRIME_SEED
        function = real_refit if state["arm"] == "D" else fit_module.fit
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
            spread_warning=e3._spread_warns(result),
            n_restarts=result.n_restarts,
        )
        return result

    module.screen, module.refit = patched_screen, patched_refit  # type: ignore[attr-defined]
    arms: dict[str, Any] = {}
    try:
        for arm in ARMS:
            state.update(arm=arm, screens=0, tier1_s=0.0, refits=[])
            result = module.discover(
                data, pool=pool, mode="exhaustive", exhaustive_limit=limit, workers=1, seed=seed
            )
            _check_arm(arm, state, result)
            rec = result.recommended
            out: dict[str, Any] = {
                "tier1_s": state["tier1_s"],
                "tier2_s": sum(row["s"] for row in state["refits"]),
                "n_screens": state["screens"],
                "refits": state["refits"],
                "recommendation": None,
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
            if rec is not None:
                out["recommendation"] = {
                    "circuit": rec.circuit.to_string(),
                    "complexity": rec.complexity,
                    "ssr": rec.result.statistics.ssr,
                    "aicc": rec.aicc,
                }
                out["canonical"] = rec.circuit.canonical_form()
            if reference is not None:
                verdict = _truth_verdict(result, reference)
                truth = next(
                    (
                        c
                        for c in result.candidates
                        if c.circuit.canonical_form() == reference.canonical
                    ),
                    None,
                )
                out.update(
                    reported=verdict.reported,
                    on_front=verdict.on_front,
                    recommended=verdict.is_recommendation,
                    truth_ssr=None if truth is None else truth.result.statistics.ssr,
                )
            arms[arm] = out
    finally:
        module.screen, module.refit = real_screen, real_refit  # type: ignore[attr-defined]
    record: dict[str, Any] = {
        "kind": "v11",
        "cell_kind": kind,
        "source": source,
        "seed": seed,
        "limit": limit,
        "arms": arms,
    }
    if reference is not None:
        record["truth_complexity"] = Circuit.parse(reference.circuit).complexity
        record["truth_ten_restart_ssr"] = fit_module.fit(
            reference.circuit, data, restarts=10, seed=0
        ).statistics.ssr
    return record


# =============================================================================================
# V12: refits on new draws
# =============================================================================================


def new_spectrum(key: str) -> Spectrum:
    """``e1.spectrum_of(key)`` redrawn with noise seed :data:`NOISE_SEED`."""
    if key in e1.LANDSCAPE_REFERENCE_IDS:
        data = REFERENCES[e1.LANDSCAPE_REFERENCE_IDS[key]].spectrum(NOISE_SEED)
    elif key.startswith("LARGE"):
        data = LARGE_REFERENCES[int(key[5:])].spectrum(seed=NOISE_SEED, noise=0.01)
    else:
        truth = e1.speedup_truths.REGISTRY.get(key) or e1.SIX.BY_ID[key]
        data = e1.SIX.spectrum_for(truth, seed=NOISE_SEED)
    old = e1.spectrum_of(key)
    if not np.array_equal(data.f, old.f) or np.allclose(data.z, old.z, rtol=1e-6, atol=0.0):
        raise RuntimeError(f"{key}: not a new noise draw of the same sweep")
    return data


def run_arm(arm: str, circuit: str, data: Spectrum) -> dict[str, Any]:
    """One arm on one topology; an exception is recorded with an infinite cost."""
    function = fit_module.refit if arm == "D" else fit_module.fit
    started = time.perf_counter()
    try:
        result = function(circuit, data, weighting="modulus", restarts=5, seed=SEARCH_SEEDS[arm])
    except Exception as error:
        return {"cost": math.inf, "s": time.perf_counter() - started, "exception": repr(error)}
    seconds = time.perf_counter() - started
    return {
        "cost": float(result.residuals @ result.residuals),
        "s": seconds,
        "seed": SEARCH_SEEDS[arm],
        "n_restarts": result.n_restarts,
        "escalated": arm == "D" and result.n_restarts > 5,
    }


_WARMED = False


def refit_cell(spectrum_id: str, circuit: str, index: int, origin: str) -> dict[str, Any]:
    global _WARMED
    data = new_spectrum(spectrum_id)
    if not _WARMED:  # one warm-up per worker process
        for arm in ARMS:
            run_arm(arm, "R1-p(R2,C1)", data)
        _WARMED = True
    shift = index % len(ARMS)  # rotate so no arm always runs first
    arms = {arm: run_arm(arm, circuit, data) for arm in ARMS[shift:] + ARMS[:shift]}
    return {
        "kind": "v12",
        "spectrum": spectrum_id,
        "circuit": circuit,
        "origin": origin,
        "noise_seed": NOISE_SEED,
        "arms": arms,
    }


def refit_key(spectrum_id: str, circuit: str) -> str:
    return f"v12:{spectrum_id}:{circuit}"


# =============================================================================================
# Analysis
# =============================================================================================


def _view(cell: dict[str, Any], arm: str) -> dict[str, Any]:
    """``cell`` with ``arm`` in the place of V9's arm B, for ``varpro_e4``'s judges."""
    return {**cell, "arms": {"A": cell["arms"]["A"], "B": cell["arms"][arm]}}


def analyze_pipeline(records: dict[str, dict[str, Any]]) -> str:
    print("\n== V11 (discover end to end, fresh draws) ==")
    keys = pipeline_keys()
    cells = {k: records[k] for k, _, _, _ in keys if k in records and "arms" in records[k]}
    missing = sum(k not in records for k, _, _, _ in keys)
    crashed = sum("error" in records.get(k, {}) for k, _, _, _ in keys)
    registered = {"reference": e3.REFERENCE_LIMIT, "measured": e3.MEASURED_LIMIT}
    off_limit = [k for k, r in cells.items() if r["limit"] != registered[r["cell_kind"]]]
    if off_limit:
        print(f"  {len(off_limit)} cells were run at a non-registered exhaustive limit")
    incomplete = e3._incomplete(missing, crashed + len(off_limit))

    lost_reported: list[str] = []
    real: list[str] = []
    excused: list[str] = []
    differs: dict[str, list[str]] = {PRIME: [], "D": []}
    worse = {PRIME: 0, "D": 0}
    totals = {a: [0.0, 0.0] for a in ARMS}
    for key, cell in cells.items():
        arms = cell["arms"]
        print(f"  {key} (limit {cell['limit']})")
        for name in ARMS:
            a = arms[name]
            totals[name][0] += a["tier1_s"]
            totals[name][1] += a["tier2_s"]
            truth = (
                f" reported={a['reported']} on_front={a['on_front']} recommended={a['recommended']}"
                if "reported" in a
                else ""
            )
            rec = a["recommendation"] or {"circuit": None, "ssr": math.nan}
            failed = sum("exception" in row for row in a["refits"])
            print(
                f"    {name:2s} tier1 {a['tier1_s']:7.1f}s tier2 {a['tier2_s']:7.1f}s{truth} "
                f"-> {rec['circuit']} ssr={rec['ssr']:.6g} refits={len(a['refits'])} "
                f"(raised {failed})"
            )
        for name in (PRIME, "D"):
            worse[name] += e4.front_levels(_view(cell, name))[0]
        if cell["cell_kind"] == "measured":
            for name in (PRIME, "D"):
                if arms[name].get("canonical") != arms["A"].get("canonical"):
                    differs[name].append(key)
            continue
        if arms["A"]["reported"] and not arms["D"]["reported"]:
            lost_reported.append(key)
        loss = e4.judge_loss(_view(cell, "D"))
        if loss is not None:
            rec = loss["replacement"] or {"circuit": None, "ssr": math.nan, "complexity": None}
            label = "excused" if loss["excused"] else "REAL"
            print(
                f"    {label} loss of recommended: replacement {rec['circuit']} "
                f"(complexity {rec['complexity']}) ssr={rec['ssr']:.9g}; truth (complexity "
                f"{cell['truth_complexity']}) best known ssr={loss['truth_best_ssr']:.9g}"
            )
            (excused if loss["excused"] else real).append(f"{key} -> {rec['circuit']}")

    unexplained = []
    for key in (k for k in differs["D"] if k not in differs[PRIME]):
        arms = cells[key]["arms"]
        ssr = {
            name: {row["circuit"]: row["ssr"] for row in arms[name]["refits"] if "ssr" in row}
            for name in ("A", "D")
        }
        chosen = (arms["D"]["recommendation"] or {}).get("circuit")
        print(
            f"    extra difference {key}: D's choice {chosen}: "
            f"ssr A={ssr['A'].get(chosen, math.nan):.6g} D={ssr['D'].get(chosen, math.nan):.6g}"
        )
        if not ssr["D"].get(chosen, math.inf) < ssr["A"].get(chosen, math.nan) * (1 - 1e-6):
            unexplained.append(key)

    ratio = totals["D"][1] / totals["A"][1] if totals["A"][1] else math.nan
    clauses = (
        not lost_reported and not real,
        len(differs["D"]) <= len(differs[PRIME]) or not unexplained,
        ratio <= 0.5,
        worse["D"] <= worse[PRIME],
    )
    status = [e3._status(c, incomplete) for c in clauses]
    print(
        f"  (a) no reference cell loses reported {lost_reported}, no real loss of recommended "
        f"{real} (excused: {excused}): {status[0]}"
    )
    print(
        f"  (b) measured cells differing from A: D {len(differs['D'])}, A' {len(differs[PRIME])}; "
        f"extra without a lower D chi2: {unexplained}: {status[1]}"
    )
    for name in ARMS:
        print(f"  summed {name:2s}: tier1 {totals[name][0]:.1f}s tier2 {totals[name][1]:.1f}s")
    print(f"  (c) D tier-2 time / A = {ratio:.2f} <= 0.50: {status[2]}")
    print(f"  (d) front levels D worse {worse['D']} <= A' worse {worse[PRIME]}: {status[3]}")
    overall = e3._status(all(clauses), incomplete)
    print(f"  V11: {overall}")
    return overall


def analyze_refits(records: dict[str, dict[str, Any]]) -> str:
    print("\n== V12 (129 topologies, new draws and seeds, modulus) ==")
    expected = [refit_key(sid, circuit) for sid, circuit, _ in e3.topologies()]
    cells, incomplete = e3._weighting_cells(records, expected)
    overall = e3.analyze_weighting("modulus", cells, incomplete)
    print(f"  V12: {overall}")
    return overall


# =============================================================================================
# Command line
# =============================================================================================


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("equivalence")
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
    sub.add_parser("analyze").add_argument("--out", type=Path, nargs="+", required=True)
    args = parser.parse_args()

    if args.command == "equivalence":
        sys.exit(0 if equivalence() else 1)
    if args.command == "analyze":
        records: dict[str, dict[str, Any]] = {}
        for path in args.out:
            records.update(e1.read_records(path))
        analyze_pipeline(records)
        analyze_refits(records)
        return
    if args.command == "pipeline":
        todo = []
        for key, kind, source, seed in pipeline_keys():
            registered = e3.REFERENCE_LIMIT if kind == "reference" else e3.MEASURED_LIMIT
            limit = args.exhaustive_limit or registered
            if args.only is None or args.only in key:
                todo.append((key, pipeline_cell, (kind, source, seed, limit)))
        e1.write_meta(args.out, "v11", [k for k, _, _, _ in pipeline_keys()])
        e1.run_cells(args.out, todo[: args.limit], args.jobs, fresh_process=True)
        return
    chosen = e3.topologies()
    todo = [
        (refit_key(sid, circuit), refit_cell, (sid, circuit, i, origin))
        for i, (sid, circuit, origin) in enumerate(chosen)
    ]
    e1.write_meta(args.out, "v12", [cell[0] for cell in todo])
    e1.run_cells(args.out, todo[: args.limit], args.jobs)


if __name__ == "__main__":
    main()
