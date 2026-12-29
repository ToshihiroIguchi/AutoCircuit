"""Scale elimination (variable projection) for the global stage; see ``docs/VARPRO_PLAN.md``.

Impedance is homogeneous: multiplying every R, L, A, ... of a subtree by ``s`` and dividing every
C, Q by ``s`` multiplies its impedance by ``s`` and leaves every time constant alone. So every
child of the root carries exactly one linear parameter, its impedance scale:

* series root: ``Z = sum_k c_k * phi_k`` -- linear in ``c_k >= 0``;
* parallel root: ``Y = sum_k c_k * psi_k`` -- linear in ``c_k >= 0``, solved on the admittance with
  weights ``w * |Z_data|^2`` and then **scored on the true Z cost**.

One *gauge* leaf per root child (its first leaf) has its magnitude parameter pinned at the centre
of its box, differential evolution searches the remaining parameters, the ``c_k`` come from a
batched active-set non-negative least squares over the population, and the result is mapped back
to natural parameters and polished by the ordinary trust-region fit in the full space.

This module is a measurement instrument. ``autocircuit.core`` is not modified by it.

Convention relied on: the **first parameter of every element is its magnitude parameter**, and
``C`` and ``CPE`` are the two whose magnitude scales inversely (:data:`INVERSE_CODES`). Both are
verified numerically by ``python benchmarks/speedup/varpro.py --check``.
"""

from __future__ import annotations

import os
import sys

if __name__ == "__main__":  # must precede the numpy import
    for _name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[_name] = "1"

import argparse
import math
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from scipy.optimize import least_squares, nnls

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from autocircuit.core import elements  # noqa: E402
from autocircuit.core import fit as fit_module  # noqa: E402
from autocircuit.core.circuit import (  # noqa: E402
    Circuit,
    ElementNode,
    Node,
    Parallel,
    _evaluate,
)
from autocircuit.core.de import de_best1bin  # noqa: E402
from autocircuit.core.elements import BoundsContext  # noqa: E402
from autocircuit.core.spectrum import Spectrum  # noqa: E402
from autocircuit.core.weighting import Weighting  # noqa: E402

Float = NDArray[np.float64]

#: Elements whose magnitude parameter divides (rather than multiplies) the impedance.
INVERSE_CODES = frozenset({"C", "CPE"})

#: Cost of a candidate the elimination cannot score.
PENALTY = 1e30

#: Decades by which a branch with a zero coefficient is pushed out of the way before clipping.
_ABSENT_DECADES = 12.0


def _leaf_starts(node: Node, start: int, out: list[tuple[str, int]]) -> int:
    """Append ``(code, first parameter index)`` for every leaf; return the next free index."""
    if isinstance(node, ElementNode):
        out.append((node.code, start))
        return start + elements.get(node.code).n_params
    for child in node.children:
        start = _leaf_starts(child, start, out)
    return start


def nnls_batch(gram: Float, rhs: Float) -> Float:
    """Heuristic batched active-set NNLS from the normal equations.

    ``gram`` is ``(S, K, K)``, ``rhs`` is ``(S, K)``. Every variable starts active; each round
    drops all variables whose unconstrained solution is non-positive and solves again. A dropped
    variable is never re-added, so this is not guaranteed to reach the KKT point (``--check``
    reports how often it does not). Inactive variables are exactly zero in the result.
    """
    batch, k = rhs.shape
    active = np.ones((batch, k), dtype=bool)
    coef = np.zeros((batch, k))
    diag = np.arange(k)
    for _ in range(k):
        matrix = gram * active[:, :, None] * active[:, None, :]
        matrix[:, diag, diag] += np.where(active, 1e-13, 1.0)
        try:
            coef = np.linalg.solve(matrix, (rhs * active)[:, :, None])[:, :, 0]
        except np.linalg.LinAlgError:
            matrix[:, diag, diag] += 1e-10
            coef = np.linalg.solve(matrix, (rhs * active)[:, :, None])[:, :, 0]
        bad = active & (coef <= 0)
        if not bad.any():
            break
        active &= ~bad
    return np.where(active & (coef > 0), coef, 0.0)


class Eliminated:
    """The reduced (scale-eliminated) problem built on a :class:`fit._Problem`."""

    def __init__(self, problem: fit_module._Problem) -> None:
        if problem.fixed:
            raise ValueError("scale elimination does not support fixed parameters")
        self.problem = problem
        root = problem.circuit.root
        self.parallel = isinstance(root, Parallel)
        self.children: list[Node] = [root] if isinstance(root, ElementNode) else list(root.children)
        self.starts: list[int] = []
        self.leaves: list[list[tuple[str, int]]] = []
        index = 0
        for child in self.children:
            self.starts.append(index)
            found: list[tuple[str, int]] = []
            index = _leaf_starts(child, index, found)
            self.leaves.append(found)
        gauge = {found[0][1] for found in self.leaves}
        self.free = np.array([j for j in range(problem.lower_x.size) if j not in gauge], dtype=int)
        self.mid = 0.5 * (problem.lower_x + problem.upper_x)
        self.omega = problem.omega[None, :]
        z = problem.z_data
        self.target = 1.0 / z if self.parallel else z
        scale = np.abs(z) ** 2 if self.parallel else 1.0
        self.w_re = problem.w_re * scale
        self.w_im = problem.w_im * scale
        self.rhs = np.concatenate([self.target.real * self.w_re, self.target.imag * self.w_im])

    def solve(self, xs: Float) -> tuple[Float, Float, Float]:
        """Score a population ``(n_free_shape, S)``.

        Returns ``(cost (S,), coefficients (S, K), gauged full search vectors (n_params, S))``.
        A coefficient is the impedance scale (series root) or admittance scale (parallel root).
        """
        batch = xs.shape[1]
        x = np.repeat(self.mid[:, None], batch, axis=1)
        x[self.free] = xs
        values = np.where(self.problem.log_mask[:, None], 10.0**x, x)
        with np.errstate(all="ignore"):
            phi = np.stack(
                [
                    np.broadcast_to(
                        _evaluate(child, self.omega, values[:, :, None], [start]),
                        (batch, self.omega.size),
                    )
                    for child, start in zip(self.children, self.starts, strict=True)
                ],
                axis=1,
            )
            if self.parallel:
                phi = 1.0 / phi
            design = np.concatenate([phi.real * self.w_re, phi.imag * self.w_im], axis=2)
            norm = np.sqrt((design * design).sum(axis=2))
            ok = np.isfinite(norm).all(axis=1) & (norm > 0).all(axis=1)
            design = np.where(ok[:, None, None], design / norm[:, :, None], 0.0)
            coef = nnls_batch(design @ design.transpose(0, 2, 1), design @ self.rhs)
            fitted = (coef[:, None, :] @ design)[:, 0]
            coef = np.where(ok[:, None], coef / norm, 0.0)
            if self.parallel:
                admittance = (coef[:, None, :] @ np.where(ok[:, None, None], phi, 0.0))[:, 0]
                diff = 1.0 / admittance - self.problem.z_data
                cost = (
                    (diff.real * self.problem.w_re) ** 2 + (diff.imag * self.problem.w_im) ** 2
                ).sum(axis=1)
            else:
                cost = ((fitted - self.rhs) ** 2).sum(axis=1)
        return np.where(ok & np.isfinite(cost), cost, PENALTY), coef, x

    def cost(self, xs: Float) -> Float:
        return self.solve(xs)[0]

    def full(self, shape_x: Float) -> Float:
        """Map one shape vector back to a full search vector, clipped to the problem's box."""
        _, coef, x = self.solve(np.asarray(shape_x, dtype=np.float64).reshape(self.free.size, 1))
        out = x[:, 0].copy()
        for k, leaves in enumerate(self.leaves):
            scale = float(coef[0, k])
            if self.parallel and scale > 0:
                scale = 1.0 / scale  # admittance scale -> impedance scale
            if scale > 0 and math.isfinite(scale):
                decades = math.log10(scale)
            else:  # zero coefficient: push the branch out of the circuit
                decades = _ABSENT_DECADES if self.parallel else -_ABSENT_DECADES
            for code, i in leaves:
                out[i] += -decades if code in INVERSE_CODES else decades
        return np.clip(out, self.problem.lower_x, self.problem.upper_x)


def eliminated_global_stage(
    problem: fit_module._Problem, *, seed: int, popsize: int, maxiter: int, tol: float
) -> Float:
    """The scale-eliminated counterpart of :func:`fit._global_stage`; returns a full x."""
    reduced = Eliminated(problem)
    if reduced.free.size == 0:
        return reduced.full(np.zeros(0))
    bounds = [(problem.lower_x[i], problem.upper_x[i]) for i in reduced.free]
    best = de_best1bin(reduced.cost, bounds, seed=seed, popsize=popsize, maxiter=maxiter, tol=tol)
    return reduced.full(best)


def _polish(
    problem: fit_module._Problem, x: Float, budget: fit_module.LocalBudget
) -> tuple[float, Float]:
    solution = least_squares(
        problem.residuals,
        problem.canonicalize(x),
        bounds=(problem.lower_x, problem.upper_x),
        method="trf",
        xtol=budget.xtol,
        ftol=budget.ftol,
        gtol=budget.gtol,
        max_nfev=budget.max_nfev,
    )
    return float(np.dot(solution.fun, solution.fun)), solution.x


def eliminated_screen(
    circuit: Circuit | str,
    spectrum: Spectrum,
    *,
    weighting: Weighting = "modulus",
    sigma: Float | None = None,
    seed: int = 0,
    popsize: int = 8,
    maxiter: int = 40,
    tol: float = 1e-4,
    margin_decades: float = 3.0,
    abandon_above: float = math.inf,
    restarts: int = 1,
    context: fit_module.FitContext | None = None,
) -> float:
    """:func:`fit.screen` with only the global stage replaced."""
    if isinstance(circuit, str):
        circuit = Circuit.parse(circuit)
    problem = fit_module._Problem(
        circuit, spectrum, weighting, sigma, {}, None, margin_decades, context
    )
    best = math.inf
    for offset in range(max(restarts, 1)):
        x = eliminated_global_stage(
            problem, seed=seed + offset, popsize=popsize, maxiter=maxiter, tol=tol
        )
        cost = problem.cost(x)
        if not math.isfinite(cost) or cost > abandon_above:
            best = min(best, cost)
            continue
        polished, _ = _polish(problem, x, fit_module.SCREEN_LOCAL)
        best = min(best, polished if math.isfinite(polished) else cost)
    return best


def refit(
    circuit: Circuit | str,
    spectrum: Spectrum,
    *,
    stage: str = "plain",
    restarts: int = 5,
    seed: int = 0,
    popsize: int = 20,
    maxiter: int = 400,
    tol: float = 1e-8,
    weighting: Weighting = "modulus",
) -> list[float]:
    """Per-restart costs after a :data:`fit.PUBLISH_LOCAL` polish (restart *i* uses seed + i).

    ``stage="plain"`` reproduces the restart loop of :func:`fit.fit` (``min`` of the result is
    the cost ``fit`` reports); ``"eliminated"`` swaps in :func:`eliminated_global_stage`.
    """
    if stage not in ("plain", "eliminated"):
        raise ValueError(f"unknown stage {stage!r}")
    if isinstance(circuit, str):
        circuit = Circuit.parse(circuit)
    problem = fit_module._Problem(circuit, spectrum, weighting, None, {}, None, 3.0, None)
    costs: list[float] = []
    for offset in range(restarts):
        if stage == "plain":
            x = fit_module._global_stage(
                problem,
                seed=seed + offset,
                popsize=popsize,
                maxiter=maxiter,
                tol=tol,
                workers=1,
                time_limit=None,
                x0=None,
            )
        else:
            x = eliminated_global_stage(
                problem, seed=seed + offset, popsize=popsize, maxiter=maxiter, tol=tol
            )
        costs.append(_polish(problem, x, fit_module.PUBLISH_LOCAL)[0])
    return costs


# =============================================================================================
# Self-checks
# =============================================================================================


def check_homogeneity() -> dict[str, float]:
    """Max relative error of ``Z(scaled) == s * Z`` per element (first parameter = magnitude)."""
    rng = np.random.default_rng(0)
    omega = 2 * np.pi * np.logspace(-2, 7, 91)
    out: dict[str, float] = {}
    for code, element in elements.REGISTRY.items():
        worst = 0.0
        for _ in range(50):
            values = np.array(
                [
                    10.0 ** rng.uniform(-6, 2) if spec.log_scale else rng.uniform(0.1, 0.9)
                    for spec in element.params
                ]
            )
            s = 10.0 ** rng.uniform(-3, 3)
            scaled = values.copy()
            scaled[0] = values[0] / s if code in INVERSE_CODES else values[0] * s
            z = element.impedance(omega, values)
            error = np.abs(element.impedance(omega, scaled) - s * z) / np.abs(s * z)
            worst = max(worst, float(np.max(error)))
        if not element.params[0].log_scale:
            worst = math.inf
        out[code] = worst
    return out


#: (name, circuit, values) with values well inside the data-derived bounds.
_MAPPING_CASES: tuple[tuple[str, str, dict[str, float]], ...] = (
    (
        "series root",
        "R1-p(R2,C1)-p(R3,CPE1)",
        {
            "R1.R": 10.0,
            "R2.R": 100.0,
            "C1.C": 1e-6,
            "R3.R": 1000.0,
            "CPE1.Q": 1e-4,
            "CPE1.n": 0.8,
        },
    ),
    (
        "parallel root",
        "p(R1,C1,R2-L1)",
        {"R1.R": 1000.0, "C1.C": 1e-7, "R2.R": 50.0, "L1.L": 1e-3},
    ),
    (
        "nested parallel root",
        "p(R1-p(R2,C1),C2-R3)",
        {"R1.R": 100.0, "R2.R": 500.0, "C1.C": 1e-5, "C2.C": 1e-7, "R3.R": 30.0},
    ),
)


def _simulate(circuit: str, values: dict[str, float], noise: float) -> Spectrum:
    from autocircuit.core.simulate import log_frequencies, simulate

    return simulate(circuit, log_frequencies(1e-1, 1e6, 10), values, noise=noise, seed=0)


def check_mapping() -> dict[str, float]:
    """|eliminated cost - full-space cost after mapping back| / cost at the true shape."""
    out: dict[str, float] = {}
    for name, text, values in _MAPPING_CASES:
        circuit = Circuit.parse(text)
        spectrum = _simulate(text, values, 0.01)
        problem = fit_module._Problem(circuit, spectrum, "modulus", None, {}, None, 3.0, None)
        reduced = Eliminated(problem)
        x_true = problem.to_x(circuit.values_array(values))
        for leaves in reduced.leaves:  # rescale each child so its gauge sits at the centre
            code, gauge = leaves[0]
            shift = reduced.mid[gauge] - x_true[gauge]
            decades = -shift if code in INVERSE_CODES else shift
            for leaf_code, i in leaves:
                x_true[i] += -decades if leaf_code in INVERSE_CODES else decades
        shape = x_true[reduced.free]
        eliminated = float(reduced.cost(shape[:, None])[0])
        mapped = reduced.full(shape)
        clipped = np.any((mapped <= problem.lower_x) | (mapped >= problem.upper_x))
        full = problem.cost(mapped)
        out[name] = math.inf if clipped else abs(full - eliminated) / eliminated
    return out


def check_nnls(trials: int = 4000) -> dict[str, float]:
    """Compare :func:`nnls_batch` with scipy on random well-conditioned problems."""
    rng = np.random.default_rng(0)
    total = differ = worse = 0
    max_excess = max_gain = 0.0
    for k in range(2, 7):
        for _ in range(trials // 5):
            a = rng.standard_normal((40, k))
            a /= np.linalg.norm(a, axis=0)
            b = a @ rng.standard_normal(k) + 0.1 * rng.standard_normal(40)
            exact, rnorm = nnls(a, b)
            mine = nnls_batch((a.T @ a)[None], (a.T @ b)[None])[0]
            if np.any(mine < 0):
                raise AssertionError("nnls_batch returned a negative coefficient")
            excess = (float(np.linalg.norm(a @ mine - b)) - rnorm) / max(rnorm, 1e-12)
            total += 1
            differ += int(np.any((mine > 1e-10) != (exact > 1e-10)))
            worse += int(excess > 1e-6)
            max_excess = max(max_excess, excess)
            max_gain = max(max_gain, -excess)
    return {
        "problems": total,
        "active_set_differs": differ,
        "residual_worse_than_1e-6": worse,
        "max_relative_excess_residual": max_excess,
        "max_relative_residual_gain": max_gain,
    }


def check_zero_free() -> tuple[int, float]:
    """C1-R1-L1 has no shape parameter: (number of free parameters, noise-free screen cost)."""
    text, values = "C1-R1-L1", {"C1.C": 1e-6, "R1.R": 10.0, "L1.L": 1e-4}
    spectrum = _simulate(text, values, 0.0)
    problem = fit_module._Problem(
        Circuit.parse(text), spectrum, "modulus", None, {}, None, 3.0, None
    )
    return Eliminated(problem).free.size, eliminated_screen(text, spectrum)


def check_single_element() -> float:
    spectrum = _simulate("R1", {"R1.R": 47.0}, 0.0)
    return eliminated_screen("R1", spectrum)


def check_refit_matches_fit() -> tuple[float, float]:
    """(min of ``refit(stage="plain")``, the cost ``fit.fit`` reports) on one case."""
    _, text, values = _MAPPING_CASES[0]
    spectrum = _simulate(text, values, 0.01)
    costs = refit(text, spectrum, restarts=2, popsize=8, maxiter=40, tol=1e-4)
    result = fit_module.fit(text, spectrum, restarts=2, popsize=8, maxiter=40, tol=1e-4)
    return min(costs), float(np.dot(result.residuals, result.residuals))


def check_bounds_context() -> float:
    """A prebuilt FitContext must not change the eliminated screen (identical signature)."""
    _, text, values = _MAPPING_CASES[1]
    spectrum = _simulate(text, values, 0.01)
    context = fit_module.FitContext(
        *fit_module.resolve_weights(spectrum, "modulus", None),
        BoundsContext.from_data(spectrum.omega, spectrum.z),
    )
    return abs(
        eliminated_screen(text, spectrum, context=context) - eliminated_screen(text, spectrum)
    )


def run_checks() -> bool:
    ok = True

    def report(label: str, passed: bool, detail: str) -> None:
        nonlocal ok
        ok &= passed
        print(f"{'PASS' if passed else 'FAIL'}  {label}: {detail}")

    homogeneity = check_homogeneity()
    report(
        "scale homogeneity, every element",
        max(homogeneity.values()) < 1e-9,
        ", ".join(f"{c} {e:.1e}" for c, e in homogeneity.items()),
    )
    for name, error in check_mapping().items():
        report(f"mapping back, {name}", error < 1e-6, f"relative difference {error:.2e}")
    stats = check_nnls()
    report(
        "batched NNLS vs scipy.nnls",
        stats["max_relative_residual_gain"] < 1e-6,
        ", ".join(f"{k}={v:.4g}" for k, v in stats.items())
        + f" (active set differs in {stats['active_set_differs'] / stats['problems']:.2%};"
        " the heuristic's differences are reported, not failed)",
    )
    free, cost = check_zero_free()
    report(
        "C1-R1-L1, zero free parameters", free == 0 and cost < 1e-8, f"free={free} cost={cost:.2e}"
    )
    single = check_single_element()
    report("single-element root", single < 1e-8, f"cost={single:.2e}")
    mine, theirs = check_refit_matches_fit()
    report("refit(plain) reproduces fit()", mine == theirs, f"{mine!r} vs {theirs!r}")
    difference = check_bounds_context()
    report("prebuilt FitContext", difference == 0.0, f"difference {difference!r}")
    return ok


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--check", action="store_true", help="run the self-checks")
    args = parser.parse_args()
    if not args.check:
        parser.error("nothing to do; use --check")
    sys.exit(0 if run_checks() else 1)


if __name__ == "__main__":
    main()
