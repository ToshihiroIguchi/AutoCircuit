"""Experiment E1 of ``docs/VARPRO_PLAN.md``: scale elimination in tier 1.

Arm ``A`` is ``fit.screen`` as shipped, arm ``B`` is ``varpro.eliminated_screen`` (same budget,
abandon rule and polish).

* ``truths`` (V1): 19 truths x ``--seeds`` optimizer seeds.
* ``landscape`` (V2): five spectra x ``--topologies`` random five-element topologies x 3 seeds.
* ``pipeline`` (V3): ``discover(mode="exhaustive")`` with tier 1 swapped, 12 cells.
* ``analyze``: no fitting; prints every pass clause for whatever the ``--out`` file holds.

Results are appended to ``--out`` as JSON lines, one cell per line, and a rerun skips cells that
are already there (cells that crashed are retried). Run from the repository root::

    python benchmarks/speedup/varpro_e1.py truths --out v1.jsonl
    python benchmarks/speedup/varpro_e1.py analyze --out v1.jsonl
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
import traceback
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
for _path in (_HERE.parents[1] / "src", _HERE.parent, _HERE):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import numpy as np  # noqa: E402
import truths as speedup_truths  # noqa: E402
import varpro  # noqa: E402
from discovery_v2 import LARGE_REFERENCES, REFERENCES, _truth_verdict  # noqa: E402
from paired_stats import mcnemar_exact  # noqa: E402

from autocircuit.core.circuit import Circuit  # noqa: E402
from autocircuit.core.enumerate import enumerate_topologies  # noqa: E402
from autocircuit.core.fit import screen  # noqa: E402
from autocircuit.core.spectrum import Spectrum  # noqa: E402

SIX = speedup_truths._six_plus_truths

#: A screen cost within this factor of the best is a hit.
HIT_FACTOR = 1.01

ARMS: dict[str, Callable[..., float]] = {"A": screen, "B": varpro.eliminated_screen}

#: V2's spectra: id -> element pool. ``par6``/``ser6`` share the data of the truths so named.
LANDSCAPE_REFERENCE_IDS = {"cap": 0, "mw2": 1, "randles": 2}
LANDSCAPE_POOLS: dict[str, tuple[str, ...]] = {
    **{key: REFERENCES[i].pool for key, i in LANDSCAPE_REFERENCE_IDS.items()},
    "par6": ("R", "C", "L", "CPE"),
    "ser6": ("R", "C", "L", "CPE"),
}
SAMPLE_SEED = 0
LANDSCAPE_SEEDS = 3


def require_tier2_is_plain_fit(what: str) -> None:
    """Stop an E1-E4 run whose tier 2 would no longer be what its registration says."""
    if hasattr(importlib.import_module("autocircuit.core.discover"), "refit"):
        raise RuntimeError(
            f"{what} was registered with fit() as discover's second tier; this core calls "
            "fit.refit() there (docs/VARPRO_PLAN.md section 11), so it would measure something "
            "else. Run it on a checkout from before that change, or use varpro_e5.py."
        )


# =============================================================================================
# Truths and spectra
# =============================================================================================


def truth_cases() -> dict[str, str]:
    """The 19 truths of V1/V4: id -> circuit (9 six_plus, 7 speedup, 3 LARGE_REFERENCES)."""
    cases = {t.id: t.circuit for t in SIX.TRUTHS}
    cases.update({t.id: t.circuit for t in speedup_truths.REGISTRY.values()})
    cases.update({f"LARGE{i}": r.circuit for i, r in enumerate(LARGE_REFERENCES)})
    return cases


_SPECTRA: dict[str, Spectrum] = {}


def spectrum_of(key: str) -> Spectrum:
    """The 1%-noise spectrum behind a truth id or a V2 spectrum id (seed 0)."""
    if key not in _SPECTRA:
        if key in LANDSCAPE_REFERENCE_IDS:
            data = REFERENCES[LANDSCAPE_REFERENCE_IDS[key]].spectrum(0)
        elif key.startswith("LARGE"):
            data = LARGE_REFERENCES[int(key[5:])].spectrum(seed=0, noise=0.01)
        else:
            truth = speedup_truths.REGISTRY.get(key) or SIX.BY_ID[key]
            data = SIX.spectrum_for(truth)
        _SPECTRA[key] = data
    return _SPECTRA[key]


# =============================================================================================
# Resumable JSONL
# =============================================================================================


def read_records(path: Path) -> dict[str, dict[str, Any]]:
    """Last record per key. A truncated final line (killed run) is ignored."""
    records: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return records
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            print(f"warning: skipping unreadable line in {path}", file=sys.stderr)
            continue
        records[record["key"]] = record
    return records


def append_record(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lead = ""
    if path.exists() and path.stat().st_size:
        with path.open("rb") as stream:
            stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b"\n":  # a previous run was killed mid-write
                lead = "\n"
    with path.open("a", encoding="utf-8") as stream:
        stream.write(lead + json.dumps(record) + "\n")


def run_cells(
    path: Path,
    cells: Iterable[tuple[str, Callable[..., dict[str, Any]], tuple[Any, ...]]],
    jobs: int,
    *,
    fresh_process: bool = False,
) -> None:
    """Run ``(key, function, args)`` cells not yet in ``path``, appending as they finish."""
    done = {
        k for k, r in read_records(path).items() if "error" not in r and r.get("kind") != "meta"
    }
    todo = [cell for cell in cells if cell[0] not in done]
    print(f"{len(todo)} cells to run ({len(done)} records already present) -> {path}", flush=True)
    if not todo:
        return
    started = time.perf_counter()
    options: dict[str, Any] = {"max_tasks_per_child": 1} if fresh_process else {}
    with ProcessPoolExecutor(max_workers=jobs, **options) as executor:
        futures = {executor.submit(fn, *args): key for key, fn, args in cells if key not in done}
        for count, future in enumerate(as_completed(futures), 1):
            key = futures[future]
            try:
                record = {"key": key, **future.result()}
            except Exception as error:  # recorded and flagged, never dropped
                record = {"key": key, "error": "".join(traceback.format_exception(error))}
                print(f"ERROR in cell {key}: {error!r}", file=sys.stderr, flush=True)
            append_record(path, record)
            if count % max(1, len(todo) // 20) == 0 or count == len(todo):
                print(f"  {count}/{len(todo)}  {time.perf_counter() - started:.0f}s", flush=True)


def write_meta(path: Path, kind: str, keys: list[str]) -> None:
    """Record which cells this kind of run is meant to hold, so ``analyze`` can tell."""
    append_record(path, {"key": f"meta:{kind}", "kind": "meta", "of": kind, "keys": keys})


def missing_keys(records: dict[str, dict[str, Any]], kind: str) -> list[str]:
    meta = records.get(f"meta:{kind}")
    expected = [] if meta is None else meta["keys"]
    return [k for k in expected if k not in records or "error" in records[k]]


# =============================================================================================
# Cells
# =============================================================================================

_WARMED = False


def _warm_up() -> None:
    """One call of each arm per worker process, so no measured call pays first-use costs."""
    global _WARMED
    if not _WARMED:
        data = spectrum_of("par5")
        for arm in ARMS.values():
            arm(truth_cases()["par5"], data, seed=99)
        _WARMED = True


def timed_screen(arm: str, circuit: str, data: Spectrum, seed: int) -> dict[str, Any]:
    """One screen: cost and seconds; a fit that raises scores infinity and says why."""
    started = time.perf_counter()
    error = None
    try:
        cost = ARMS[arm](circuit, data, seed=seed)
    except Exception as exc:
        cost, error = math.inf, repr(exc)
    out: dict[str, Any] = {"cost": cost, "s": time.perf_counter() - started}
    if error is not None:
        out["exception"] = error
    return out


def truths_cell(truth_id: str, circuit: str, seed: int) -> dict[str, Any]:
    _warm_up()
    data = spectrum_of(truth_id)
    order = ("A", "B") if seed % 2 == 0 else ("B", "A")
    results = {arm: timed_screen(arm, circuit, data, seed) for arm in order}
    return {"kind": "truths", "truth": truth_id, "circuit": circuit, "seed": seed, **results}


def landscape_cell(spectrum_id: str, circuit: str, index: int) -> dict[str, Any]:
    _warm_up()
    data = spectrum_of(spectrum_id)
    order = ("A", "B") if index % 2 == 0 else ("B", "A")
    results: dict[str, list[dict[str, Any]]] = {"A": [], "B": []}
    for seed in range(LANDSCAPE_SEEDS):
        for arm in order:
            results[arm].append(timed_screen(arm, circuit, data, seed))
    parsed = Circuit.parse(circuit)
    return {
        "kind": "landscape",
        "spectrum": spectrum_id,
        "circuit": circuit,
        "index": index,
        "n_params": parsed.n_params,
        **results,
    }


def landscape_sample(n: int) -> list[tuple[str, str, int]]:
    """``(spectrum id, circuit, index)``; a smaller ``n`` is a prefix of a larger one."""
    rng = np.random.default_rng(SAMPLE_SEED)
    out: list[tuple[str, str, int]] = []
    texts: dict[tuple[str, ...], list[str]] = {}
    for spectrum_id, pool in LANDSCAPE_POOLS.items():
        if pool not in texts:
            texts[pool] = [Circuit(node).to_string() for node in enumerate_topologies(pool, 5)]
        chosen = rng.permutation(len(texts[pool]))[:n]
        out.extend((spectrum_id, texts[pool][int(i)], k) for k, i in enumerate(chosen))
    return out


def pipeline_cell(reference_index: int, seed: int, arm: str, limit: int) -> dict[str, Any]:
    """One ``discover`` run; runs in its own process so the patch cannot leak between cells."""
    require_tier2_is_plain_fit("V3 (varpro_e1.py pipeline)")
    discover_module = importlib.import_module("autocircuit.core.discover")
    calls = [0]
    if arm == "B":

        def patched(*args: Any, **kwargs: Any) -> float:
            calls[0] += 1
            return varpro.eliminated_screen(*args, **kwargs)

        discover_module.screen = patched  # type: ignore[attr-defined]
    reference = REFERENCES[reference_index]
    data = reference.spectrum(seed)
    started = time.perf_counter()
    result = discover_module.discover(
        data,
        pool=reference.pool,
        mode="exhaustive",
        exhaustive_limit=limit,
        workers=1,
        seed=seed,
    )
    elapsed = time.perf_counter() - started
    if arm == "B" and calls[0] == 0:
        raise RuntimeError("the screen patch never took effect")
    verdict = _truth_verdict(result, reference)
    return {
        "kind": "pipeline",
        "reference": reference.label,
        "ref_index": reference_index,
        "seed": seed,
        "arm": arm,
        "limit": limit,
        "reported": verdict.reported,
        "on_front": verdict.on_front,
        "recommended": verdict.is_recommendation,
        "recommendation": verdict.recommendation,
        "elapsed_s": elapsed,
        "n_evaluated": result.n_evaluated,
        "patched_screen_calls": calls[0],
    }


# =============================================================================================
# Analysis
# =============================================================================================


def holm(p_values: list[float]) -> list[float]:
    """Holm step-down adjusted p-values, in the input order."""
    order = sorted(range(len(p_values)), key=lambda i: p_values[i])
    adjusted = [0.0] * len(p_values)
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (len(p_values) - rank) * p_values[i]))
        adjusted[i] = running
    return adjusted


def verdict(passed: bool) -> str:
    return "PASS" if passed else "FAIL"


def discordant(pairs: list[tuple[bool, bool]]) -> tuple[int, int, float]:
    """``(A only, B only, exact McNemar p)`` from ``(hit_A, hit_B)`` pairs."""
    # Plain ints: numpy counts would overflow int64 in mcnemar_exact's 2**n beyond 62 pairs.
    a_only = int(sum(a and not b for a, b in pairs))
    b_only = int(sum(b and not a for a, b in pairs))
    return a_only, b_only, mcnemar_exact(a_only, b_only)


def flag_problems(records: dict[str, dict[str, Any]], kind: str) -> None:
    """Print crashed cells, raised fits, non-finite or penalty costs, and missing cells."""
    errors = [k for k, r in records.items() if "error" in r]
    raised = infinite = 0
    for record in records.values():
        if record.get("kind") != kind:
            continue
        for arm in ("A", "B"):
            results = record.get(arm)
            for result in results if isinstance(results, list) else [results]:
                if result is None:
                    continue
                raised += "exception" in result
                infinite += not result["cost"] < varpro.PENALTY
    missing = missing_keys(records, kind)
    print(
        f"  flags: {len(errors)} crashed cells, {raised} fits raised, "
        f"{infinite} non-finite/penalty costs, {len(missing)} expected cells missing"
    )
    if missing:
        print("  *** INCOMPLETE: verdicts below are not the pre-registered ones ***")


def analyze_truths(records: dict[str, dict[str, Any]]) -> None:
    cells = [r for r in records.values() if r.get("kind") == "truths"]
    print("\n== V1 (truths) ==")
    flag_problems(records, "truths")
    names = sorted({r["truth"] for r in cells})
    rows, pooled = [], []
    for name in names:
        mine = [r for r in cells if r["truth"] == name]
        best = min(min(r["A"]["cost"], r["B"]["cost"]) for r in mine)
        pairs = [
            (r["A"]["cost"] <= HIT_FACTOR * best, r["B"]["cost"] <= HIT_FACTOR * best) for r in mine
        ]
        pooled.extend(pairs)
        a_only, b_only, p = discordant(pairs)
        rows.append(
            (
                name,
                len(mine),
                sum(a for a, _ in pairs),
                sum(b for _, b in pairs),
                a_only,
                b_only,
                p,
                best,
                sum(r["A"]["s"] for r in mine),
                sum(r["B"]["s"] for r in mine),
            )
        )
    adjusted = holm([row[6] for row in rows])
    losers = []
    print(
        f"  {'truth':11s} {'n':>4s} {'hitA':>5s} {'hitB':>5s} {'A only':>6s} {'B only':>6s} "
        f"{'p':>9s} {'Holm':>9s} {'time B/A':>8s}  best"
    )
    for row, adj in zip(rows, adjusted, strict=True):
        name, n, ha, hb, a_only, b_only, p, best, ta, tb = row
        lost = a_only > b_only and adj < 0.05
        losers += [name] if lost else []
        print(
            f"  {name:11s} {n:4d} {ha:5d} {hb:5d} {a_only:6d} {b_only:6d} {p:9.2g} {adj:9.2g} "
            f"{tb / ta:8.2f}  {best:.6g}{'  <- favours A' if lost else ''}"
        )
    if not rows:
        return
    a_only, b_only, p = discordant(pooled)
    pooled_ok = b_only > a_only and p < 0.01
    print(
        f"  pooled: {len(pooled)} pairs, hit A {sum(a for a, _ in pooled)}, "
        f"hit B {sum(b for _, b in pooled)}, A only {a_only}, B only {b_only}, p={p:.3g}"
    )
    print(f"  time B/A overall {sum(r[9] for r in rows) / sum(r[8] for r in rows):.2f}")
    print(f"  clause 1 (pooled favours B, p<0.01): {verdict(pooled_ok)}")
    print(
        f"  clause 2 (no truth favours A at Holm p<0.05 over {len(rows)}): "
        f"{verdict(not losers)} {losers}"
    )
    print(f"  V1: {verdict(pooled_ok and not losers)}")


def analyze_landscape(records: dict[str, dict[str, Any]]) -> None:
    cells = [r for r in records.values() if r.get("kind") == "landscape"]
    print("\n== V2 (landscape) ==")
    flag_problems(records, "landscape")
    rows, pooled = [], []
    total_a = total_b = 0.0
    for spectrum_id in LANDSCAPE_POOLS:
        mine = [r for r in cells if r["spectrum"] == spectrum_id]
        if not mine:
            continue
        best = np.array([min(x["cost"] for arm in ("A", "B") for x in r[arm]) for r in mine])
        finite = best[best < varpro.PENALTY]
        cut = float(np.quantile(finite, 0.25)) if finite.size else -math.inf
        quartile = [(r, b) for r, b in zip(mine, best, strict=True) if b <= cut]
        pairs = [
            (r["A"][0]["cost"] <= HIT_FACTOR * b, r["B"][0]["cost"] <= HIT_FACTOR * b)
            for r, b in quartile
        ]
        pooled.extend(pairs)
        ta = sum(x["s"] for r in mine for x in r["A"])
        tb = sum(x["s"] for r in mine for x in r["B"])
        total_a += ta
        total_b += tb
        all_a = np.mean(
            [r["A"][0]["cost"] <= HIT_FACTOR * b for r, b in zip(mine, best, strict=True)]
        )
        all_b = np.mean(
            [r["B"][0]["cost"] <= HIT_FACTOR * b for r, b in zip(mine, best, strict=True)]
        )
        a_only, b_only, p = discordant(pairs)
        rows.append(
            (
                spectrum_id,
                len(mine),
                len(quartile),
                sum(a for a, _ in pairs),
                sum(b for _, b in pairs),
                a_only,
                b_only,
                p,
                ta,
                tb,
                all_a,
                all_b,
            )
        )
    if not rows:
        return
    adjusted = holm([row[7] for row in rows])
    losers = []
    print(
        f"  {'spectrum':9s} {'n':>4s} {'quart':>5s} {'hitA':>5s} {'hitB':>5s} {'A only':>6s} "
        f"{'B only':>6s} {'p':>9s} {'Holm':>9s} {'tA s':>7s} {'tB s':>7s}  all-n hit A/B"
    )
    for row, adj in zip(rows, adjusted, strict=True):
        name, n, q, ha, hb, a_only, b_only, p, ta, tb, all_a, all_b = row
        lost = a_only > b_only and adj < 0.05
        losers += [name] if lost else []
        print(
            f"  {name:9s} {n:4d} {q:5d} {ha:5d} {hb:5d} {a_only:6d} {b_only:6d} {p:9.2g} "
            f"{adj:9.2g} {ta:7.1f} {tb:7.1f}  {all_a:.0%}/{all_b:.0%}"
            f"{'  <- favours A' if lost else ''}"
        )
    a_only, b_only, p = discordant(pooled)
    pooled_ok = b_only > a_only and p < 0.01
    time_ok = total_b <= total_a
    print(
        f"  pooled best quartile: {len(pooled)} pairs, A only {a_only}, B only {b_only}, p={p:.3g}"
    )
    print(f"  clause 1 (B hits more on the best quartile, p<0.01): {verdict(pooled_ok)}")
    print(
        f"  clause 2 (loses on no spectrum, Holm over {len(rows)}): {verdict(not losers)} {losers}"
    )
    print(
        f"  clause 3 (wall-clock B <= A): {total_b:.1f}s vs {total_a:.1f}s "
        f"(ratio {total_b / total_a:.2f}): {verdict(time_ok)}"
    )
    print(f"  V2: {verdict(pooled_ok and not losers and time_ok)}")


def analyze_pipeline(records: dict[str, dict[str, Any]]) -> None:
    cells = {
        (r["ref_index"], r["seed"], r["arm"]): r
        for r in records.values()
        if r.get("kind") == "pipeline"
    }
    print("\n== V3 (pipeline) ==")
    errors = [k for k, r in records.items() if "error" in r]
    missing = missing_keys(records, "pipeline")
    print(f"  flags: {len(errors)} crashed cells, {len(missing)} expected cells missing")
    lost_reported, lost_recommended, compared = [], [], 0
    for key in sorted(cells):
        r = cells[key]
        print(
            f"  ref{r['ref_index']} seed{r['seed']} {r['arm']} limit={r['limit']}: "
            f"reported={r['reported']} on_front={r['on_front']} "
            f"recommended={r['recommended']} elapsed={r['elapsed_s']:.0f}s "
            f"-> {r['recommendation']}"
        )
    for (ref, seed, arm), a in cells.items():
        b = cells.get((ref, seed, "B"))
        if arm != "A" or b is None:
            continue
        compared += 1
        if a["reported"] and not b["reported"]:
            lost_reported.append((ref, seed))
        if a["recommended"] and not b["recommended"]:
            lost_recommended.append((ref, seed))
    total_a = sum(r["elapsed_s"] for k, r in cells.items() if k[2] == "A")
    total_b = sum(r["elapsed_s"] for k, r in cells.items() if k[2] == "B")
    if total_a:
        print(f"  elapsed B/A {total_b / total_a:.2f}")
    print(
        f"  clause 1 (reported stays wherever A has it): {verdict(not lost_reported)} "
        f"{lost_reported}"
    )
    print(
        f"  clause 2 (no cell loses recommended): {verdict(not lost_recommended)} "
        f"{lost_recommended}"
    )
    complete = not missing and compared > 0
    print(
        f"  V3 ({compared} A/B pairs{'' if complete else ', INCOMPLETE'}): "
        f"{verdict(not lost_reported and not lost_recommended)}"
    )


# =============================================================================================
# Command line
# =============================================================================================


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("truths", "landscape", "pipeline", "analyze"):
        p = sub.add_parser(name)
        p.add_argument("--out", type=Path, required=True, help="JSON-lines results file")
        if name != "analyze":
            p.add_argument("--jobs", type=int, default=6)
        if name == "truths":
            p.add_argument("--seeds", type=int, default=120)
            p.add_argument("--truths", nargs="*", help="subset of truth ids")
        if name == "landscape":
            p.add_argument("--topologies", type=int, default=400)
            p.add_argument("--spectra", nargs="*", choices=list(LANDSCAPE_POOLS))
        if name == "pipeline":
            p.add_argument("--seeds", type=int, default=2)
            p.add_argument("--limit", type=int, default=5, help="exhaustive_limit")
            p.add_argument("--references", type=int, nargs="*", choices=(0, 1, 2))
    args = parser.parse_args()

    if args.command == "truths":
        cases = truth_cases()
        names = args.truths or list(cases)
        # longest circuits first keeps the pool busy at the end of the run
        names = sorted(names, key=lambda n: -Circuit.parse(cases[n]).n_params)
        cells = [
            (f"truths:{n}:{s}", truths_cell, (n, cases[n], s))
            for n in names
            for s in range(args.seeds)
        ]
        write_meta(args.out, "truths", [c[0] for c in cells])
        run_cells(args.out, cells, args.jobs)
    elif args.command == "landscape":
        sample = landscape_sample(args.topologies)
        if args.spectra:
            sample = [s for s in sample if s[0] in args.spectra]
        sample.sort(key=lambda s: -Circuit.parse(s[1]).n_params)
        cells = [(f"landscape:{sid}:{c}", landscape_cell, (sid, c, k)) for sid, c, k in sample]
        write_meta(args.out, "landscape", [c[0] for c in cells])
        run_cells(args.out, cells, args.jobs)
    elif args.command == "pipeline":
        require_tier2_is_plain_fit("V3 (varpro_e1.py pipeline)")
        indices = args.references if args.references is not None else [0, 1, 2]
        cells = [
            (f"pipeline:{i}:{s}:{arm}:{args.limit}", pipeline_cell, (i, s, arm, args.limit))
            for i in indices  # reference 0 (widest pool) is the slowest, so it goes first
            for s in range(args.seeds)
            for arm in ("A", "B")
        ]
        write_meta(args.out, "pipeline", [c[0] for c in cells])
        run_cells(args.out, cells, args.jobs, fresh_process=True)
    else:
        records = read_records(args.out)
        kinds = {r.get("of") or r.get("kind") for r in records.values()}
        if "truths" in kinds:
            analyze_truths(records)
        if "landscape" in kinds:
            analyze_landscape(records)
        if "pipeline" in kinds:
            analyze_pipeline(records)


if __name__ == "__main__":
    main()
