"""Experiment E6 of ``docs/VARPRO_PLAN.md`` section 13: restarts that agree and are wrong.

``run`` fits each truth's own topology with the shipped ``fit()`` and compares the cost with the
cost at the generating values (R1, R3); ``width`` measures how far one inductance can be moved
before the polish no longer returns to the truth (R2); ``analyze`` prints the registered readings.

    python benchmarks/speedup/agreement_e6.py run --out e6.jsonl
    python benchmarks/speedup/agreement_e6.py width
    python benchmarks/speedup/agreement_e6.py analyze --out e6.jsonl
"""

from __future__ import annotations

import os

os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"

import argparse
import sys
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.append(str(_HERE))

import numpy as np  # noqa: E402
import varpro_e1 as e1  # noqa: E402
import varpro_fit  # noqa: E402
from discovery_v2 import LARGE_REFERENCES  # noqa: E402
from scipy.stats import spearmanr  # noqa: E402

from autocircuit.core import fit as fit_module  # noqa: E402
from autocircuit.core.circuit import Circuit  # noqa: E402
from autocircuit.core.discover import RUNS_Z_LIMIT  # noqa: E402
from autocircuit.core.noise import estimate_sigma  # noqa: E402
from autocircuit.core.spectrum import Spectrum  # noqa: E402
from autocircuit.core.validate import _runs_z  # noqa: E402

SEEDS = range(200, 220)
WRONG = 2.0
CHI2_LIMIT = 4.0
TANKS = ("srf2", "srf2_close", "srf3", "srf3_close")


def truth_of(key: str) -> tuple[str, dict[str, float]]:
    if key.startswith("LARGE"):
        reference = LARGE_REFERENCES[int(key[5:])]
        return reference.circuit, dict(reference.params)
    truth = e1.speedup_truths.REGISTRY.get(key) or e1.SIX.BY_ID[key]
    return truth.circuit, dict(truth.params)


def spectrum(key: str, seed: int) -> Spectrum:
    if key.startswith("LARGE"):
        return LARGE_REFERENCES[int(key[5:])].spectrum(seed=seed, noise=0.01)
    truth = e1.speedup_truths.REGISTRY.get(key) or e1.SIX.BY_ID[key]
    return e1.SIX.spectrum_for(truth, seed=seed)


def problem_for(circuit: str, data: Spectrum) -> fit_module._Problem:
    return fit_module._Problem(Circuit.parse(circuit), data, "modulus", None, {}, None, 3.0, None)


def true_x(problem: fit_module._Problem, values: dict[str, float]) -> np.ndarray:
    return problem.to_x(problem.circuit.values_array(values))


def cell(key: str, seed: int) -> dict[str, Any]:
    circuit, values = truth_of(key)
    data = spectrum(key, seed)
    run = varpro_fit.run_restarts(
        circuit,
        data,
        eliminated=False,
        weighting="modulus",
        restarts=5,
        seed=seed,
        budget=varpro_fit.PUBLISH_STAGE,  # fit()'s own defaults
    )
    result, problem = run.result, run.problem
    sigma = np.asarray(estimate_sigma(data), dtype=np.float64)
    diff = result.z_model - data.z
    half = data.f.size
    dof = 2 * data.f.size - problem.circuit.n_params
    return {
        "kind": "e6",
        "truth": key,
        "seed": seed,
        "cost": float(result.residuals @ result.residuals),
        "truth_cost": float(problem.cost(true_x(problem, values))),
        "restart_costs": [float(problem.cost(x)) for x in run.xs],
        "runs_z": min(_runs_z(result.residuals[:half]), _runs_z(result.residuals[half:])),
        "chi2_noise": float(np.sum((diff.real / sigma) ** 2 + (diff.imag / sigma) ** 2) / dof),
        "warnings": list(result.statistics.warnings),
        "spread": max(result.restart_spread.values(), default=0.0),
    }


def analyze(records: dict[str, dict[str, Any]]) -> None:
    rows = [r for r in records.values() if r.get("kind") == "e6"]
    expected = len(e1.truth_cases()) * len(SEEDS)
    print(f"{len(rows)} of {expected} cells" + ("" if len(rows) == expected else "  INCOMPLETE"))
    for r in rows:
        best = min(r["restart_costs"])
        r["wrong"] = r["cost"] > WRONG * r["truth_cost"]
        r["agreed"] = sum(c <= 1.01 * best for c in r["restart_costs"]) >= 2
        r["hits"] = sum(c <= WRONG * r["truth_cost"] for c in r["restart_costs"])
    print("\nR1  truth        wrong  agreed&wrong  restarts reaching the truth (of 100)")
    for key, circuit in e1.truth_cases().items():
        group = [r for r in rows if r["truth"] == key]
        print(
            f"    {key:11s} {sum(r['wrong'] for r in group):3d}/{len(group)} "
            f"{sum(r['wrong'] and r['agreed'] for r in group):6d}      "
            f"{sum(r['hits'] for r in group):4d}   {circuit}"
        )
    for label, has in (("with L", True), ("without L", False)):
        group = [r for r in rows if ("L" in truth_of(r["truth"])[0]) == has]
        both = sum(r["wrong"] and r["agreed"] for r in group)
        print(f"    {label}: wrong {sum(r['wrong'] for r in group)}, agreed and wrong {both}, "
              f"of {len(group)}")  # fmt: skip

    positives = [r for r in rows if r["wrong"] and r["agreed"]]
    correct = [r for r in rows if not r["wrong"]]
    print(f"\nR3  positives {len(positives)}, correct fits {len(correct)}")
    detectors = {
        f"runs z < {RUNS_Z_LIMIT:g}": lambda r: r["runs_z"] < RUNS_Z_LIMIT,
        f"chi2 against the noise estimate > {CHI2_LIMIT:g}": lambda r: r["chi2_noise"] > CHI2_LIMIT,
        "(for reference) any shipped warning": lambda r: bool(r["warnings"]) or r["spread"] > 0.05,
    }
    for name, fires in detectors.items():
        caught = sum(map(fires, positives)) / max(len(positives), 1)
        false = sum(map(fires, correct)) / max(len(correct), 1)
        verdict = "no verdict (<10 positives)"
        if len(positives) >= 10:
            verdict = "worth proposing" if caught >= 0.8 and false <= 0.05 else "not good enough"
        print(f"    {name}: catches {caught:.0%}, false alarms {false:.1%}: {verdict}")


def width() -> None:
    """R2: noise-free, one inductance moved, everything else at the truth."""
    from scipy.optimize import least_squares

    factors = np.logspace(0.002, 1.5, 60)  # shift factor 1.005 to 32, in 6% steps
    print("R2  tank             Q      largest shift factor that still returns (min of up, down)")
    qs, widths = [], []
    for key in TANKS:
        circuit, values = truth_of(key)
        noisy = spectrum(key, 0)
        z = Circuit.parse(circuit).impedance(
            noisy.omega, Circuit.parse(circuit).values_array(values)
        )
        problem = problem_for(circuit, Spectrum(noisy.f, z))
        x0 = true_x(problem, values)
        for name in sorted(n for n in values if n.startswith("L")):
            k = name[1]
            q = np.sqrt(values[name] / values[f"C{k}.C"]) / values[f"R{k}.R"]
            index = problem.circuit.param_names.index(name)
            reach = []
            for sign in (1.0, -1.0):
                last = 1.0
                for factor in factors:
                    x = x0.copy()
                    x[index] += sign * np.log10(factor)
                    s = least_squares(
                        problem.residuals, x, bounds=(problem.lower_x, problem.upper_x),
                        xtol=1e-12, ftol=1e-12, gtol=1e-10, max_nfev=2000,
                    )  # fmt: skip
                    if float(s.fun @ s.fun) > 1e-6:
                        break
                    last = factor
                reach.append(last)
            qs.append(q)
            widths.append(min(reach))
            print(f"    {key:11s} {name} {q:8.2f}   {min(reach):.3f}  (up {reach[0]:.3f}, "
                  f"down {reach[1]:.3f})", flush=True)  # fmt: skip
    rho = float(spearmanr(qs, widths).statistic)
    print(f"    Spearman rho {rho:.2f}: hypothesis {'holds' if rho <= -0.7 else 'does not hold'}")


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--jobs", type=int, default=6)
    run.add_argument("--limit", type=int, default=None)
    sub.add_parser("width")
    sub.add_parser("analyze").add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "width":
        width()
    elif args.command == "analyze":
        analyze(e1.read_records(args.out))
    else:
        todo = [(f"e6:{k}:{s}", cell, (k, s)) for s in SEEDS for k in e1.truth_cases()]
        e1.write_meta(args.out, "e6", [t[0] for t in todo])
        e1.run_cells(args.out, todo[: args.limit], args.jobs)


if __name__ == "__main__":
    main()
