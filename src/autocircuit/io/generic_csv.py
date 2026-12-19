"""Generic delimited-text reader (CSV/TSV/whitespace) for impedance spectra.

Handles comma-, semicolon-, tab-, and whitespace-separated files, with or without a header
row. Column roles (frequency, real/imag or magnitude/phase) are inferred from header text
using case/space/punctuation-insensitive alias matching; when no header is present the
caller must supply positional hints (``col_f``, ``col_re``, ``col_im``, ``col_mag``,
``col_phase``).
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from autocircuit.core.spectrum import Spectrum
from autocircuit.io._common import (
    UnitSpec,
    add_warning,
    drop_invalid_rows,
    looks_like_unit,
    lookup_unit,
    split_unit,
    unknown_unit_error,
)
from autocircuit.io.errors import ColumnMappingError

# --------------------------------------------------------------------------------------
# Low-level text helpers (also reused by autocircuit.io.zview).
# --------------------------------------------------------------------------------------

_COMMENT_CHARS = ("#", "%", "!")


def _read_raw_lines(path: Path) -> list[str]:
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        return [line.rstrip("\r\n") for line in fh.readlines()]


def _is_comment_or_blank(line: str) -> bool:
    s = line.strip()
    return not s or s[0] in _COMMENT_CHARS


def _detect_delimiter(sample_lines: list[str]) -> str:
    """Guess the field delimiter from a handful of representative lines.

    Tries tab, semicolon and comma (in that order) and accepts the first one that yields a
    consistent column count (> 1) across all sampled lines that contain it. Semicolon is tried
    before comma so that ``;``-delimited files with decimal commas are not split on the decimal
    commas. Falls back to "whitespace splitting" (returned as a single space, handled
    specially by :func:`_split_line`).
    """
    non_empty = [line for line in sample_lines if line.strip()]
    for delim in ("\t", ";", ","):
        counts = {len(_split_line(line, delim)) for line in non_empty}
        counts.discard(1)
        if len(counts) == 1:
            return delim
    return " "


def _split_line(line: str, delimiter: str) -> list[str]:
    """Split one line into stripped, unquoted fields (the ``csv`` module handles quotes)."""
    s = line.strip()
    if delimiter == " ":
        return [t.strip('"') for t in re.split(r"\s+", s)] if s else []
    try:
        rows = list(csv.reader([s], delimiter=delimiter, skipinitialspace=True))
    except csv.Error:
        return [tok.strip() for tok in s.split(delimiter)]
    return [tok.strip() for tok in rows[0]] if rows else []


def _try_float(tok: str) -> float | None:
    try:
        return float(tok)
    except ValueError:
        return None


def _to_float(tok: str, decimal_comma: bool) -> float | None:
    """Parse a number; with ``decimal_comma`` also accept ``1,5`` for 1.5."""
    v = _try_float(tok)
    if v is None and decimal_comma and "," in tok:
        v = _try_float(tok.replace(",", "."))
    return v


# --------------------------------------------------------------------------------------
# Header alias tables.
# --------------------------------------------------------------------------------------

_PRIME_MAP = {
    "′": "'",  # prime
    "″": "''",  # double prime
    "‘": "'",
    "’": "'",
    "“": "''",
    "”": "''",
    "`": "'",
    '"': "''",
}


def _canon(raw: str) -> str:
    """Canonicalize a header token for alias matching: lowercase, unify quote/prime glyphs,
    then strip everything but letters, digits, apostrophes, and a leading minus sign."""
    s = raw.strip().lower()
    for src, dst in _PRIME_MAP.items():
        s = s.replace(src, dst)
    s = re.sub(r"[^a-z0-9'\-]", "", s)
    return s


_FREQ_ALIASES = ["freq", "frequency", "f", "hz", "f(hz)", "frequency (hz)", "frequency_hz"]
_OMEGA_ALIASES = ["omega", "w", "rad/s"]
_REAL_ALIASES = ["re(z)", "z'", "zre", "real", "zr", "resistance", "r", "re_z_ohm", "re_z"]
# Z'' is Im(Z) (ZView convention, Z = Z' + jZ''), read as-is. An explicit leading minus
# (-Z'', -Im(Z), ...) marks the column as -Im(Z) and it is negated.
_IMAG_ALIASES = ["im(z)", "z''", "zim", "imag", "zi", "reactance", "x", "im_z_ohm", "im_z"]
_IMAG_NEGATED_ALIASES = [
    "-im(z)", "-z''", "-zim", "-imag", "-zi", "-x", "-im_z_ohm", "-im_z",
]  # fmt: skip
_MAG_ALIASES = ["|z|", "z", "zmod", "mag", "magnitude", "abs(z)"]
_PHASE_ALIASES = ["phase", "theta", "phi", "ang", "angle", "deg"]

_FREQ_SET = {_canon(a) for a in _FREQ_ALIASES}
_OMEGA_SET = {_canon(a) for a in _OMEGA_ALIASES}
_REAL_SET = {_canon(a) for a in _REAL_ALIASES}
_IMAG_SET = {_canon(a) for a in _IMAG_ALIASES}
_IMAG_NEGATED_SET = {_canon(a) for a in _IMAG_NEGATED_ALIASES}
_MAG_SET = {_canon(a) for a in _MAG_ALIASES}
_PHASE_SET = {_canon(a) for a in _PHASE_ALIASES}


# Glued unit suffixes ("frequencykhz") are a last-resort fallback, never folded into `_canon`
# itself. Longest first, so "kohm" is tried before a bare "ohm".
_UNIT_SUFFIXES = tuple(
    sorted(["mohm", "kohm", "ohms", "ohm", "ghz", "khz", "mhz", "hz", "deg", "rad"], key=len)[::-1]
)


@dataclass(frozen=True)
class _Role:
    field: str
    negate: bool = False
    mult: float = 1.0
    phase_unit: str | None = None
    area_normalised: bool = False


def _classify_canon(c: str) -> tuple[str, bool] | None:
    if c in _FREQ_SET:
        return ("f", False)
    if c in _OMEGA_SET:
        return ("omega", False)
    if c in _IMAG_NEGATED_SET:
        return ("im", True)
    if c in _IMAG_SET:
        return ("im", False)
    if c in _REAL_SET:
        return ("re", False)
    if c in _MAG_SET:
        return ("mag", False)
    if c in _PHASE_SET:
        return ("phase", False)
    return None


_KIND_FOR_FIELD = {
    "f": "freq",
    "omega": "omega",
    "re": "ohm",
    "im": "ohm",
    "mag": "ohm",
    "phase": "phase",
}


def _with_unit(role: tuple[str, bool], spec: UnitSpec | None) -> _Role | None:
    field, negate = role
    if spec is None:
        return _Role(field, negate)
    if _KIND_FOR_FIELD[field] != spec.kind:
        return None  # e.g. "Real_Hz": a unit that does not belong to this column
    return _Role(field, negate, spec.mult, spec.phase_unit, spec.area_normalised)


def _parse_header(raw: str) -> _Role | None:
    """Map a header token to a :class:`_Role`, or None if unrecognised.

    A trailing unit (``Frequency_kHz``, ``Z' (mOhm)``, ``Phase [deg]``) is recognised and its
    multiplier carried in the role. An unrecognised unit on an otherwise recognised column
    (``Frequency_THz``) raises :class:`ColumnMappingError` rather than being read as the base
    unit, which would silently scale the data.
    """
    base, unit, bracketed = split_unit(raw)
    spec = lookup_unit(unit) if unit is not None else None
    if spec is not None:
        role = _classify_canon(_canon(base))
        if role is not None:
            return _with_unit(role, spec)
    role = _classify_canon(_canon(raw))
    if role is not None:
        return _Role(role[0], role[1])
    if (
        unit is not None
        and spec is None
        and looks_like_unit(unit, bracketed)
        and _classify_canon(_canon(base)) is not None
    ):
        raise unknown_unit_error(unit, raw)
    c = _canon(raw)
    alnum = re.sub(r"[^A-Za-z0-9'\-]", "", raw)
    for suffix in _UNIT_SUFFIXES:
        if len(c) > len(suffix) and c.endswith(suffix):
            role = _classify_canon(c[: -len(suffix)])
            if role is not None:
                return _with_unit(role, lookup_unit(alnum[-len(suffix) :]))
    return None


def _classify_header(raw: str) -> tuple[str, bool] | None:
    """Map a header token to (field, negate_imag), or None if unrecognised."""
    role = _parse_header(raw)
    return None if role is None else (role.field, role.negate)


# --------------------------------------------------------------------------------------
# Public reader.
# --------------------------------------------------------------------------------------

USED_HINTS = frozenset(
    {
        "delimiter",
        "has_header",
        "col_f",
        "col_re",
        "col_im",
        "col_mag",
        "col_phase",
        "negate_imag",
        "phase_unit",
    }
)


def read(path: str | Path, **hints: Any) -> Spectrum:
    """Read a generic delimited text file into a :class:`Spectrum`.

    Recognized hints:
        delimiter: explicit field delimiter override.
        has_header: force header detection on/off.
        col_f, col_re, col_im, col_mag, col_phase: 0-based positional column indices, used
            when there is no header row.
        negate_imag: force negation of the parsed imaginary/reactance column.
        phase_unit: "deg" or "rad"; overrides the header's phase unit and the heuristic.

    ``Z''`` means Im(Z) (ZView convention) and is read as-is; ``-Z''`` / ``-Im(Z)`` hold
    -Im(Z) and are negated. Unit suffixes in headers (``kHz``, ``kOhm``, ``deg``) are applied.
    """
    p = Path(path)
    raw_lines = _read_raw_lines(p)
    return _parse_lines(raw_lines, p, **hints)


def _is_header_row(tokens: list[str], decimal_comma: bool) -> bool:
    return not all(_to_float(t, decimal_comma) is not None for t in tokens)


def read_many(path: str | Path, **hints: Any) -> list[Spectrum]:
    """Read a file that may hold several sweeps, separated by blank-line runs.

    A block of lines is a separate sweep only if it has its own header row or at least three
    numeric rows. A header followed by a blank line takes the next block as its data, and a
    trailing footer is dropped with a warning. A single-sweep file is ``[read(path)]``.
    """
    p = Path(path)
    raw_lines = _read_raw_lines(p)
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in raw_lines:
        if not line.strip():
            if current:
                blocks.append(current)
                current = []
            continue
        if not _is_comment_or_blank(line):
            current.append(line)
    if current:
        blocks.append(current)
    if len(blocks) <= 1:
        return [_parse_lines(raw_lines, p, **hints)]

    delimiter = hints.get("delimiter")
    if delimiter is None:
        delimiter = _detect_delimiter([ln for b in blocks for ln in b][:20])
    decimal_comma = delimiter != ","
    has_header_hint = hints.get("has_header")

    def first_numeric(line: str) -> bool:
        toks = _split_line(line, delimiter)
        return bool(toks) and _to_float(toks[0], decimal_comma) is not None

    sweeps: list[list[str]] = []
    last_header: str | None = None
    awaiting: str | None = None
    dropped_blocks = 0
    for block in blocks:
        first = _split_line(block[0], delimiter)
        if has_header_hint is None:
            is_header = _is_header_row(first, decimal_comma)
        else:
            is_header = bool(has_header_hint)
        if is_header:
            rows = block[1:]
            if not rows:
                awaiting = block[0]
            elif any(first_numeric(r) for r in rows):
                last_header, awaiting = block[0], None
                sweeps.append(block)
            else:
                dropped_blocks += 1
            continue
        if awaiting is not None:
            sweeps.append([awaiting, *block])
            last_header, awaiting = awaiting, None
        elif not sweeps:
            sweeps.append(block)
        elif len(block) >= 3:
            sweeps.append(([last_header] if last_header else []) + block)
        else:
            dropped_blocks += 1
    if awaiting is not None and sweeps:
        dropped_blocks += 1
    if not sweeps:
        return [_parse_lines(raw_lines, p, **hints)]

    parsed_hints = dict(hints, delimiter=delimiter)
    spectra = [_parse_lines(sweep, p, **parsed_hints) for sweep in sweeps]
    if dropped_blocks:
        for spec in spectra:
            add_warning(
                spec.metadata,
                f"Ignored {dropped_blocks} block(s) that were neither a sweep with its own "
                "header nor at least 3 numeric rows (footer or stray text).",
            )
    return spectra


def _parse_lines(raw_lines: list[str], p: Path, **hints: Any) -> Spectrum:
    data_lines = [ln for ln in raw_lines if not _is_comment_or_blank(ln)]
    if not data_lines:
        raise ColumnMappingError(f"No data found in {p}")

    delimiter = hints.get("delimiter")
    if delimiter is None:
        delimiter = _detect_delimiter(data_lines[:20])
    decimal_comma = delimiter != ","

    first_tokens = _split_line(data_lines[0], delimiter)
    has_header = hints.get("has_header")
    if has_header is None:
        has_header = _is_header_row(first_tokens, decimal_comma)

    negate_imag_hint = hints.get("negate_imag")
    column_roles: list[_Role | None]

    if has_header:
        header_tokens = first_tokens
        column_roles = [_parse_header(t) for t in header_tokens]
        body_lines = data_lines[1:]
        detected_headers: list[str] = header_tokens
    else:
        body_lines = data_lines
        detected_headers = first_tokens
        n_cols = len(first_tokens)
        col_f = hints.get("col_f", 0)
        col_re = hints.get("col_re")
        col_im = hints.get("col_im")
        col_mag = hints.get("col_mag")
        col_phase = hints.get("col_phase")
        column_roles = [None] * n_cols

        if col_mag is not None or col_phase is not None:
            if col_mag is None or col_phase is None:
                raise ColumnMappingError(
                    "Both col_mag and col_phase must be given together for positional "
                    f"magnitude/phase mode (file {p} has no header row)."
                )
            positional_roles = (
                (col_f, _Role("f")),
                (col_mag, _Role("mag")),
                (col_phase, _Role("phase")),
            )
            for idx, pos_role in positional_roles:
                if idx >= n_cols:
                    raise ColumnMappingError(
                        f"Column index {idx} out of range for a {n_cols}-column file {p}"
                    )
                column_roles[idx] = pos_role
        else:
            if col_re is None:
                col_re = 1
            if col_im is None:
                col_im = 2
            if n_cols <= max(col_f, col_re, col_im):
                raise ColumnMappingError(
                    f"Positional column indices out of range for a {n_cols}-column file {p} "
                    f"(col_f={col_f}, col_re={col_re}, col_im={col_im}); this file has no "
                    "header row, so pass col_f/col_re/col_im or col_mag/col_phase hints "
                    "explicitly."
                )
            column_roles[col_f] = _Role("f")
            column_roles[col_re] = _Role("re")
            column_roles[col_im] = _Role("im", bool(negate_imag_hint))

    idx_by_field: dict[str, int] = {}
    role_by_field: dict[str, _Role] = {}
    imag_negate = False
    for idx, role in enumerate(column_roles):
        if role is None:
            continue
        if role.field not in idx_by_field:
            idx_by_field[role.field] = idx
            role_by_field[role.field] = role
            if role.field == "im":
                imag_negate = role.negate
    if negate_imag_hint is not None:
        imag_negate = bool(negate_imag_hint)

    if "f" in idx_by_field:
        freq_idx = idx_by_field["f"]
        freq_is_omega = False
    elif "omega" in idx_by_field:
        freq_idx = idx_by_field["omega"]
        freq_is_omega = True
    else:
        raise ColumnMappingError(
            f"Could not find a frequency column in {p}. Detected headers: {detected_headers!r}"
        )

    has_re_im = "re" in idx_by_field and "im" in idx_by_field
    has_mag_phase = "mag" in idx_by_field and "phase" in idx_by_field
    if not has_re_im and not has_mag_phase:
        raise ColumnMappingError(
            "Could not map impedance columns (need both real+imag or magnitude+phase "
            f"columns). Detected headers: {detected_headers!r}"
        )

    field_a, field_b = ("re", "im") if has_re_im else ("mag", "phase")
    idx_a, idx_b = idx_by_field[field_a], idx_by_field[field_b]
    needed = max(freq_idx, idx_a, idx_b)
    freqs: list[float] = []
    col_a: list[float] = []
    col_b: list[float] = []
    for line in body_lines:
        tokens = _split_line(line, delimiter)
        if len(tokens) <= needed:
            continue
        f_val = _to_float(tokens[freq_idx], decimal_comma)
        a = _to_float(tokens[idx_a], decimal_comma)
        b = _to_float(tokens[idx_b], decimal_comma)
        if f_val is None or a is None or b is None:
            continue
        freqs.append(f_val)
        col_a.append(a)
        col_b.append(b)

    if not freqs:
        raise ColumnMappingError(f"No parsable data rows found in {p}")

    f_arr: NDArray[np.float64] = np.asarray(freqs, dtype=np.float64)
    a_arr: NDArray[np.float64] = np.asarray(col_a, dtype=np.float64)
    b_arr: NDArray[np.float64] = np.asarray(col_b, dtype=np.float64)

    metadata: dict[str, Any] = {
        "delimiter": "whitespace" if delimiter == " " else delimiter,
        "header_detected": bool(has_header),
    }

    f_arr = f_arr / (2.0 * np.pi) if freq_is_omega else f_arr * role_by_field["f"].mult
    a_arr = a_arr * role_by_field[field_a].mult
    if has_re_im:
        b_arr = b_arr * role_by_field["im"].mult
        if imag_negate:
            b_arr = -b_arr

    if any(r.area_normalised for r in role_by_field.values()):
        add_warning(
            metadata,
            "Impedance columns are area-normalised (ohm times an area); they were read "
            "unscaled, so every fitted resistance, capacitance and inductance is per that area.",
        )

    f_arr, (a_arr, b_arr) = drop_invalid_rows(f_arr, [a_arr, b_arr], metadata, p)
    if np.unique(f_arr).size < f_arr.size:
        add_warning(
            metadata,
            f"{f_arr.size - np.unique(f_arr).size} duplicate frequency value(s) in {p}: the "
            "file may hold several sweeps merged into one (use read_many to split them).",
        )

    if has_re_im:
        metadata["imag_sign_convention"] = (
            "negated (header or hint marked the column as -Im(Z))"
            if imag_negate
            else "as-is (column already gives signed Im(Z))"
        )
        return Spectrum.from_parts(f_arr, a_arr, b_arr, metadata)

    phase_unit = hints.get("phase_unit")
    header_unit = role_by_field["phase"].phase_unit
    if phase_unit is not None:
        degrees = str(phase_unit).lower().startswith("deg")
    elif header_unit is not None:
        degrees = header_unit == "deg"
    else:
        degrees = bool(np.any(np.abs(b_arr) > 3.2))
        add_warning(
            metadata,
            "Phase unit not stated in the header; guessed "
            f"{'degrees' if degrees else 'radians'} from the values (|phase| > 3.2 means "
            "degrees). Pass phase_unit='deg' or 'rad', or put the unit in the header.",
        )
    phase_deg = b_arr if degrees else np.rad2deg(b_arr)
    metadata["imag_sign_convention"] = "derived from magnitude and phase"
    metadata["phase_unit_detected"] = "deg" if degrees else "rad"
    return Spectrum.from_polar(f_arr, a_arr, phase_deg, metadata)
