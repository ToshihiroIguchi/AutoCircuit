from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
from numpy.testing import assert_allclose

from autocircuit.io import generic_csv, read
from autocircuit.io.errors import ColumnMappingError

DATA = Path(__file__).parent / "data"

FREQS = [1000.0, 10000.0, 100000.0]
RE = [12.5, 8.3, 5.1]
IM = [-150.2, -15.0, -1.6]  # capacitive: negative imaginary


def test_re_im_header_round_trip() -> None:
    spec = generic_csv.read(DATA / "generic_re_im.csv")
    assert_allclose(spec.f, FREQS)
    assert_allclose(spec.z.real, RE, rtol=1e-6)
    assert_allclose(spec.z.imag, IM, rtol=1e-6)


def test_re_im_capacitive_sign() -> None:
    spec = generic_csv.read(DATA / "generic_re_im.csv")
    assert np.all(spec.z.imag < 0)
    assert "as-is" in spec.metadata["imag_sign_convention"]


def test_mag_phase_header_round_trip() -> None:
    spec = generic_csv.read(DATA / "generic_mag_phase.tsv")
    assert_allclose(spec.f, FREQS)
    mag = [150.72, 17.32, 5.23]
    phase = [-85.24, -61.18, -17.58]
    expected_re = [m * math.cos(math.radians(p)) for m, p in zip(mag, phase, strict=True)]
    expected_im = [m * math.sin(math.radians(p)) for m, p in zip(mag, phase, strict=True)]
    assert_allclose(spec.z.real, expected_re, rtol=1e-4)
    assert_allclose(spec.z.imag, expected_im, rtol=1e-4)
    assert np.all(spec.z.imag < 0)  # capacitive
    assert spec.metadata["phase_unit_detected"] == "deg"


def test_bare_zpp_is_im_z_as_is() -> None:
    # C11: Z'' means Im(Z) (ZView convention); the fixture's positive values stay positive.
    spec = generic_csv.read(DATA / "generic_zpp_convention.csv")
    assert_allclose(spec.f, FREQS)
    assert_allclose(spec.z.real, RE, rtol=1e-6)
    assert_allclose(spec.z.imag, [-v for v in IM], rtol=1e-6)
    assert "as-is" in spec.metadata["imag_sign_convention"]


@pytest.mark.parametrize("header", ["-Z''", "-Im(Z)", "-Zim", "-Z'' (ohm)", "-Im(Z)/Ohm"])
def test_explicit_minus_imag_header_is_negated(tmp_path: Path, header: str) -> None:
    path = tmp_path / "neg.csv"
    path.write_text(
        f"Frequency,Re(Z),{header}\n" + "\n".join(
            f"{f},{r},{-i}" for f, r, i in zip(FREQS, RE, IM, strict=True)
        ),
        encoding="utf-8",
    )
    spec = generic_csv.read(path)
    assert_allclose(spec.z.imag, IM, rtol=1e-6)
    assert "negated" in spec.metadata["imag_sign_convention"]


def test_generic_and_zview_agree_on_zpp(tmp_path: Path) -> None:
    from autocircuit.io import zview

    g = tmp_path / "g.csv"
    g.write_text("Freq(Hz),Z',Z''\n1000,1,-5\n2000,1,-3\n", encoding="utf-8")
    assert_allclose(generic_csv.read(g).z.imag, zview.read(g).z.imag)
    gm = tmp_path / "gm.csv"
    gm.write_text("Freq(Hz),Z',-Z''\n1000,1,5\n2000,1,3\n", encoding="utf-8")
    assert_allclose(generic_csv.read(gm).z.imag, zview.read(gm).z.imag)
    assert_allclose(generic_csv.read(gm).z.imag, [-5.0, -3.0])


def test_no_header_positional_round_trip() -> None:
    spec = generic_csv.read(DATA / "generic_no_header.txt")
    assert_allclose(spec.f, FREQS)
    assert_allclose(spec.z.real, RE, rtol=1e-6)
    assert_allclose(spec.z.imag, IM, rtol=1e-6)
    assert spec.metadata["header_detected"] is False


def test_omega_column_converted_to_hz() -> None:
    spec = generic_csv.read(DATA / "generic_omega.csv")
    assert_allclose(spec.f, FREQS, rtol=1e-6)
    assert_allclose(spec.z.real, RE, rtol=1e-6)
    assert_allclose(spec.z.imag, IM, rtol=1e-6)


def test_explicit_positional_hints_override() -> None:
    # Same data as generic_re_im.csv but forced through explicit positional hints, bypassing
    # header detection entirely.
    spec = generic_csv.read(
        DATA / "generic_re_im.csv", has_header=False, col_f=0, col_re=1, col_im=2
    )
    # The header row itself will fail float parsing and be silently skipped as a bad row.
    assert_allclose(spec.f, FREQS)
    assert_allclose(spec.z.real, RE, rtol=1e-6)
    assert_allclose(spec.z.imag, IM, rtol=1e-6)


def test_negate_imag_hint_overrides_header_detection() -> None:
    spec = generic_csv.read(DATA / "generic_re_im.csv", negate_imag=True)
    assert_allclose(spec.z.imag, [-v for v in IM], rtol=1e-6)


def test_unmappable_columns_raise_column_mapping_error() -> None:
    with pytest.raises(ColumnMappingError):
        generic_csv.read(DATA / "generic_bad_columns.csv")


def test_positional_no_hints_no_header_ambiguous_column_count(tmp_path: Path) -> None:
    # Only 2 columns and no header: default col_re/col_im=1/2 is out of range -> error.
    two_col = tmp_path / "two_col.txt"
    two_col.write_text("1000 12.5\n10000 8.3\n100000 5.1\n", encoding="utf-8")
    with pytest.raises(ColumnMappingError):
        generic_csv.read(two_col)


def test_sniff_picks_generic_csv() -> None:
    spec = read(DATA / "generic_re_im.csv")
    assert spec.metadata["format"] == "generic_csv"
    assert spec.metadata["source_path"] == str(DATA / "generic_re_im.csv")
    assert_allclose(spec.f, FREQS)


# --------------------------------------------------------------------------------------
# Unit-suffix header fallback (e.g. "Real_Ohm", "R_Ohm") -- see generic_csv._classify_header.
# --------------------------------------------------------------------------------------


def test_unit_suffix_headers_recognized(tmp_path: Path) -> None:
    # The header spelling of the project's own zenodo-21700 measured datasets: no alias in
    # _REAL_ALIASES/_IMAG_ALIASES matches "Real_Ohm"/"Imag_Ohm" verbatim, only after the
    # trailing "Ohm" unit is stripped.
    path = tmp_path / "unit_suffix.csv"
    path.write_text(
        "Frequency_Hz,Real_Ohm,Imag_Ohm\n"
        + "\n".join(f"{f},{r},{i}" for f, r, i in zip(FREQS, RE, IM, strict=True)),
        encoding="utf-8",
    )
    spec = generic_csv.read(path)
    assert_allclose(spec.f, FREQS)
    assert_allclose(spec.z.real, RE, rtol=1e-6)
    assert_allclose(spec.z.imag, IM, rtol=1e-6)


def test_unit_suffix_bare_r_and_x(tmp_path: Path) -> None:
    # "R"/"X" are already aliases for re/im; "R_Ohm"/"X_Ohm" only match via the fallback.
    path = tmp_path / "r_x_ohm.csv"
    path.write_text(
        "Frequency_Hz,R_Ohm,X_Ohm\n"
        + "\n".join(f"{f},{r},{i}" for f, r, i in zip(FREQS, RE, IM, strict=True)),
        encoding="utf-8",
    )
    spec = generic_csv.read(path)
    assert_allclose(spec.z.real, RE, rtol=1e-6)
    assert_allclose(spec.z.imag, IM, rtol=1e-6)


def test_unit_suffix_zpp_is_read_as_is(tmp_path: Path) -> None:
    # "Z''_Ohm" is Im(Z) like the bare "Z''" header: the unit is stripped, the sign untouched.
    path = tmp_path / "zpp_ohm.csv"
    path.write_text(
        "Frequency_Hz,Re(Z)_Ohm,Z''_Ohm\n"
        + "\n".join(f"{f},{r},{i}" for f, r, i in zip(FREQS, RE, IM, strict=True)),
        encoding="utf-8",
    )
    spec = generic_csv.read(path)
    assert_allclose(spec.z.imag, IM, rtol=1e-6)
    assert "as-is" in spec.metadata["imag_sign_convention"]


def test_unit_suffix_fallback_is_purely_additive() -> None:
    # Every header token across every existing io/ fixture must classify exactly as it did
    # before the fallback existed -- the fallback only ever fires on a header the exact-match
    # pass returned None for.
    known_exact = {
        "freq": ("f", False),
        "frequency_hz": ("f", False),
        "omega": ("omega", False),
        "re(z)": ("re", False),
        "z'": ("re", False),
        "re_z_ohm": ("re", False),
        "im(z)": ("im", False),
        "z''": ("im", False),
        "-z''": ("im", True),
        "im_z_ohm": ("im", False),
        "|z|": ("mag", False),
        "z": ("mag", False),
        "phase": ("phase", False),
        "deg": ("phase", False),
    }
    for header, expected in known_exact.items():
        assert generic_csv._classify_header(header) == expected, header


def test_unit_suffix_unmatched_remains_unmatched() -> None:
    # A header with a stripped unit still not matching any alias stays unclassified, and a
    # header ending in a unit token with nothing in front of it is never stripped down to an
    # empty string.
    assert generic_csv._classify_header("Foo_Ohm") is None
    assert generic_csv._classify_header("Ohm") is None
    assert generic_csv._classify_header("Bar") is None


# --------------------------------------------------------------------------------------
# Regression tests for the 2026-12 code review (C3-C7).
# --------------------------------------------------------------------------------------


def _write(tmp_path: Path, text: str, name: str = "d.csv") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_unit_multipliers_applied(tmp_path: Path) -> None:  # C3
    path = _write(tmp_path, "Frequency_kHz,Real_kOhm,Imag_mOhm\n1,2,-3000\n10,1,-300\n")
    spec = generic_csv.read(path)
    assert_allclose(spec.f, [1e3, 1e4])
    assert_allclose(spec.z.real, [2e3, 1e3])
    assert_allclose(spec.z.imag, [-3.0, -0.3])


def test_bracketed_units_applied(tmp_path: Path) -> None:  # C3
    path = _write(tmp_path, "Frequency (MHz),Z' (kΩ),Z'' (Ω)\n1,2,-5\n2,1,-4\n")
    spec = generic_csv.read(path)
    assert_allclose(spec.f, [1e6, 2e6])
    assert_allclose(spec.z.real, [2e3, 1e3])


def test_unknown_unit_is_refused(tmp_path: Path) -> None:  # C3
    path = _write(tmp_path, "Frequency_THz,Real_Ohm,Imag_Ohm\n1,2,-5\n2,1,-4\n")
    with pytest.raises(ColumnMappingError, match="THz"):
        generic_csv.read(path)


def test_unrelated_suffix_column_is_not_refused(tmp_path: Path) -> None:  # C3 guard
    path = _write(tmp_path, "Frequency_Hz,Real_Ohm,Imag_Ohm,Phase_Error\n1,2,-5,0\n2,1,-4,0\n")
    assert generic_csv.read(path).n == 2


def test_phase_unit_from_header_beats_heuristic(tmp_path: Path) -> None:  # C4
    path = _write(tmp_path, "Frequency,|Z|,Phase (deg)\n1,10,-3\n10,10,-2\n")
    spec = generic_csv.read(path)
    assert spec.metadata["phase_unit_detected"] == "deg"
    assert_allclose(np.angle(spec.z, deg=True), [-3.0, -2.0])
    assert not spec.metadata.get("warnings")


def test_phase_heuristic_warns(tmp_path: Path) -> None:  # C4
    path = _write(tmp_path, "Frequency,|Z|,Phase\n1,10,-0.5\n10,10,-0.2\n")
    spec = generic_csv.read(path)
    assert spec.metadata["phase_unit_detected"] == "rad"
    assert any("Phase unit" in w for w in spec.metadata["warnings"])


def test_semicolon_decimal_comma(tmp_path: Path) -> None:  # C5
    path = _write(tmp_path, "Frequency;Re(Z);Im(Z)\n1000;12,5;-150,2\n2000;8,3;-15,0\n")
    spec = generic_csv.read(path)
    assert_allclose(spec.f, [1000.0, 2000.0])
    assert_allclose(spec.z.real, [12.5, 8.3])
    assert_allclose(spec.z.imag, [-150.2, -15.0])


def test_quoted_headers_and_cells(tmp_path: Path) -> None:  # C5
    text = '"Frequency","Re(Z)","Im(Z)"\n"1000","12.5","-150.2"\n"2000","8.3","-15"\n'
    path = _write(tmp_path, text)
    spec = generic_csv.read(path)
    assert_allclose(spec.f, [1000.0, 2000.0])
    assert_allclose(spec.z.imag, [-150.2, -15.0])


def test_read_many_blank_line_after_header_and_footer(tmp_path: Path) -> None:  # C6
    text = "Frequency,Re(Z),Im(Z)\n\n1,1,-1\n2,1,-2\n3,1,-3\n\nTotal: 3 points\n"
    path = _write(tmp_path, text)
    assert generic_csv.read(path).n == 3
    spectra = generic_csv.read_many(path)
    assert len(spectra) == 1 and spectra[0].n == 3
    assert any("Ignored" in w for w in spectra[0].metadata["warnings"])


def test_read_many_two_sweeps_with_headers(tmp_path: Path) -> None:  # C6
    block = "Frequency,Re(Z),Im(Z)\n1,1,-1\n2,1,-2\n3,1,-3\n"
    path = _write(tmp_path, block + "\n" + block)
    assert [s.n for s in generic_csv.read_many(path)] == [3, 3]
    merged = generic_csv.read(path)
    assert any("duplicate frequency" in w for w in merged.metadata["warnings"])


def test_read_many_headerless_second_sweep_needs_three_rows(tmp_path: Path) -> None:  # C6
    head = "Frequency,Re(Z),Im(Z)\n1,1,-1\n2,1,-2\n3,1,-3\n"
    path = _write(tmp_path, head + "\n4,1,-4\n5,1,-5\n6,1,-6\n")
    assert [s.n for s in generic_csv.read_many(path)] == [3, 3]
    path2 = _write(tmp_path, head + "\n4,1,-4\n", "short.csv")
    spectra = generic_csv.read_many(path2)
    assert [s.n for s in spectra] == [3]
    assert spectra[0].metadata["warnings"]


def test_dc_and_nonfinite_rows_dropped_with_warning(tmp_path: Path) -> None:  # C7
    path = _write(tmp_path, "Frequency,Re(Z),Im(Z)\n0,1,0\n1,1,-1\n2,nan,-2\n3,1,-3\n")
    spec = generic_csv.read(path)
    assert_allclose(spec.f, [1.0, 3.0])
    assert any("Dropped 2" in w for w in spec.metadata["warnings"])
