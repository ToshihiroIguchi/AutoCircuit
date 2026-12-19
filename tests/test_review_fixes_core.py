"""Regression tests for the code-review fixes in core (CODE_REVIEW_FIX_PLAN phases A and D)."""

from __future__ import annotations

import math

import numpy as np
import pytest
from numpy.testing import assert_allclose

from autocircuit.core.circuit import Circuit


def test_canonicalize_values_keeps_mixed_order_siblings_intact() -> None:
    omega = 2 * np.pi * np.logspace(0, 6, 40)
    for text, values in (
        ("p(R1,C1)-p(C2,R2)", [100.0, 1e-6, 1e-9, 10.0]),
        ("p(R1-C1,C2-R2)", [100.0, 1e-6, 1e-9, 10.0]),
    ):
        circuit = Circuit.parse(text)
        canon = circuit.canonicalize_values(values)
        assert_allclose(circuit.impedance(omega, canon), circuit.impedance(omega, values))


def test_canonicalize_values_still_sorts_same_layout_siblings() -> None:
    circuit = Circuit.parse("p(R1,C1)-p(R2,C2)")
    a = circuit.canonicalize_values([100.0, 1e-6, 10.0, 1e-9])
    b = circuit.canonicalize_values([10.0, 1e-9, 100.0, 1e-6])
    assert_allclose(a, b)


# -- A2: _limit relative convergence ---------------------------------------------------------

from autocircuit.core.interpret import interpret_values  # noqa: E402
from autocircuit.core.spectrum import Spectrum  # noqa: E402


def _spec(circuit: Circuit, values: list[float], f: np.ndarray) -> Spectrum:
    z = circuit.impedance(2 * np.pi * f, np.asarray(values, dtype=float))
    return Spectrum(f=f, z=np.asarray(z, dtype=np.complex128))


def test_r_inf_small_esr_is_correct_or_absent() -> None:
    circuit = Circuit.parse("R1-p(R2,CPE1)")
    f = np.logspace(0, 6, 61)
    for n in (0.8, 0.5, 0.4):
        # corner near 1 kHz: (R2 * Q)^(1/n) = 1/(2 pi 1e3)
        q = (1.0 / (2 * np.pi * 1e3)) ** n / 5000.0
        values = [0.01, 5000.0, q, n]
        reading = interpret_values(circuit, np.array(values), _spec(circuit, values, f))
        r_inf = reading.get("r_inf")
        assert r_inf is None or abs(r_inf.value - 0.01) < 0.05 * 0.01, (n, r_inf)


# -- A3: repeated roots ----------------------------------------------------------------------

from autocircuit.core.interpret import modes_of  # noqa: E402


def _mode_key(circuit: Circuit, values: list[float]) -> list[tuple[str, float]]:
    modes, available, unstable = modes_of(circuit, np.asarray(values, dtype=float), w_ref=1e3)
    assert available and not unstable
    return sorted(
        (m.kind, m.tau if m.tau is not None else -1.0) for m in modes
    )


def test_equal_tau_blocks_match_their_merged_equivalent() -> None:
    a = Circuit.parse("R1-p(R2,C1)-p(R3,C2)")
    b = Circuit.parse("R1-p(R2,C1)")
    ka = _mode_key(a, [5.0, 100.0, 1e-5, 100.0, 1e-5])
    kb = _mode_key(b, [5.0, 200.0, 5e-6])
    assert len(ka) == len(kb)
    for (k1, t1), (k2, t2) in zip(ka, kb, strict=True):
        assert k1 == k2
        assert t1 == pytest.approx(t2, rel=1e-4)


def test_three_equal_tau_blocks_report_no_resonance() -> None:
    circuit = Circuit.parse("p(R1,C1)-p(R2,C2)-p(R3,C3)")
    modes, available, _ = modes_of(
        circuit, np.array([100.0, 1e-5] * 3), w_ref=1e3
    )
    assert available
    assert all(m.f0 is None for m in modes), modes


# -- A4: interpret robustness ----------------------------------------------------------------


def test_negative_resistance_with_cpe_does_not_crash() -> None:
    circuit = Circuit.parse("R1-p(R2,CPE1)")
    f = np.logspace(0, 6, 41)
    values = [10.0, -100.0, 1e-5, 0.8]
    spec = _spec(circuit, [10.0, 100.0, 1e-5, 0.8], f)
    reading = interpret_values(circuit, np.array(values), spec)
    assert any("passive" in n for n in reading.notes)


def test_shares_sum_to_one_when_a_block_is_skipped() -> None:
    circuit = Circuit.parse("R1-p(R2,C1)-p(R3,C2)")
    f = np.logspace(0, 6, 41)
    good = [1.0, 100.0, 1e-5, 50.0, 1e-8]
    spec = _spec(circuit, good, f)
    bad = [1.0, 100.0, 1e-5, -50.0, 1e-8]
    reading = interpret_values(circuit, np.array(bad), spec)
    assert len(reading.relaxations) == 1
    assert sum(r.share for r in reading.relaxations) == pytest.approx(1.0)


def test_zero_parameter_leaves_a_note() -> None:
    circuit = Circuit.parse("R1-p(R2,C1)")
    f = np.logspace(0, 6, 41)
    spec = _spec(circuit, [1.0, 100.0, 1e-5], f)
    reading = interpret_values(circuit, np.array([1.0, 100.0, 0.0]), spec)
    assert reading.notes


def test_class_spread_is_none_not_infinite_when_median_is_zero() -> None:
    from autocircuit.core import interpret as mod

    assert mod._spread_of((0.0, 0.0, 1.0)) is None
    assert mod._spread_of((0.0, 0.0)) == 0.0
    assert mod._spread_of((1.0, 1.1)) == pytest.approx(0.05 / 1.05)


# -- D1 / D2 ---------------------------------------------------------------------------------


def test_spectrum_supports_equality_and_hash() -> None:
    f = np.logspace(0, 3, 5)
    a = Spectrum(f=f, z=np.ones(5, dtype=np.complex128))
    b = Spectrum(f=f, z=np.ones(5, dtype=np.complex128))
    assert a == a
    assert a != b
    assert isinstance(hash(a), int)


def test_encode_payload_converts_numpy_scalars() -> None:
    from autocircuit.core.wire import encode_payload

    out = encode_payload(
        {"a": np.float64(math.inf), "b": np.int64(3), "c": [np.float32(1.5)], "d": np.bool_(True)}
    )
    assert out["b"] == 3 and type(out["b"]) is int
    assert type(out["d"]) is bool
    assert out["c"] == [1.5]
    assert isinstance(out["a"], str)


# -- D3 --------------------------------------------------------------------------------------


def test_non_positive_log_scale_bound_is_rejected() -> None:
    from autocircuit.core.fit import search_space

    circuit = Circuit.parse("R1-p(R2,C1)")
    f = np.logspace(0, 6, 21)
    spec = _spec(circuit, [1.0, 100.0, 1e-5], f)
    with pytest.raises(ValueError, match="positive"):
        search_space(circuit, spec, bounds={"R1.R": (0.0, 10.0)})
    with pytest.raises(ValueError, match="positive"):
        search_space(circuit, spec, bounds={"R1.R": (-1.0, 10.0)})
    search_space(circuit, spec, bounds={"R1.R": (1e-3, 10.0)})
