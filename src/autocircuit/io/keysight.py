"""Reader for Keysight/Agilent impedance analyzer CSV exports (E4990A, 4294A, E4991B).

These files start with a metadata preamble of ``"Key",value`` or ``Key,value`` lines,
followed by a header row such as ``"Frequency","Trace 1","Trace 2"`` where the trace-name
cells identify the measured quantity pair. Supported combinations:

* R + X                -> ``Spectrum.from_parts`` (already R + jX)
* Z + THR/THD/THETA     -> ``Spectrum.from_polar`` (|Z| and phase in degrees)
* LS + RS               -> ``Z = RS + j * omega * LS``
* CS + RS               -> ``Z = RS - j / (omega * CS)``
* CS + D                -> ``Z = (D - j) / (omega * CS)``

Unrecognized trace-name pairs fall back to :mod:`autocircuit.io.generic_csv` heuristics.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Any

import numpy as np

from autocircuit.core.spectrum import Spectrum
from autocircuit.io import generic_csv
from autocircuit.io._common import UnitSpec, drop_invalid_rows, lookup_unit, split_unit
from autocircuit.io.errors import ColumnMappingError
from autocircuit.io.generic_csv import _parse_lines

_FREQ_UNIT_MULT = {"HZ": 1.0, "KHZ": 1e3, "MHZ": 1e6, "GHZ": 1e9}

_TRACE_ALIASES = {
    "R": "R",
    "X": "X",
    "Z": "Z",
    "THR": "THETA",
    "THD": "THETA",
    "THETA": "THETA",
    "PHASE": "THETA",
    "ANGLE": "THETA",
    "LS": "LS",
    "RS": "RS",
    "CS": "CS",
    "D": "D",
}

_COMBOS = {
    frozenset({"R", "X"}): "r_x",
    frozenset({"Z", "THETA"}): "z_theta",
    frozenset({"LS", "RS"}): "ls_rs",
    frozenset({"CS", "RS"}): "cs_rs",
    frozenset({"CS", "D"}): "cs_d",
}


def _norm_trace(name: str) -> str:
    n = re.sub(r"[^A-Za-z]", "", name).upper()
    return _TRACE_ALIASES.get(n, n)


USED_HINTS = frozenset({"freq_unit"}) | generic_csv.USED_HINTS


def _trace_unit(name: str) -> tuple[str, UnitSpec | None]:
    """Split a bracketed/suffixed unit off a trace or column name (``Z[ohm]``, ``theta[deg]``).

    The unit is only stripped when it is a recognised one, so a name such as ``Trace 1`` or
    ``Re(Z)`` is left whole.
    """
    base, unit, _ = split_unit(name)
    spec = lookup_unit(unit) if unit is not None else None
    return (base, spec) if spec is not None else (name, None)


def _scale_trace(norm: str, col: Any, spec: UnitSpec | None) -> Any:
    """Apply a header unit to a trace column (impedance, inductance, capacitance, phase)."""
    if spec is None:
        return col
    if norm in ("R", "X", "Z", "RS") and spec.kind == "ohm":
        return col * spec.mult
    if norm == "LS" and spec.kind == "henry":
        return col * spec.mult
    if norm == "CS" and spec.kind == "farad":
        return col * spec.mult
    if norm == "THETA" and spec.kind == "phase" and spec.phase_unit == "rad":
        return np.rad2deg(col)
    return col


def read(path: str | Path, **hints: Any) -> Spectrum:
    p = Path(path)
    with open(p, encoding="utf-8-sig", errors="replace", newline="") as fh:
        rows = list(csv.reader(fh))

    metadata: dict[str, Any] = {}
    header_idx: int | None = None
    trace_names: list[str] = []
    header_freq_cell = "Frequency"

    for i, row in enumerate(rows):
        cells = [c.strip() for c in row]
        if not any(cells):
            continue
        base0, _spec0 = _trace_unit(cells[0])
        if len(cells) >= 3 and base0.lower().replace(" ", "") in ("frequency", "freq"):
            header_idx = i
            trace_names = cells[1:]
            header_freq_cell = cells[0]
            break
        if len(cells) == 2:
            key = re.sub(r"[^a-z0-9_]", "", cells[0].strip().lower().replace(" ", "_"))
            if key:
                metadata[key] = cells[1].strip()

    if header_idx is None:
        # No recognizable Keysight-style header; fall back to generic CSV heuristics.
        return generic_csv.read(p, **hints)

    data_rows = [
        [c.strip() for c in row] for row in rows[header_idx + 1 :] if any(c.strip() for c in row)
    ]
    if not data_rows:
        raise ColumnMappingError(f"No data rows found after header in Keysight file {p}")

    try:
        freqs = np.asarray([float(r[0]) for r in data_rows], dtype=np.float64)
        trace_cols = [
            np.asarray([float(r[j]) for r in data_rows], dtype=np.float64)
            for j in range(1, 1 + len(trace_names))
        ]
    except (ValueError, IndexError) as exc:
        raise ColumnMappingError(
            f"Could not parse numeric data in Keysight file {p}: {exc}"
        ) from exc

    _base0, header_freq_spec = _trace_unit(header_freq_cell)
    header_freq_mult = (
        header_freq_spec.mult
        if header_freq_spec is not None and header_freq_spec.kind == "freq"
        else 1.0
    )
    if hints.get("freq_unit") is not None:
        freq_unit = str(hints["freq_unit"]).upper()
        if freq_unit not in _FREQ_UNIT_MULT:
            raise ColumnMappingError(f"Unknown freq_unit hint {freq_unit!r}")
        freqs = freqs * _FREQ_UNIT_MULT[freq_unit]
    else:
        freqs = freqs * header_freq_mult

    stripped = [_trace_unit(t) for t in trace_names]
    norm_names = [_norm_trace(base) for base, _ in stripped]
    trace_cols = [
        _scale_trace(norm, col, spec)
        for norm, col, (_, spec) in zip(norm_names, trace_cols, stripped, strict=True)
    ]
    role_by_name = dict(zip(norm_names, range(len(norm_names)), strict=True))
    combo = _COMBOS.get(frozenset(norm_names))

    metadata["trace_names"] = trace_names

    if combo is None:
        # Reconstruct just the header + data rows (skipping the metadata preamble, which
        # generic_csv does not know how to strip) and hand them to the generic CSV parser.
        fallback_lines = [",".join([header_freq_cell, *trace_names])]
        fallback_lines += [",".join(row) for row in data_rows]
        try:
            return _parse_lines(fallback_lines, p, **hints)
        except Exception as exc:
            raise ColumnMappingError(
                f"Unrecognized Keysight trace combination {trace_names!r} in {p}, and the "
                f"generic CSV fallback also failed: {exc}"
            ) from exc

    omega = 2.0 * np.pi * freqs
    with np.errstate(all="ignore"):
        if combo == "r_x":
            re_z = trace_cols[role_by_name["R"]]
            im_z = trace_cols[role_by_name["X"]]
            metadata["imag_sign_convention"] = "as-is (Keysight R/X trace pair, R + jX)"
        elif combo == "z_theta":
            z_mag = trace_cols[role_by_name["Z"]]
            phi = np.deg2rad(trace_cols[role_by_name["THETA"]])
            z_polar = z_mag * np.exp(1j * phi)
            re_z, im_z = z_polar.real, z_polar.imag
            metadata["imag_sign_convention"] = (
                "derived from magnitude and phase (degrees, Keysight Z/theta trace pair)"
            )
        elif combo == "ls_rs":
            re_z = trace_cols[role_by_name["RS"]]
            im_z = omega * trace_cols[role_by_name["LS"]]
            metadata["imag_sign_convention"] = (
                "derived: Z = RS + j*omega*LS (Keysight Ls/Rs trace pair)"
            )
        elif combo == "cs_rs":
            cs = trace_cols[role_by_name["CS"]]
            re_z = trace_cols[role_by_name["RS"]]
            im_z = -1.0 / (omega * cs)
            metadata["imag_sign_convention"] = (
                "derived: Z = RS - j/(omega*CS) (Keysight Cs/Rs trace pair)"
            )
        elif combo == "cs_d":
            cs = trace_cols[role_by_name["CS"]]
            d = trace_cols[role_by_name["D"]]
            re_z = d / (omega * cs)
            im_z = -1.0 / (omega * cs)
            metadata["imag_sign_convention"] = (
                "derived: Z = (D - j)/(omega*CS) (Keysight Cs/D trace pair)"
            )
        else:  # pragma: no cover
            raise ColumnMappingError(f"Unhandled Keysight trace combination {combo!r}")

    f_arr, (re_arr, im_arr) = drop_invalid_rows(freqs, [re_z, im_z], metadata, p)
    return Spectrum.from_parts(f_arr, re_arr, im_arr, metadata)


def read_many(path: str | Path, **hints: Any) -> list[Spectrum]:
    return [read(path, **hints)]
