"""Regression tests for the follow-up review of the code-review fixes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from autocircuit.io import read, read_many
from autocircuit.io.errors import IOFormatError
from autocircuit.web import bridge

# -- Format identification: a weak content guess must not block the generic reader ----------


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_csv_with_a_date_column_is_read(tmp_path: Path) -> None:
    rows = "\n".join(
        f"2024-05-01,{f},{10.0 + i},{-1.0 - i}" for i, f in enumerate((1, 10, 100, 1000))
    )
    path = _write(tmp_path, "data.csv", f"Date,Frequency,Z',Z''\n{rows}\n")
    # The leading "Date," makes the sniffer try Keysight; whichever reader takes it, the file
    # must be read rather than refused.
    spectrum = read(path)
    assert np.allclose(spectrum.f, [1, 10, 100, 1000])
    assert np.allclose(spectrum.z.real, [10.0, 11.0, 12.0, 13.0])
    assert len(read_many(path)) == 1


def test_csv_with_a_free_text_hash_comment_falls_back_to_generic(tmp_path: Path) -> None:
    rows = "\n".join(f"{f},{10.0 + i},{-1.0 - i}" for i, f in enumerate((1, 10, 100, 1000)))
    path = _write(
        tmp_path, "data.csv", f"# measured S11 in RI form, then converted\nf,Z',Z''\n{rows}\n"
    )
    assert read(path).metadata["format"] == "generic_csv"


def test_broken_touchstone_by_extension_still_raises(tmp_path: Path) -> None:
    path = _write(tmp_path, "broken.s1p", "# GHZ S MA R 50\n1.0 not_a_number\n")
    with pytest.raises(IOFormatError, match="touchstone"):
        read(path)


def test_broken_touchstone_by_option_line_still_raises(tmp_path: Path) -> None:
    path = _write(tmp_path, "broken.txt", "# GHZ S MA R 50\n1.0 not_a_number\n")
    with pytest.raises(IOFormatError, match="touchstone"):
        read(path)


# -- Area-normalised impedance headers --------------------------------------------------------


@pytest.mark.parametrize(
    "unit", ["Ohm cm2", "ohm*cm^2", "Ω·cm²", "kOhm cm2"]
)
def test_area_normalised_impedance_headers_are_read(tmp_path: Path, unit: str) -> None:
    rows = "\n".join(f"{f},{10.0 + i},{-1.0 - i}" for i, f in enumerate((1, 10, 100, 1000)))
    path = _write(tmp_path, "cell.csv", f"Frequency (Hz),Z' ({unit}),Z'' ({unit})\n{rows}\n")
    spectrum = read(path)
    scale = 1e3 if unit.startswith("k") else 1.0
    assert np.allclose(spectrum.z.real, scale * np.array([10.0, 11.0, 12.0, 13.0]))
    assert any("area-normalised" in w for w in spectrum.metadata["warnings"])


def test_unknown_unit_is_still_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "bad.csv", "Frequency (THz),Z',Z''\n1,2,3\n10,2,3\n100,2,3\n")
    with pytest.raises(IOFormatError, match="THz"):
        read(path)


# -- Bridge: only the payload's own missing keys are renamed ----------------------------------


def test_missing_payload_key_is_named() -> None:
    def op(payload: dict[str, Any]) -> Any:
        return payload["spectrum"]

    wrapped = bridge._naming_missing_keys("demo", op)
    with pytest.raises(ValueError, match="missing the required payload key 'spectrum'"):
        wrapped({})


def test_inner_key_error_is_not_relabelled() -> None:
    registry: dict[str, int] = {}

    def op(payload: dict[str, Any]) -> Any:
        return registry[payload["code"]]

    wrapped = bridge._naming_missing_keys("demo", op)
    with pytest.raises(KeyError) as info:
        wrapped({"code": "Q"})
    assert not isinstance(info.value, ValueError)
    assert info.value.args == ("Q",)


def test_wrapped_payload_get_still_defaults() -> None:
    def op(payload: dict[str, Any]) -> Any:
        return payload.get("pool", "auto"), "pool" in payload

    assert bridge._naming_missing_keys("demo", op)({}) == ("auto", False)
