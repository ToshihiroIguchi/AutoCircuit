"""Tests for the scale-elimination instrument, ``benchmarks/speedup/varpro.py``."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "speedup"))

import varpro  # noqa: E402
import varpro_e2  # noqa: E402
import varpro_e4  # noqa: E402
import varpro_fit  # noqa: E402

from autocircuit.core import fit as fit_module  # noqa: E402


def test_every_element_is_homogeneous_in_its_first_parameter() -> None:
    assert max(varpro.check_homogeneity().values()) < 1e-9


def test_mapping_back_preserves_the_cost() -> None:
    errors = varpro.check_mapping()
    assert max(errors.values()) < 1e-6, errors


def test_batched_nnls_never_beats_the_exact_solution() -> None:
    stats = varpro.check_nnls(trials=500)
    assert stats["max_relative_residual_gain"] < 1e-6


def test_zero_free_parameters_and_single_element() -> None:
    free, cost = varpro.check_zero_free()
    assert free == 0
    assert cost < 1e-8
    assert varpro.check_single_element() < 1e-8


def test_plain_refit_reproduces_fit() -> None:
    mine, theirs = varpro.check_refit_matches_fit()
    assert mine == theirs


def _easy_case():
    values = {"R1.R": 10.0, "R2.R": 100.0, "C1.C": 1e-6}
    return "R1-p(R2,C1)", varpro._simulate("R1-p(R2,C1)", values, 0.01)


def test_fit_d_matches_fit_and_restores_the_global_stage() -> None:
    stage, spread = fit_module._global_stage, fit_module._restart_spread
    circuit, data = _easy_case()
    result = varpro_fit.fit_d(circuit, data)
    assert fit_module._global_stage is stage
    assert fit_module._restart_spread is spread
    assert isinstance(result, fit_module.FitResult)
    plain = fit_module.fit(circuit, data)
    assert result.statistics.ssr == pytest.approx(plain.statistics.ssr, rel=1e-6)


def test_fit_d_escalated_path_reports_ten_restarts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(varpro_fit, "needs_escalation", lambda costs: True)
    result = varpro_fit.fit_d(*_easy_case())
    assert result.n_restarts == 10


def test_escalation_predicate_matches_the_e2_copy() -> None:
    for costs in ([1.0, 1.005, 2.0], [1.0, 1.02], [math.inf, math.inf], [3.0]):
        assert varpro_fit.needs_escalation(costs) == varpro_e2.needs_escalation(costs)


def _traced(text: str, raw: float, polished: float | None) -> dict[str, object]:
    return {
        "text": text,
        "raw": raw,
        "polished": polished is not None,
        "polished_cost": polished,
        "global_s": 1.0,
        "polish_s": 0.0 if polished is None else 10.0,
    }


def test_replay_charges_polish_only_below_the_threshold() -> None:
    rows = [
        _traced("R1-C1", 2.0, 1.0),
        _traced("R1-L1", 50.0, 3.0),
        _traced("p(R1,C1)", 4.0, None),
    ]
    wide = varpro_e4.replay(rows, 100.0)
    assert [c for c, _ in wide["scored"]] == [1.0, 3.0, 4.0]
    assert wide["s"] == 23.0
    assert wide["missing"] == ["p(R1,C1)"]
    narrow = varpro_e4.replay(rows, 10.0)
    assert [c for c, _ in narrow["scored"]] == [1.0, 50.0, 4.0]
    assert narrow["s"] == 13.0
    assert varpro_e4.select_factor({100.0: False, 10.0: True, 2.0: True}) == 10.0
    assert varpro_e4.select_factor({100.0: False}) is None


def test_loss_of_recommended_is_excused_only_if_no_larger_and_no_worse() -> None:
    def cell(complexity: float, ssr: float) -> dict[str, object]:
        return {
            "truth_complexity": 4.0,
            "truth_ten_restart_ssr": 1.0,
            "arms": {
                "A": {"recommended": True, "truth_ssr": 1.1},
                "B": {
                    "recommended": False,
                    "truth_ssr": None,
                    "recommendation": {"complexity": complexity, "ssr": ssr},
                },
            },
        }

    assert varpro_e4.judge_loss(cell(4.0, 1.0))["excused"]
    assert not varpro_e4.judge_loss(cell(5.0, 0.5))["excused"]
    assert not varpro_e4.judge_loss(cell(3.0, 1.05))["excused"]
