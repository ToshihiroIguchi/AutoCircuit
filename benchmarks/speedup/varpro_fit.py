"""Arm D of ``docs/VARPRO_PLAN.md`` as a function returning a real :class:`fit.FitResult`.

This module also runs under Pyodide (gate V8), so it imports only :mod:`varpro`, numpy and
``autocircuit``: no multiprocessing and no benchmark data modules.

It drives the shipped :func:`fit.fit` with ``fit._global_stage`` temporarily replaced, so values,
statistics and warnings are the production code's. ``autocircuit.core`` is not modified on disk.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any

import numpy as np
import varpro
from numpy.typing import NDArray

from autocircuit.core import fit as fit_module
from autocircuit.core.circuit import Circuit
from autocircuit.core.spectrum import Spectrum
from autocircuit.core.weighting import Weighting

SCREEN_STAGE: dict[str, Any] = {"popsize": 8, "maxiter": 40, "tol": 1e-4}
PUBLISH_STAGE: dict[str, Any] = {"popsize": 20, "maxiter": 400, "tol": 1e-8}

#: A restart within this factor of the best agrees with it (same rule as ``varpro_e2``).
HIT_FACTOR = 1.01


@dataclass
class Run:
    """One :func:`fit.fit` call together with its per-restart solution vectors."""

    result: fit_module.FitResult
    problem: fit_module._Problem
    xs: list[NDArray[np.float64]]


def needs_escalation(costs: list[float]) -> bool:
    """True unless at least two restarts land within 1% of the best.

    A copy of ``varpro_e2.needs_escalation``, which cannot be imported under Pyodide; a test
    holds the two together.
    """
    best = min(costs)
    return sum(c <= HIT_FACTOR * best for c in costs) < 2 or not math.isfinite(best)


def _eliminated_stage(
    problem: fit_module._Problem,
    *,
    seed: int,
    popsize: int,
    maxiter: int,
    tol: float,
    workers: int = 1,
    time_limit: float | None = None,
    x0: NDArray[np.float64] | None = None,
) -> NDArray[np.float64]:
    return varpro.eliminated_global_stage(
        problem, seed=seed, popsize=popsize, maxiter=maxiter, tol=tol
    )


@contextmanager
def _patched(eliminated: bool, seen: list[Any]) -> Iterator[None]:
    """Capture what ``fit`` hands to ``_restart_spread``; optionally swap the global stage."""
    stage = fit_module._global_stage
    spread = fit_module._restart_spread

    def capture(problem: Any, xs: list[Any], best_cost: float) -> dict[str, float]:
        seen.append((problem, list(xs)))
        return spread(problem, xs, best_cost)

    fit_module._restart_spread = capture
    if eliminated:
        fit_module._global_stage = _eliminated_stage
    try:
        yield
    finally:
        fit_module._global_stage = stage
        fit_module._restart_spread = spread


def run_restarts(
    circuit: Circuit | str,
    spectrum: Spectrum,
    *,
    eliminated: bool,
    weighting: Weighting,
    restarts: int,
    seed: int,
    budget: dict[str, Any],
) -> Run:
    """``fit.fit`` at ``budget`` with a ``PUBLISH_LOCAL`` polish. Exceptions propagate."""
    seen: list[Any] = []
    with _patched(eliminated, seen):
        result = fit_module.fit(
            circuit,
            spectrum,
            weighting=weighting,
            restarts=restarts,
            seed=seed,
            local=fit_module.PUBLISH_LOCAL,
            **budget,
        )
    problem, xs = seen[-1]
    return Run(result, problem, xs)


def pooled_spread(runs: list[Run]) -> tuple[list[float], dict[str, float]]:
    """``(all restart costs, restart spread over all of them)`` by the shipped function."""
    problem = runs[0].problem
    pairs = sorted(((problem.cost(x), x) for run in runs for x in run.xs), key=lambda item: item[0])
    costs = [cost for cost, _ in pairs]
    return costs, fit_module._restart_spread(problem, [x for _, x in pairs], costs[0])


def fit_d(
    circuit: Circuit | str,
    spectrum: Spectrum,
    *,
    weighting: Weighting = "modulus",
    restarts: int = 5,
    seed: int = 0,
) -> fit_module.FitResult:
    """Eliminated restarts at the screening budget, escalating to publication-budget ones.

    Stage 2 (seeds ``seed + restarts`` onwards) runs unless two stage-1 restarts agree. The
    returned result is the better of the two, with ``restart_spread`` over every restart run.
    """
    common: dict[str, Any] = {"eliminated": True, "weighting": weighting, "restarts": restarts}
    first = run_restarts(circuit, spectrum, seed=seed, budget=SCREEN_STAGE, **common)
    if not needs_escalation([first.problem.cost(x) for x in first.xs]):
        return first.result
    second = run_restarts(circuit, spectrum, seed=seed + restarts, budget=PUBLISH_STAGE, **common)
    best = min((first, second), key=lambda run: float(run.result.residuals @ run.result.residuals))
    costs, spread = pooled_spread([first, second])
    return replace(
        best.result,
        restart_spread=spread,
        n_restarts=len(costs),
        message=f"best of {len(costs)} restarts",
        elapsed_s=first.result.elapsed_s + second.result.elapsed_s,
    )
