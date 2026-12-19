from __future__ import annotations

from pathlib import Path

import numpy as np
from numpy.testing import assert_allclose

from autocircuit.io import read, zview

DATA = Path(__file__).parent / "data"

FREQS = [1000.0, 10000.0, 100000.0]
RE = [12.5, 8.3, 5.1]
IM = [-150.2, -15.0, -1.6]  # ZPlot already signs this column: capacitive negative


def test_header_row_round_trip() -> None:
    spec = zview.read(DATA / "sample_header.z")
    assert_allclose(spec.f, FREQS)
    assert_allclose(spec.z.real, RE)
    assert_allclose(spec.z.imag, IM)


def test_header_row_capacitive_sign_and_metadata() -> None:
    spec = zview.read(DATA / "sample_header.z")
    assert np.all(spec.z.imag < 0)
    assert "as-is" in spec.metadata["imag_sign_convention"]
    assert spec.metadata["area"] == "1.0"
    assert spec.metadata["comment"] == "test capacitor"
    assert spec.metadata["instrument"] == "Solartron 1260"


def test_positional_fallback_round_trip() -> None:
    spec = zview.read(DATA / "sample_positional.z")
    assert_allclose(spec.f, FREQS)
    assert_allclose(spec.z.real, RE)
    assert_allclose(spec.z.imag, IM)
    assert np.all(spec.z.imag < 0)


def test_negate_imag_hint() -> None:
    spec = zview.read(DATA / "sample_header.z", negate_imag=True)
    assert_allclose(spec.z.imag, [-v for v in IM])
    assert "negated" in spec.metadata["imag_sign_convention"]


def test_sniff_picks_zview_for_dot_z_extension() -> None:
    spec = read(DATA / "sample_header.z")
    assert spec.metadata["format"] == "zview"
    assert_allclose(spec.f, FREQS)


def test_negative_zpp_header_is_negated(tmp_path: Path) -> None:  # C11
    path = tmp_path / "neg.z"
    path.write_text("Freq(Hz)\tZ'(a)\t-Z''(b)\n1000\t1\t5\n2000\t1\t3\n", encoding="utf-8")
    spec = zview.read(path)
    assert_allclose(spec.z.imag, [-5.0, -3.0])
    assert "negated" in spec.metadata["imag_sign_convention"]


def test_dc_row_dropped_with_warning(tmp_path: Path) -> None:  # C7
    path = tmp_path / "dc.z"
    text = "Freq(Hz)\tZ'(a)\tZ''(b)\n0\t1\t0\n1000\t1\t-5\n2000\t1\t-3\n"
    path.write_text(text, encoding="utf-8")
    spec = zview.read(path)
    assert_allclose(spec.f, [1000.0, 2000.0])
    assert any("Dropped 1" in w for w in spec.metadata["warnings"])
