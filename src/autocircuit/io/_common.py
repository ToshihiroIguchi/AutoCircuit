"""Helpers shared by the readers: unit parsing, warnings and bad-row removal."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

from autocircuit.io.errors import ColumnMappingError

# --------------------------------------------------------------------------------------
# Warnings
# --------------------------------------------------------------------------------------


def add_warning(metadata: dict[str, Any], message: str) -> None:
    """Append ``message`` to ``metadata["warnings"]`` (a list of strings), once."""
    warnings = metadata.setdefault("warnings", [])
    if message not in warnings:
        warnings.append(message)


def drop_invalid_rows(
    f: NDArray[np.float64],
    columns: list[NDArray[np.float64]],
    metadata: dict[str, Any],
    source: object,
) -> tuple[NDArray[np.float64], list[NDArray[np.float64]]]:
    """Drop rows whose frequency is not strictly positive or any value is not finite.

    A single DC (f = 0) row or a ``nan`` cell should not reject a whole file. The number of
    dropped rows is recorded in ``metadata["warnings"]``. Raises if nothing is left.
    """
    mask = np.isfinite(f) & (f > 0.0)
    for col in columns:
        mask &= np.isfinite(col)
    n_bad = int(mask.size - np.count_nonzero(mask))
    if n_bad == 0:
        return f, columns
    if not mask.any():
        raise ColumnMappingError(
            f"No usable rows in {source}: every row has a non-positive frequency or a "
            "non-finite value"
        )
    add_warning(
        metadata,
        f"Dropped {n_bad} of {mask.size} row(s) with frequency <= 0 or a non-finite value.",
    )
    return f[mask], [col[mask] for col in columns]


# --------------------------------------------------------------------------------------
# Units
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class UnitSpec:
    kind: str  # "freq", "ohm", "phase", "omega", "henry", "farad"
    mult: float = 1.0
    phase_unit: str | None = None  # "deg" or "rad" when kind == "phase"
    area_normalised: bool = False  # an ohm unit times an area (``Ohm cm2``), read unscaled


_PREFIX = {
    "": 1.0, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "m": 1e-3, "u": 1e-6, "µ": 1e-6, "μ": 1e-6,
}  # fmt: skip
_PREFIX_SMALL = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "": 1.0}
_OHM_RE = re.compile(r"^([kKMGmuµμ]?)(?i:ohms?|Ω|Ω)$")
_HZ_RE = re.compile(r"^([kKMGm]?)(?i:hz)$")
# An area-specific impedance (``Ohm cm2``, ``Ω·cm²``, ``ohm*cm^2``, ``kOhm m2``). The area
# factor is a constant the spectrum cannot contain (geometry is out of scope), so the values are
# read with only the ohm prefix applied, and the reader records that they are per-area.
_OHM_AREA_RE = re.compile(
    r"^([kKMGmuµμ]?)(?i:ohms?|Ω|Ω)\s*[\*·.x]?\s*(?i:[mcµμu]?m)\s*(?:\^?2|²)$"
)
_HENRY_RE = re.compile(r"^([pnuµμm]?)H$")
_FARAD_RE = re.compile(r"^([pnuµμm]?)F$")


def lookup_unit(unit: str) -> UnitSpec | None:
    """Interpret a unit string such as ``kHz``, ``mOhm``, ``deg``; None if not recognised."""
    u = unit.strip()
    if not u:
        return None
    low = u.lower()
    if low in ("deg", "degs", "degree", "degrees", "°"):
        return UnitSpec("phase", 1.0, "deg")
    if low in ("rad", "radian", "radians"):
        return UnitSpec("phase", 1.0, "rad")
    if low in ("rad/s", "rads"):
        return UnitSpec("omega")
    m = _HZ_RE.match(u)
    if m:
        prefix = m.group(1)
        if u == "mhz":  # all-lowercase is overwhelmingly a lowercased MHz
            return UnitSpec("freq", 1e6)
        return UnitSpec("freq", _PREFIX[prefix])
    m = _OHM_RE.match(u)
    if m:
        return UnitSpec("ohm", _PREFIX[m.group(1)])
    m = _OHM_AREA_RE.match(u)
    if m:
        return UnitSpec("ohm", _PREFIX[m.group(1)], area_normalised=True)
    m = _HENRY_RE.match(u)
    if m:
        return UnitSpec("henry", _PREFIX_SMALL[m.group(1)])
    m = _FARAD_RE.match(u)
    if m:
        return UnitSpec("farad", _PREFIX_SMALL[m.group(1)])
    return None


_BRACKET_RE = re.compile(r"^(?P<base>.*?)[\s_]*[\[\(]\s*(?P<unit>[^\[\]\(\)]*?)\s*[\]\)]\s*$")
_TOKEN_RE = re.compile(r"^(?P<base>.*?)[\s_/]+(?P<unit>[A-Za-zΩΩµμ°]+)\s*$")


def split_unit(name: str) -> tuple[str, str | None, bool]:
    """Split a trailing unit off a column name.

    Returns ``(base, unit, bracketed)``; ``unit`` is None when no candidate was found. A
    bracketed group (``Frequency[Hz]``, ``Z (kOhm)``) or a trailing ``_``/space/``/``
    separated token (``Real_kOhm``, ``Re(Z)/Ohm``) is a candidate; whether it is a real unit
    is decided by :func:`lookup_unit`.
    """
    s = name.strip()
    m = _BRACKET_RE.match(s)
    if m and m.group("base"):
        return m.group("base"), m.group("unit"), True
    m = _TOKEN_RE.match(s)
    if m and m.group("base"):
        return m.group("base"), m.group("unit"), False
    return s, None, False


_UNIT_LIKE_RE = re.compile(r"(?i)(hz|ohms?|Ω|Ω)$")


def looks_like_unit(unit: str, bracketed: bool) -> bool:
    """Whether an unrecognised trailing token should be refused as an unknown unit."""
    if bracketed:
        return 0 < len(unit) <= 10
    return bool(_UNIT_LIKE_RE.search(unit))


def unknown_unit_error(unit: str, header: str) -> ColumnMappingError:
    return ColumnMappingError(
        f"Unrecognised unit {unit!r} in column header {header!r}. Supported: Hz/kHz/MHz/GHz "
        "for frequency, mOhm/Ohm/kOhm/MOhm for impedance, deg/rad for phase. Rescale the "
        "column or rename the header."
    )
