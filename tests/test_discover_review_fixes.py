"""Regression tests for docs/CODE_REVIEW_FIX_PLAN.md phase B (report-honesty fixes)."""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import pytest

from autocircuit.core import discover as dmod
from autocircuit.core.circuit import Circuit
from autocircuit.core.discover import Candidate, DiscoveryResult, discover, pareto_front
from autocircuit.core.spectrum import Spectrum


def _spectrum(dsl: str, values: dict[str, float], *, noise: float = 0.01) -> Spectrum:
    f = np.logspace(-1, 4, 31)
    circuit = Circuit.parse(dsl)
    array = np.array([values[name] for name in circuit.param_names], dtype=float)
    z = np.asarray(circuit.impedance(2 * np.pi * f, array), dtype=np.complex128)
    rng = np.random.default_rng(0)
    noisy = z * (
        1.0 + noise * rng.standard_normal(z.shape) + 1j * noise * rng.standard_normal(z.shape)
    )
    return Spectrum(f=f, z=np.asarray(noisy, dtype=np.complex128))


def _inductive() -> Spectrum:
    # R + L: every candidate of an (R, C) pool is infeasible, so nothing is fitted.
    return _spectrum("R1-L1", {"R1.R": 10.0, "L1.L": 1e-2}, noise=0.0)


# -- B1 ------------------------------------------------------------------------------------


def test_b1_best_runs_z_empty_is_nan() -> None:
    assert math.isnan(dmod._best_runs_z([]))
    assert dmod._is_underfitted([]) is False


@pytest.mark.parametrize("pool", [("R", "C"), None])
def test_b1_empty_candidates_do_not_widen_or_evolve(pool: tuple[str, ...] | None) -> None:
    result = discover(_inductive(), pool=pool, mode="auto", max_elements=3, workers=1)
    if result.n_evaluated != 0:
        pytest.skip("pool admitted a feasible candidate")
    assert result.generations == 0
    assert result.pool_choice is None or not result.pool_choice.added
    text = result.completeness()
    assert "-inf" not in text
    assert "systematic residual" not in text or "no topology was evaluated" in text
    assert "no topology was evaluated" in text


# -- B2 ------------------------------------------------------------------------------------


def test_b2_skipped_widening_reports_nothing_added(monkeypatch: pytest.MonkeyPatch) -> None:
    from autocircuit.core.descriptors import choose_pool as real_choose

    def forced(spectrum: Spectrum, *, residual_runs_z: float, base: tuple[str, ...]):  # type: ignore[no-untyped-def]
        choice = real_choose(spectrum, residual_runs_z=residual_runs_z, base=base)
        return replace(choice, added=("Ws",))

    monkeypatch.setattr(dmod, "choose_pool", forced)
    result = discover(
        _spectrum("R1-p(R2,C1)", {"R1.R": 10.0, "R2.R": 100.0, "C1.C": 1e-5}),
        pool=None,
        mode="exhaustive",
        max_elements=2,
        exhaustive_limit=2,
        time_limit=0.0,
        workers=1,
    )
    assert result.pool_choice is not None
    assert result.pool_choice.added == ()
    assert "Ws" not in result.pool
    assert result.pool_choice.unsearched == ("Ws",)
    assert not any(code == "Ws" for code, _ in result.pool_choice.rejected)
    sentence = result.pool_choice.sentence()
    # The widening admitted Ws; saying it did not survive the band would be false.
    assert "survived" not in sentence
    assert "time budget was spent" in sentence
    assert "Ws" in sentence


# -- B3 / B6 -------------------------------------------------------------------------------


def test_b3_auto_fallback_keeps_refit_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    real = dmod._evolve

    def partial(*args: object, **kwargs: object) -> DiscoveryResult:
        out = real(*args, **kwargs)  # type: ignore[arg-type]
        out.refit_progress = (1, 5)
        return out

    monkeypatch.setattr(dmod, "_evolve", partial)
    monkeypatch.setattr(dmod, "_is_underfitted", lambda _c: True)
    result = discover(
        _spectrum("R1-p(R2,C1)", {"R1.R": 10.0, "R2.R": 100.0, "C1.C": 1e-5}),
        pool=("R", "C"),
        mode="auto",
        max_elements=3,
        exhaustive_limit=2,
        generations=1,
        population=6,
        workers=1,
    )
    assert result.generations > 0
    assert result.refit_progress == (1, 5)
    assert "only 1 of the 5 shortlisted" in result.completeness()


def test_b6_fallback_seeds_are_overall_top_five(monkeypatch: pytest.MonkeyPatch) -> None:
    from autocircuit.core.descriptors import choose_pool as real_choose

    def forced(spectrum: Spectrum, *, residual_runs_z: float, base: tuple[str, ...]):  # type: ignore[no-untyped-def]
        choice = real_choose(spectrum, residual_runs_z=residual_runs_z, base=base)
        return replace(choice, added=("C",))

    captured: dict[str, list[str]] = {}
    real = dmod._evolve

    def spy(*args: object, **kwargs: object) -> DiscoveryResult:
        captured["seeds"] = list(kwargs["seeds"])  # type: ignore[call-overload]
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(dmod, "choose_pool", forced)
    monkeypatch.setattr(dmod, "_evolve", spy)
    monkeypatch.setattr(dmod, "_is_underfitted", lambda _c: True)
    result = discover(
        _spectrum("R1-p(R2,C1)", {"R1.R": 10.0, "R2.R": 100.0, "C1.C": 1e-5}),
        pool=None,
        mode="auto",
        max_elements=4,
        exhaustive_limit=3,
        generations=1,
        population=6,
        workers=1,
    )
    assert result.pool_choice is not None and result.pool_choice.added == ("C",)
    assert "seeds" in captured
    reference = discover(
        _spectrum("R1-p(R2,C1)", {"R1.R": 10.0, "R2.R": 100.0, "C1.C": 1e-5}),
        pool=None,
        mode="exhaustive",
        max_elements=4,
        exhaustive_limit=3,
        workers=1,
    )
    ranked = sorted(reference.candidates, key=lambda c: c.score(reference.criterion))
    assert captured["seeds"] == [c.circuit.to_string() for c in ranked[:5]]


# -- B4 ------------------------------------------------------------------------------------


def test_b4_growth_note_prints_width_used() -> None:
    result = discover(
        _spectrum("R1-p(R2,C1)", {"R1.R": 10.0, "R2.R": 100.0, "C1.C": 1e-5}),
        pool=("R", "C"),
        mode="exhaustive",
        max_elements=4,
        exhaustive_limit=2,
        growth_width=2,
        workers=1,
    )
    assert result.grown_to is not None and result.grown_to > (result.complete_up_to or 0)
    assert "best 2 topologies" in result.completeness()
    assert "growth_width_used" not in result.to_dict()


# -- B7 ------------------------------------------------------------------------------------


def test_b7_param_budget_with_no_complete_level_not_called_sampled() -> None:
    result = discover(
        _spectrum("R1-p(R2,C1)", {"R1.R": 10.0, "R2.R": 100.0, "C1.C": 1e-5}),
        pool=("R", "C", "CPE"),
        mode="exhaustive",
        max_params=1,
        workers=1,
    )
    if result.complete_up_to != 0:
        pytest.skip("budget did complete a level")
    assert "sampled, not exhaustive" not in result.completeness()
    assert "parameter budget" in result.completeness()


# -- B8 ------------------------------------------------------------------------------------


def test_b8_nan_score_not_on_front(monkeypatch: pytest.MonkeyPatch) -> None:
    result = discover(
        _spectrum("R1-p(R2,C1)", {"R1.R": 10.0, "R2.R": 100.0, "C1.C": 1e-5}),
        pool=("R", "C"),
        mode="exhaustive",
        max_elements=3,
        workers=1,
    )
    cands = list(result.candidates)
    victim = min(cands, key=lambda c: c.complexity)
    real_score = Candidate.score

    def score(self: Candidate, criterion: str = "bic") -> float:
        return math.nan if self is victim else real_score(self, criterion)  # type: ignore[arg-type]

    monkeypatch.setattr(Candidate, "score", score)
    front = pareto_front(cands, result.criterion)
    assert victim not in front
    assert front
    assert dmod._score_key(victim, result.criterion) == math.inf


def test_b8_parsimony_tournament_never_picks_nan(monkeypatch: pytest.MonkeyPatch) -> None:
    result = discover(
        _spectrum("R1-p(R2,C1)", {"R1.R": 10.0, "R2.R": 100.0, "C1.C": 1e-5}),
        pool=("R", "C"),
        mode="exhaustive",
        max_elements=3,
        workers=1,
    )
    cands = list(result.candidates)[:3]
    assert len(cands) == 3
    victim = cands[0]
    real_score = Candidate.score

    def score(self: Candidate, criterion: str = "bic") -> float:
        return math.nan if self is victim else real_score(self, criterion)  # type: ignore[arg-type]

    monkeypatch.setattr(Candidate, "score", score)
    frequencies = {c.complexity: 0.1 for c in cands}
    checked = 0
    for seed in range(40):
        # `_tournament` draws with this exact call; skip draws holding only the NaN member,
        # where it is the sole entrant and must be returned.
        drawn = np.random.default_rng(seed).integers(0, len(cands), size=3)
        if all(int(i) == 0 for i in drawn):
            continue
        checked += 1
        picked = dmod._tournament(
            cands,
            np.random.default_rng(seed),
            size=3,
            criterion=result.criterion,
            frequencies=frequencies,
            parsimony=0.5,
        )
        assert picked is not victim
    assert checked > 0


# -- B9 ------------------------------------------------------------------------------------


def test_b9_evolve_rejects_max_params() -> None:
    with pytest.raises(ValueError, match="max_params"):
        discover(_inductive(), pool=("R", "C"), mode="evolve", max_params=4)
