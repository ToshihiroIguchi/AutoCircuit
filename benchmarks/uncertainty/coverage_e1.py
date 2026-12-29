"""Gate E1 (docs/IMPACT_PLAN.md section 7): coverage of the linearised 95% interval.

``Statistics.stderr`` comes from a linearised covariance at the fitted optimum, scaled by
``chi2_reduced`` (``core/stats.py``). Two quantities the report hands to a non-expert are built
on it directly: ``n_unresolved`` (which decides ``DiscoveryResult.recommended``) and ``tau`` with
its ``sigma_tau`` (``core/interpret.py``'s headline). Whether that interval actually behaves like
a 95% interval has never been measured in this repository -- this script measures it.

Method, matching the gate as IMPACT_PLAN section 7 states it: for each reference/truth, draw many
independent noisy spectra from the *true* circuit and *true* parameters, fit the true topology to
each draw with the production defaults (``fit()``'s own ``restarts=5, popsize=20``, ``weighting=
"modulus"``), and check whether the true parameter value falls inside
``fitted +/- 1.96 * stderr`` for every parameter. The true values are canonicalised the same way
``fit()`` canonicalises its own output (``Circuit.canonicalize_values``), because several of these
truths have a branch-permutation symmetry (``p(R1,C1)-p(R2,C2)-p(R3,C3)`` most obviously) and a
name-by-name comparison without that step would misattribute an artefact of which branch got which
label as a coverage failure.

Decision rule, pre-registered (IMPACT_PLAN section 7, gate E1): if every parameter's coverage over
the draws falls in [90%, 98%], this item ships nothing but the measurement recorded in that
document. Where a parameter's coverage falls outside that band, gate E2 asks whether a profile
interval does better on the same draws -- not attempted by this script.

Usage::

    $env:PYTHONPATH = "C:\\Users\\toshi\\python\\AutoCircuit\\src"
    python benchmarks/uncertainty/coverage_e1.py --draws 200 --out coverage_e1.json
    python benchmarks/uncertainty/coverage_e1.py --draws 5 --cases par6 --out pilot.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_BENCH_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_BENCH_DIR))

from discovery_v2 import REFERENCES  # noqa: E402
from six_plus.truths import TRUTHS  # noqa: E402

from autocircuit.core.circuit import Circuit  # noqa: E402
from autocircuit.core.fit import fit  # noqa: E402
from autocircuit.core.simulate import log_frequencies, simulate  # noqa: E402

#: The two-sided 95% normal quantile. ``Statistics.stderr`` is a delta-method standard error, so
#: this is the same "+/- 1.96 sigma" a reader forms from the number the CLI and the browser print.
Z95 = 1.959963984540054

#: The six six-plus truths named in IMPACT_PLAN section 7 -- the 6- and 7-element shapes, not the
#: three *5 negative controls, which ``docs/TOPOLOGY_6PLUS_PLAN.md`` section 4.7 uses for a
#: different purpose (catching a method that always grows past the truth's own size).
SIX_PLUS_NAMES = frozenset({"par6", "ser6", "mix6", "par7", "ser7", "mix7"})


@dataclass(frozen=True)
class Case:
    name: str
    circuit: str
    params: dict[str, float]
    f_min: float
    f_max: float
    points_per_decade: int
    noise: float


def build_cases() -> list[Case]:
    out = [
        Case(ref.label, ref.circuit, ref.params, ref.f_min, ref.f_max, 10, ref.noise)
        for ref in REFERENCES
    ]
    out += [
        Case(t.id, t.circuit, t.params, t.f_min, t.f_max, t.points_per_decade, 0.01)
        for t in TRUTHS
        if t.id in SIX_PLUS_NAMES
    ]
    return out


def _one_draw(case: Case, draw: int) -> dict[str, Any]:
    circuit = Circuit.parse(case.circuit)
    freqs = log_frequencies(case.f_min, case.f_max, case.points_per_decade)
    spectrum = simulate(case.circuit, freqs, case.params, noise=case.noise, seed=draw)
    true_values = circuit.canonicalize_values(circuit.values_array(case.params))
    started = time.perf_counter()
    result = fit(circuit, spectrum, weighting="modulus", seed=0)
    elapsed = time.perf_counter() - started
    fitted = result.values
    stderr = result.statistics.stderr
    lo = fitted - Z95 * stderr
    hi = fitted + Z95 * stderr
    covered = (true_values >= lo) & (true_values <= hi)
    return {
        "case": case.name,
        "draw": draw,
        "param_names": list(circuit.param_names),
        "true": true_values.tolist(),
        "fitted": fitted.tolist(),
        "stderr": stderr.tolist(),
        "covered": covered.tolist(),
        "chi2_reduced": result.statistics.chi2_reduced,
        "fit_seconds": elapsed,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--draws", type=int, default=200)
    parser.add_argument("--cases", nargs="*", default=None, help="subset of case names")
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    cases = build_cases()
    if args.cases:
        wanted = set(args.cases)
        cases = [c for c in cases if c.name in wanted]
        missing = wanted - {c.name for c in cases}
        if missing:
            raise SystemExit(f"unknown case name(s): {sorted(missing)}")

    tasks = [(c, d) for c in cases for d in range(args.draws)]
    print(
        f"{len(cases)} cases x {args.draws} draws = {len(tasks)} fits, {args.workers} workers",
        flush=True,
    )

    results: list[dict[str, Any]] = []
    started = time.perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(_one_draw, c, d): (c.name, d) for c, d in tasks}
        for done, future in enumerate(as_completed(futures), start=1):
            case_name, draw = futures[future]
            try:
                results.append(future.result())
            except Exception as exc:  # noqa: BLE001 - record and keep going
                results.append({"case": case_name, "draw": draw, "error": str(exc)})
            if done % 10 == 0 or done == len(tasks):
                elapsed = time.perf_counter() - started
                rate = done / elapsed if elapsed > 0 else 0.0
                remaining = (len(tasks) - done) / rate if rate > 0 else float("inf")
                print(
                    f"{done}/{len(tasks)} done, {elapsed:.1f}s elapsed, "
                    f"~{remaining:.1f}s remaining",
                    flush=True,
                )

    args.out.write_text(json.dumps(results))
    print(f"wrote {len(results)} records to {args.out}", flush=True)


if __name__ == "__main__":
    main()
