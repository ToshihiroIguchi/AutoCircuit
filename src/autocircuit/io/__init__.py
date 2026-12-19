"""Data I/O for AutoCircuit: readers/writers translating instrument file formats to/from the
common :class:`autocircuit.core.spectrum.Spectrum` contract.

Public API:
    read(path, *, format=None, **hints) -> Spectrum
    read_many(path, *, format=None, **hints) -> list[Spectrum]
    write_csv(spectrum, path) -> None
    write_zview(spectrum, path) -> None
    REGISTRY: dict[str, module] mapping format name -> reader module.

When ``format`` is not given, :func:`read` sniffs it: first from the file extension, then by
inspecting the first ~40 lines of content. If no candidate reader succeeds, it raises
:class:`autocircuit.io.errors.UnsupportedFormatError` listing every format that was tried and
why it failed.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from autocircuit.core.spectrum import Spectrum
from autocircuit.io import _common, biologic, gamry, generic_csv, keysight, touchstone, zview
from autocircuit.io.errors import IOFormatError, UnsupportedFormatError
from autocircuit.io.writers import write_csv, write_zview

__all__ = [
    "REGISTRY",
    "read",
    "read_many",
    "write_csv",
    "write_zview",
]

REGISTRY: dict[str, Any] = {
    "generic_csv": generic_csv,
    "zview": zview,
    "touchstone": touchstone,
    "keysight": keysight,
    "gamry": gamry,
    "biologic": biologic,
}

_TOUCHSTONE_EXT_RE = re.compile(r"\.[syz]\d+p$", re.IGNORECASE)


def _read_head(path: Path, n_lines: int = 40) -> str:
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as fh:
            lines = []
            for _ in range(n_lines):
                line = fh.readline()
                if not line:
                    break
                lines.append(line)
        return "".join(lines)
    except OSError:
        return ""


def _sniff_candidates(path: Path) -> list[str]:
    """Order candidate format names to try: extension-based hints first, then content."""
    ext = path.suffix.lower()
    candidates: list[str] = []

    def add(name: str) -> None:
        if name not in candidates:
            candidates.append(name)

    if _TOUCHSTONE_EXT_RE.match(ext):
        add("touchstone")
    if ext == ".z":
        add("zview")
    if ext == ".dta":
        add("gamry")
    if ext == ".mpt":
        add("biologic")

    head = _read_head(path)
    lower_no_space = head.lower().replace(" ", "")

    if re.search(r"^\s*#.*\b(s|z|y)\b.*\b(ri|ma|db)\b", head, re.IGNORECASE | re.MULTILINE):
        add("touchstone")
    if "freq(hz)" in lower_no_space and "z'" in lower_no_space:
        add("zview")
    if re.search(r'^"?(title|date|trace\s*\d+)"?\s*[,:]', head, re.IGNORECASE | re.MULTILINE):
        add("keysight")
    if head.lstrip().startswith("EXPLAIN") or "ZCURVE\tTABLE" in head:
        add("gamry")
    if head.startswith("EC-Lab ASCII FILE"):
        add("biologic")
    add("generic_csv")  # always the last-resort, most permissive candidate
    return candidates


_OPTION_TOKENS = frozenset(
    {"HZ", "KHZ", "MHZ", "GHZ", "S", "Y", "Z", "G", "H", "MA", "DB", "RI", "R"}
)


def _is_touchstone_option_line(line: str) -> bool:
    """A Touchstone option line (``# GHZ S MA R 50``): every token is from the option
    vocabulary or is the reference resistance, and a parameter and a data format are named.
    A free-text ``#`` comment that merely mentions S and RI does not qualify."""
    s = line.strip()
    if not s.startswith("#"):
        return False
    tokens = s[1:].upper().split()
    if not tokens:
        return False
    for i, tok in enumerate(tokens):
        if tok in _OPTION_TOKENS:
            continue
        if i > 0 and tokens[i - 1] == "R":
            try:
                float(tok)
            except ValueError:
                return False
            continue
        return False
    return bool({"S", "Y", "Z", "G", "H"} & set(tokens)) and bool(
        {"MA", "DB", "RI"} & set(tokens)
    )


def _identified(path: Path) -> set[str]:
    """Formats the file is *positively* identified as: by extension, or by a signature line
    no other format writes. A weaker content guess (a ``Date,`` line read as Keysight, a
    ``#`` comment read as a Touchstone option line) does not count, so a plain CSV that merely
    resembles another format still falls back to the generic reader when that guess fails.
    """
    ext = path.suffix.lower()
    strong: set[str] = set()
    if _TOUCHSTONE_EXT_RE.match(ext):
        strong.add("touchstone")
    if ext == ".z":
        strong.add("zview")
    if ext == ".dta":
        strong.add("gamry")
    if ext == ".mpt":
        strong.add("biologic")
    head = _read_head(path)
    if any(_is_touchstone_option_line(line) for line in head.splitlines()):
        strong.add("touchstone")
    if head.lstrip().startswith("EXPLAIN") or "ZCURVE\tTABLE" in head:
        strong.add("gamry")
    if head.startswith("EC-Lab ASCII FILE"):
        strong.add("biologic")
    return strong


def _finalize(spectrum: Spectrum, path: Path, format_name: str) -> Spectrum:
    spectrum.metadata.setdefault("source_path", str(path))
    spectrum.metadata.setdefault("format", format_name)
    return spectrum


def _warn_unused_hints(spectrum: Spectrum, format_name: str, hints: dict[str, Any]) -> None:
    """Record a warning for every hint the chosen reader does not use (it would otherwise be
    silently ignored, e.g. ``negate_imag`` passed with a Touchstone file)."""
    used = getattr(REGISTRY[format_name], "USED_HINTS", None)
    if used is None:
        return
    for key, value in hints.items():
        if value is not None and key not in used:
            _common.add_warning(
                spectrum.metadata,
                f"Hint {key!r} was ignored: the {format_name} reader does not use it.",
            )


def _strong_failure(attempts: list[tuple[str, Exception]], p: Path) -> Exception:
    """The error to raise when every positively identified reader failed.

    A single identified reader's own error is surfaced as is: falling through to the
    permissive generic reader would silently misread, say, a Touchstone file's S11
    magnitude/angle as Re/Im.
    """
    if len(attempts) == 1:
        name, exc = attempts[0]
        if isinstance(exc, IOFormatError):
            return type(exc)(f"{p} looks like a {name} file but could not be read: {exc}")
        return exc
    tried = "; ".join(f"{name}: {exc}" for name, exc in attempts)
    return UnsupportedFormatError(f"Could not read {p} as any format it was identified as. {tried}")


def read(path: str | Path, *, format: str | None = None, **hints: Any) -> Spectrum:
    """Read a single impedance spectrum from ``path``.

    If ``format`` is None, the format is sniffed from the file extension and then, if that is
    ambiguous, from the first ~40 lines of content. A format identified positively (by
    extension or a signature line only that format writes) that fails to parse raises its own
    error; a weaker content guess that fails falls back to the generic CSV reader. Extra
    keyword arguments are forwarded as column-mapping/parsing hints to the selected reader
    module; a hint the reader does not use is reported in ``metadata["warnings"]``.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(p)

    if format is not None:
        if format not in REGISTRY:
            raise UnsupportedFormatError(
                f"Unknown format {format!r}; known formats: {sorted(REGISTRY)}"
            )
        spectrum = REGISTRY[format].read(p, **hints)
        _warn_unused_hints(spectrum, format, hints)
        return _finalize(spectrum, p, format)

    candidates = _sniff_candidates(p)
    identified = _identified(p)
    attempts: list[tuple[str, Exception]] = []
    for name in candidates:
        strong_attempts = [(n, e) for n, e in attempts if n in identified]
        if name == "generic_csv" and strong_attempts:
            raise _strong_failure(strong_attempts, p)
        try:
            spectrum = REGISTRY[name].read(p, **hints)
        except Exception as exc:  # noqa: BLE001 - collected for the diagnostic message below
            attempts.append((name, exc))
            continue
        _warn_unused_hints(spectrum, name, hints)
        return _finalize(spectrum, p, name)

    strong = [(n, e) for n, e in attempts if n in identified]
    if strong:
        raise _strong_failure(strong, p)
    tried = "; ".join(f"{n}: {e}" for n, e in attempts)
    raise UnsupportedFormatError(
        f"Could not determine the file format of {p}. Tried: {tried}"
    )


def read_many(path: str | Path, *, format: str | None = None, **hints: Any) -> list[Spectrum]:
    """Read all sweeps from ``path`` into a list of :class:`Spectrum` objects.

    Most formats hold a single sweep, in which case this is equivalent to ``[read(path)]``.
    Formats that support multiple sweeps per file (e.g. concatenated generic CSV blocks)
    expose their own ``read_many`` in the reader module, used automatically here. Format
    identification follows the same rule as :func:`read`.
    """
    p = Path(path)
    if not p.exists():
        # Checked here as well as in read(), or every reader fails on the open and the caller is
        # told the format could not be determined -- which sends whoever reads that message
        # looking at the file's contents rather than at its name.
        raise FileNotFoundError(p)
    candidates = [format] if format is not None else _sniff_candidates(p)
    identified = _identified(p) if format is None else set()

    attempts: list[tuple[str, Exception]] = []
    for name in candidates:
        strong_attempts = [(n, e) for n, e in attempts if n in identified]
        if name == "generic_csv" and strong_attempts:
            raise _strong_failure(strong_attempts, p)
        module = REGISTRY.get(name)
        if module is None:
            attempts.append((name, UnsupportedFormatError("unknown format")))
            continue
        reader = getattr(module, "read_many", None)
        try:
            spectra = reader(p, **hints) if reader is not None else [module.read(p, **hints)]
        except Exception as exc:  # noqa: BLE001 - collected for the diagnostic message below
            attempts.append((name, exc))
            continue
        for spectrum in spectra:
            _warn_unused_hints(spectrum, name, hints)
            spectrum.metadata.setdefault("source_path", str(p))
            spectrum.metadata.setdefault("format", name)
        return spectra

    strong = [(n, e) for n, e in attempts if n in identified]
    if strong:
        raise _strong_failure(strong, p)
    tried = "; ".join(f"{n}: {e}" for n, e in attempts)
    raise UnsupportedFormatError(
        f"Could not determine the file format of {p}. Tried: {tried}"
    )
