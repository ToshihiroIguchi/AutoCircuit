"""AutoCircuit command line.

Built on argparse rather than a CLI framework so that the package keeps numpy and scipy as
its only runtime dependencies, which is what lets the same wheel run under Pyodide.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import textwrap
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, cast

import numpy as np

from autocircuit import __version__
from autocircuit.core.circuit import Circuit
from autocircuit.core.descriptors import WIDENING_CANDIDATES
from autocircuit.core.discover import (
    DEFAULT_MAX_ELEMENTS,
    GROWTH_DEFAULT,
    discover,
    excluded_equivalents,
    exhaustive_limit_for,
)
from autocircuit.core.drt import DRTResult, drt
from autocircuit.core.elements import DEFAULT_POOL, POOLS, REGISTRY
from autocircuit.core.fit import FitResult, fit, report_dict
from autocircuit.core.objective import (
    DEFAULT_OBJECTIVE,
    OBJECTIVE_LABELS,
    OBJECTIVE_NOTES,
    OBJECTIVES,
    Objective,
    ObjectiveReport,
    discovery_report,
    fit_report,
)
from autocircuit.core.simulate import log_frequencies, simulate
from autocircuit.core.spectrum import Spectrum
from autocircuit.core.spice import to_netlist
from autocircuit.core.stats import CRITERIA, CRITERION_LABELS, CRITERION_NOTES, DEFAULT_CRITERION
from autocircuit.core.validate import lin_kk
from autocircuit.io import read as read_spectrum
from autocircuit.io import write_csv, write_zview
from autocircuit.io.errors import IOFormatError


def _parse_assignments(items: Sequence[str] | None, what: str) -> dict[str, float]:
    """Parse repeated ``NAME=VALUE`` options."""
    out: dict[str, float] = {}
    for item in items or ():
        if "=" not in item:
            raise SystemExit(f"error: {what} must be given as NAME=VALUE, got {item!r}")
        name, _, text = item.partition("=")
        try:
            out[name.strip()] = float(text)
        except ValueError:
            raise SystemExit(
                f"error: {what} value for {name!r} is not a number: {text!r}"
            ) from None
    return out


def _parse_bounds(items: Sequence[str] | None) -> dict[str, tuple[float, float]]:
    """Parse repeated ``NAME=LO:HI`` options."""
    out: dict[str, tuple[float, float]] = {}
    for item in items or ():
        name, _, span = item.partition("=")
        lo_text, _, hi_text = span.partition(":")
        try:
            out[name.strip()] = (float(lo_text), float(hi_text))
        except ValueError:
            raise SystemExit(f"error: bounds must be NAME=LO:HI, got {item!r}") from None
    return out


def _load(args: argparse.Namespace) -> Spectrum:
    hints: dict[str, Any] = {}
    if getattr(args, "port_config", None):
        hints["port_config"] = args.port_config
    if getattr(args, "negate_imag", False):
        hints["negate_imag"] = True
    spectrum = read_spectrum(args.data, format=args.format, **hints)
    if getattr(args, "fmin", None) or getattr(args, "fmax", None):
        spectrum = spectrum.select(args.fmin, args.fmax)
    return spectrum


def _describe(spectrum: Spectrum) -> str:
    lines = [
        f"Data          : {spectrum.metadata.get('source_path', '<memory>')}",
        f"Format        : {spectrum.metadata.get('format', 'unknown')}",
        f"Points        : {spectrum.n}",
        f"Frequency     : {spectrum.f[0]:.6g} Hz .. {spectrum.f[-1]:.6g} Hz",
        f"|Z|           : {np.abs(spectrum.z).min():.6g} .. {np.abs(spectrum.z).max():.6g} ohm",
    ]
    convention = spectrum.metadata.get("imag_sign_convention")
    if convention:
        lines.append(f"Im(Z) handling: {convention}")
    for warning in spectrum.metadata.get("warnings", []) or []:
        lines.append(f"! {warning}")
    return "\n".join(lines)


def _preflight(spectrum: Spectrum, skip: bool) -> None:
    """Warn before fitting if the data is not Kramers-Kronig consistent."""
    if skip:
        return
    try:
        result = lin_kk(spectrum)
    except (ValueError, np.linalg.LinAlgError) as exc:  # pragma: no cover - defensive
        print(f"! Lin-KK pre-check could not run: {exc}", file=sys.stderr)
        return
    if not result.passed:
        print(result.summary(spectrum), file=sys.stderr)
        # A test that could not be applied casts no suspicion on anything; saying it does
        # would be the same over-claim the summary itself no longer makes.
        note = (
            "! Continuing: the KK test could not be applied here, so it says nothing"
            " either way about the fit."
            if result.verdict == "inconclusive"
            else "! Continuing anyway, but treat the fitted parameters with suspicion."
        )
        print(f"\n{note}\n", file=sys.stderr)


def _write_outputs(
    args: argparse.Namespace,
    spectrum: Spectrum,
    circuit: Circuit,
    result: FitResult,
    objective: ObjectiveReport | None = None,
) -> None:
    if getattr(args, "json", None):
        payload = report_dict(result, spectrum)
        if objective is not None:
            # Under its own key rather than merged in, so that what the analysis produced and
            # what one reader wanted out of it stay separable in the file -- which is what
            # gate O1 compares (docs/OBJECTIVE_PLAN.md).
            payload["objective"] = objective.to_dict()
        Path(args.json).write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"\nWrote fit report to {args.json}")
    if getattr(args, "spice", None):
        netlist = to_netlist(
            circuit,
            result.values,
            f_min=float(spectrum.f[0]),
            f_max=float(spectrum.f[-1]),
            name=args.subckt,
            error_target=args.spice_error,
            header=f"Fitted to {spectrum.metadata.get('source_path', 'data')}",
        )
        Path(args.spice).write_text(netlist, encoding="utf-8")
        print(f"Wrote SPICE subcircuit to {args.spice}")
    if getattr(args, "model_csv", None):
        write_csv(Spectrum(spectrum.f, result.z_model), args.model_csv)
        print(f"Wrote model spectrum to {args.model_csv}")


# -- Commands --------------------------------------------------------------------------------


def cmd_fit(args: argparse.Namespace) -> int:
    spectrum = _load(args)
    print(_describe(spectrum))
    print()
    _preflight(spectrum, args.no_validate)

    circuit = Circuit.parse(args.circuit)
    result = fit(
        circuit,
        spectrum,
        weighting=args.weighting,
        fixed=_parse_assignments(args.fix, "--fix"),
        bounds=_parse_bounds(args.bound),
        initial=_parse_assignments(args.initial, "--initial") or None,
        restarts=args.restarts,
        seed=args.seed,
        popsize=args.popsize,
        maxiter=args.maxiter,
        time_limit=args.time_limit,
    )
    print(result.summary())
    report = fit_report(result, spectrum, _objective_of(args))
    print()
    print(report.summary())
    _write_outputs(args, spectrum, circuit, result, report)
    return 0 if result.success else 1


def _objective_of(args: argparse.Namespace) -> Objective:
    """Which report the user asked for -- and nothing else reads this.

    ``--interpret`` predates the flag and is kept as its alias, because it named exactly this
    objective before the axis had a name. The value never leaves the reporting layer: neither
    ``fit`` nor ``discover`` takes it, which is what makes gate O1 a property of the code
    rather than of the caller's discipline.
    """
    if getattr(args, "interpret", False):
        if args.objective is not None and args.objective != "interpret":
            raise SystemExit(
                "error: --interpret is the older spelling of --objective interpret, but "
                f"--objective {args.objective} was also given"
            )
        return "interpret"
    return cast("Objective", args.objective or DEFAULT_OBJECTIVE)


def _progress_reporters() -> tuple[
    Callable[[int, int | None, str | None], None], Callable[[str, str], None]
]:
    """Build the paired ``on_progress``/``on_stage`` callbacks for ``--progress``.

    One shared, self-overwriting ``\\r`` line, and the two callbacks share a mutable label
    because ``on_progress`` alone cannot tell what its ``done``/``total`` count *of* -- both the
    exhaustive screen and the genetic fallback report a count-of-total, and only ``on_stage``'s
    ``"evolve"`` transition says which one it now is (`core.discover.discover`'s ``on_progress``
    docstring). Growth needs no flag: it is the one phase with no total at all
    (``total is None``), and that alone identifies it -- rendered as its own line, on its own
    counter, with no denominator invented for it.

    ``on_stage`` prints its announcement on its own line, ahead of the live ``\\r`` line, so it
    is not immediately clobbered by the next progress update and a reader watching only the
    live line still sees why its meaning just changed.
    """
    last_time = 0.0
    last_done = -1
    label = "screening"

    def on_stage(name: str, message: str) -> None:
        nonlocal label
        sys.stderr.write(f"\n  {message}\n")
        sys.stderr.flush()
        if name == "evolve":
            label = "genetic search generation"
        elif name == "widen_pool":
            label = "screening"

    def on_progress(done: int, total: int | None, best: str | None) -> None:
        nonlocal last_time, last_done
        now = time.perf_counter()
        finished = total is not None and done >= total
        if not finished and now - last_time < 0.05 and done - last_done < 25:
            return
        last_time, last_done = now, done
        if total is None:
            sys.stderr.write(
                f"\r  growing {done} screened (no total: growth generates candidates as it runs)"
            )
        else:
            sys.stderr.write(f"\r  {label} {done}/{total}  best so far: {best or '-'}")
        sys.stderr.flush()
        if finished:
            sys.stderr.write("\n")
            sys.stderr.flush()

    return on_progress, on_stage


def _skeleton_plan(skeleton: str, exhaustive_limit: int | None, max_candidates: int) -> str:
    """State the arithmetic of a skeleton run before it starts.

    ``--exhaustive-limit`` is a *total* element count, which is not what a user with a
    ten-element model asking "what am I missing?" is thinking in. Printing the subtraction
    once is cheaper than a flag that means something different in each mode.
    """
    size = len(Circuit.parse(skeleton).leaves)
    limit = exhaustive_limit_for(size, exhaustive_limit)
    return "\n".join(
        [
            f"Skeleton      : {skeleton} ({size} elements, asserted -- the search adds to it "
            "and never removes from it)",
            f"Totals        : {size} to {limit} elements, i.e. up to {limit - size} added",
            f"                stopping sooner if a level would pass --max-candidates "
            f"({max_candidates});",
            "                the coverage line in the report says where it actually stopped",
        ]
    )


def cmd_criteria(args: argparse.Namespace) -> int:
    """Explain the model-selection criteria, so a choice is not made from a name alone."""
    print(_criterion_help())
    return 0


def _criterion_help() -> str:
    """The text of that, kept separate so a test can read it without capturing stdout."""
    width = max(len(label) for label in CRITERION_LABELS.values())
    lines = ["Model-selection criteria (--criterion):", ""]
    for name in CRITERIA:
        head = f"  {CRITERION_LABELS[name]:<{width}}  ({name})"
        lines.append(head)
        lines.extend(
            textwrap.wrap(
                CRITERION_NOTES[name], 88, initial_indent="      ", subsequent_indent="      "
            )
        )
        lines.append("")
    lines.append("The recommendation follows none of them: it is the simplest model that fits")
    lines.append("as well as any *and* whose parameters the data resolves. A criterion changes")
    lines.append("the ranking beside it, not that rule.")
    return "\n".join(lines)


def cmd_discover(args: argparse.Namespace) -> int:
    spectrum = _load(args)
    print(_describe(spectrum))
    print()
    _preflight(spectrum, args.no_validate)

    # ``auto`` is None all the way down to ``discover``, which is what makes "the spectrum
    # chose the pool" a fact about the call rather than a convention: nothing here can name a
    # pool on the user's behalf without the report saying a pool was named.
    pool: tuple[str, ...] | None
    if args.pool == "auto":
        pool = None
    else:
        pool = POOLS[args.pool] if args.pool in POOLS else tuple(args.pool.split(","))
        unknown = [code for code in pool if code not in REGISTRY]
        if unknown:
            raise SystemExit(f"error: unknown element codes in pool: {', '.join(unknown)}")

    # Argument checks belong before the search, not after it: a run that enumerates and fits
    # for minutes and then exits on a flag combination is a run the user did not need to wait
    # for.
    if args.excluded_equivalents and not args.skeleton:
        raise SystemExit("error: --excluded-equivalents needs --skeleton")
    if args.max_params is not None and args.skeleton:
        raise SystemExit("error: --max-params cannot be combined with --skeleton")
    if args.max_params is not None and args.growth_width > 0:
        raise SystemExit("error: --max-params cannot be combined with --growth-width > 0")

    if args.skeleton:
        print(_skeleton_plan(args.skeleton, args.exhaustive_limit, args.max_candidates))
        print()

    on_progress, on_stage = _progress_reporters() if args.progress else (None, None)
    result = discover(
        spectrum,
        pool=pool,
        skeleton=args.skeleton,
        mode=args.mode,
        exhaustive_limit=args.exhaustive_limit,
        max_params=args.max_params,
        max_candidates=args.max_candidates,
        workers=args.workers,
        feasibility_filter=not args.no_feasibility_filter,
        criterion=args.criterion,
        on_progress=on_progress,
        on_stage=on_stage,
        generations=args.generations,
        population=args.population,
        max_elements=args.max_elements,
        growth_width=args.growth_width,
        seed=args.seed,
        weighting=args.weighting,
        time_limit=args.time_limit,
        seeds=args.seed_circuit or None,
    )
    print(result.summary(limit=args.top))

    # Opt-in, and only under a skeleton: without one nothing was excluded, and the pass costs
    # about as much as the search it follows (a size-5 sweep is ~20 min on one core).
    excluded = None
    if args.excluded_equivalents:
        if result.recommended is None:
            raise SystemExit("error: no candidate was fitted, so nothing was excluded from one")
        excluded = excluded_equivalents(
            result.recommended,
            args.skeleton,
            spectrum,
            pool=result.pool,
            weighting=args.weighting,
            seed=args.seed,
            workers=args.workers,
        )
        print(f"\nWhat the skeleton excluded (screened in {excluded.elapsed_s:.1f} s):")
        print(f"  {excluded.summary()}")

    # The DRT is computed here and printed below, because the `interpret` report wants the
    # model-free relaxation count for its cross-check. It is *advice* in both places and
    # changes no candidate and no number: raising the enumeration floor on a DRT peak count
    # would save under 1% of the screen and cost the completeness claim
    # (docs/DISCOVERY_V2_PLAN.md section 3.4), so the two analyses stay independent and the
    # reader compares them.
    probe = None if args.no_drt else _probe_structure(spectrum)

    # What the user came for, applied to the search that has already finished. The objective
    # reaches no number: `discover` above does not take it (docs/OBJECTIVE_PLAN.md, gate O1).
    report = discovery_report(
        result,
        spectrum,
        _objective_of(args),
        drt_peaks=None if probe is None else probe.n_relaxations,
    )
    print()
    print(report.summary())

    if probe is not None:
        print("\nStructure probe (independent of the search above):")
        for line in probe.hints():
            print(f"  {line}")

    if args.json:
        payload = result.to_dict(top=args.top, excluded=excluded)
        payload["objective"] = report.to_dict()
        Path(args.json).write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"\nWrote discovery report to {args.json}")

    if args.csv:
        Path(args.csv).write_text(result.to_csv(top=args.top), encoding="utf-8")
        print(f"Wrote the candidate table to {args.csv}")

    best = result.recommended
    if best is not None and args.spice:
        netlist = to_netlist(
            best.circuit,
            best.result.values,
            f_min=float(spectrum.f[0]),
            f_max=float(spectrum.f[-1]),
            name=args.subckt,
            error_target=args.spice_error,
            header="Topology discovered automatically by AutoCircuit",
        )
        Path(args.spice).write_text(netlist, encoding="utf-8")
        print(f"Wrote SPICE subcircuit for the recommended candidate to {args.spice}")
    return 0 if best is not None else 1


def cmd_objectives(args: argparse.Namespace) -> int:
    """Explain the two objectives, and the one thing neither of them is allowed to do."""
    print(_objective_help())
    return 0


def _objective_help() -> str:
    """The text of that, kept separate so a test can read it without capturing stdout."""
    lines = ["What you can want out of an impedance spectrum (--objective):", ""]
    for name in OBJECTIVES:
        lines.append(f"  {OBJECTIVE_LABELS[name]}  ({name})")
        lines.extend(
            textwrap.wrap(
                OBJECTIVE_NOTES[name], 88, initial_indent="      ", subsequent_indent="      "
            )
        )
        lines.append("")
    lines.append("The objective changes the report and nothing else. It does not narrow the")
    lines.append("element pool, reorder the Pareto front or change what is recommended: two")
    lines.append("people with the same spectrum and the same seed get the same circuit and the")
    lines.append("same values whatever they came for, and only the reading differs.")
    return "\n".join(lines)


def cmd_validate(args: argparse.Namespace) -> int:
    spectrum = _load(args)
    print(_describe(spectrum))
    print()
    result = lin_kk(spectrum, mu_criterion=args.mu, residual_limit=args.limit)
    print(result.summary(spectrum))
    if args.residuals:
        rows = np.column_stack([spectrum.f, result.residual_real, result.residual_imag])
        header = "frequency_hz,residual_real,residual_imag"
        np.savetxt(args.residuals, rows, delimiter=",", header=header, comments="")
        print(f"\nWrote residuals to {args.residuals}")
    # Three outcomes, three codes. Collapsing "could not be applied" onto 1 would make
    # `validate && fit` refuse perfectly good data whose response the Voigt basis cannot
    # express, and collapsing it onto 0 would claim the data had been validated.
    return {"pass": 0, "fail": 1, "inconclusive": 2}[result.verdict]


def _probe_structure(spectrum: Spectrum) -> DRTResult | None:
    """DRT alongside a discovery run, as advice. Never allowed to break the search."""
    try:
        return drt(spectrum)
    except (ValueError, np.linalg.LinAlgError):
        return None


def cmd_drt(args: argparse.Namespace) -> int:
    spectrum = _load(args)
    print(_describe(spectrum))
    print()
    result = drt(
        spectrum,
        points_per_decade=args.points_per_decade,
        series_inductance=args.series_l,
        series_capacitance=args.series_c,
        lam=args.regularisation,
    )
    print(result.summary())
    if args.json:
        Path(args.json).write_text(json.dumps(result.to_dict(), indent=2), encoding="utf-8")
        print(f"\nWrote distribution to {args.json}")
    if args.distribution:
        rows = np.column_stack([result.tau, result.gamma])
        np.savetxt(
            args.distribution,
            rows,
            delimiter=",",
            header="tau_s,gamma_ohm",
            comments="",
        )
        print(f"Wrote gamma(tau) to {args.distribution}")
    # A spectrum the Debye model cannot represent is a failed analysis, not a zero-peak one.
    return 0 if result.well_described else 1


def cmd_simulate(args: argparse.Namespace) -> int:
    circuit = Circuit.parse(args.circuit)
    values = _parse_assignments(args.param, "--param")
    missing = [name for name in circuit.param_names if name not in values]
    if missing:
        raise SystemExit(
            "error: missing --param values for: "
            + ", ".join(missing)
            + f"\n  circuit {circuit.to_string()} needs: {', '.join(circuit.param_names)}"
        )
    f = log_frequencies(args.fmin, args.fmax, args.points_per_decade)
    spectrum = simulate(
        circuit, f, values, noise=args.noise, seed=args.seed, noise_model=args.noise_model
    )
    if args.output.lower().endswith(".z"):
        write_zview(spectrum, args.output)
    else:
        write_csv(spectrum, args.output)
    print(f"Wrote {spectrum.n} points ({circuit.to_string()}) to {args.output}")
    return 0


def cmd_convert(args: argparse.Namespace) -> int:
    spectrum = _load(args)
    print(_describe(spectrum))
    if args.output.lower().endswith(".z"):
        write_zview(spectrum, args.output)
    else:
        write_csv(spectrum, args.output)
    print(f"\nWrote {spectrum.n} points to {args.output}")
    return 0


def cmd_elements(args: argparse.Namespace) -> int:
    print(f"{'code':<8}{'parameters':<40}{'SPICE':<12}name")
    for code in sorted(REGISTRY):
        element = REGISTRY[code]
        params = ", ".join(f"{p.name} [{p.unit}]" for p in element.params)
        form = {
            "primitive": "native",
            "rc": "RC ladder",
            "rl": "RL ladder",
        }[element.spice_form]
        print(f"{code:<8}{params:<40}{form:<12}{element.name}")
    print()
    print("Pools:")
    print(
        f"  {'auto':<16}{', '.join(DEFAULT_POOL)}, widened with "
        f"{', '.join(WIDENING_CANDIDATES)} when the fit says an element is missing"
    )
    for name, pool in POOLS.items():
        print(f"  {name:<16}{', '.join(pool)}")
    print()
    print("Circuit syntax: '-' is series, 'p(a,b)' is parallel, e.g. R1-p(C1,R2-W1)")
    return 0


# -- Argument parsing ------------------------------------------------------------------------


def _add_objective_argument(parser: argparse.ArgumentParser) -> None:
    """The axis that says what the user wants out, which is not what the search does.

    Orthogonal to the *mode*: the mode says how much of the topology the user fixes and it
    changes the search; this says what the report is for and it changes only the report.
    """
    parser.add_argument(
        "--objective",
        choices=OBJECTIVES,
        # Defaulted to None and resolved below, so that "asked for model" and "asked for
        # nothing" stay distinguishable -- otherwise `--interpret --objective model` reads as
        # one answer and is silently two.
        default=None,
        help=f"what you want out of this analysis (default {DEFAULT_OBJECTIVE}). It changes "
        "the report and nothing else: the same spectrum and seed give the same circuit and "
        "the same values under either. 'autocircuit objectives' explains both",
    )
    parser.add_argument(
        "--interpret",
        action="store_true",
        help=argparse.SUPPRESS,  # the older spelling of --objective interpret
    )


def _add_data_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("data", help="impedance data file")
    parser.add_argument("--format", help="force a reader instead of sniffing the format")
    parser.add_argument("--fmin", type=float, help="discard points below this frequency (Hz)")
    parser.add_argument("--fmax", type=float, help="discard points above this frequency (Hz)")
    parser.add_argument(
        "--port-config",
        choices=["series_thru", "shunt_thru"],
        help="Touchstone 2-port fixture; shunt_thru is correct for low-ESR capacitors",
    )
    parser.add_argument(
        "--negate-imag",
        action="store_true",
        help="flip the sign of the imaginary column (for -Im(Z) 'positive up' files)",
    )


def _add_output_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", help="write a machine-readable report here")
    parser.add_argument("--spice", help="write a SPICE .subckt here")
    parser.add_argument("--subckt", default="AUTOCIRCUIT", help="SPICE subcircuit name")
    parser.add_argument(
        "--spice-error",
        type=float,
        default=0.01,
        help="accuracy target for ladder synthesis of fractional elements (default 0.01)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autocircuit",
        description=(
            "Equivalent circuit analysis of passive-component frequency characteristics. "
            "Parameters are found by global optimization, so no initial values are needed."
        ),
    )
    parser.add_argument("--version", action="version", version=f"autocircuit {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # fit
    p_fit = subparsers.add_parser(
        "fit", help="fit a given circuit to data (no initial values required)"
    )
    _add_data_arguments(p_fit)
    p_fit.add_argument(
        "-c", "--circuit", required=True, help="circuit string, e.g. 'C1-R1-L1-SKINF1'"
    )
    p_fit.add_argument(
        "-w",
        "--weighting",
        default="modulus",
        choices=["modulus", "unit", "proportional", "auto"],
        help="residual weighting (default modulus, i.e. relative error; 'auto' estimates a"
        " noise scale from the spectrum itself, see docs/IMPACT_PLAN.md item B)",
    )
    p_fit.add_argument("--fix", action="append", metavar="NAME=VALUE", help="hold a parameter")
    p_fit.add_argument(
        "--bound", action="append", metavar="NAME=LO:HI", help="override a search interval"
    )
    p_fit.add_argument(
        "--initial",
        action="append",
        metavar="NAME=VALUE",
        help="optional starting guess; never required",
    )
    p_fit.add_argument("--restarts", type=int, default=5, help="independent global searches")
    p_fit.add_argument("--popsize", type=int, default=20, help="global search population")
    p_fit.add_argument("--maxiter", type=int, default=400, help="global search generations")
    p_fit.add_argument("--seed", type=int, default=0, help="random seed (results reproduce)")
    p_fit.add_argument("--time-limit", type=float, help="seconds per global search stage")
    p_fit.add_argument("--model-csv", help="write the fitted model spectrum here")
    p_fit.add_argument("--no-validate", action="store_true", help="skip the Lin-KK pre-check")
    _add_objective_argument(p_fit)
    _add_output_arguments(p_fit)
    p_fit.set_defaults(func=cmd_fit)

    # discover
    p_disc = subparsers.add_parser(
        "discover", help="search for the circuit topology as well as its parameters"
    )
    _add_data_arguments(p_disc)
    p_disc.add_argument(
        "--pool",
        default="auto",
        help="element pool: 'auto' (default: the spectrum chooses; the report says what was "
        "left out and why), 'default', 'component', 'electrochemical', or a comma list",
    )
    p_disc.add_argument(
        "--mode",
        choices=["auto", "exhaustive", "evolve"],
        default="auto",
        help=(
            "which search to use; auto enumerates exhaustively then falls back to the "
            "genetic search only if the residuals still look systematic"
        ),
    )
    p_disc.add_argument(
        "--skeleton",
        metavar="CIRCUIT",
        help="assert part of the circuit and search only topologies that contain it, e.g. "
        "'C1-R1-L1'; elements are added to it and never removed, --pool then governs the "
        "added elements only, and the report says so wherever it states what was covered",
    )
    p_disc.add_argument(
        "--exhaustive-limit",
        type=int,
        default=None,
        help="largest *total* element count to enumerate (default 5, or the skeleton's own "
        "size plus 5 when --skeleton is given; either way a level that would pass "
        "--max-candidates is dropped and the reported coverage falls with it)",
    )
    p_disc.add_argument(
        "--max-params",
        type=int,
        default=None,
        help="budget the exhaustive enumeration by free parameters instead of raw element "
        "count -- a capacitor costs one, a CPE two, so an element cap is a different amount "
        "of model freedom in every pool (docs/PARAM_BUDGET_PLAN.md). Off by default, which "
        "leaves --exhaustive-limit in force unchanged. Cannot be combined with --skeleton or "
        "--growth-width > 0",
    )
    p_disc.add_argument(
        "--max-candidates",
        type=int,
        default=20000,
        help="ceiling on topologies screened before the exhaustive limit is clamped down",
    )
    p_disc.add_argument(
        "--workers",
        type=int,
        default=max(1, (os.cpu_count() or 1) - 1),
        help="processes for the screening pass (default: cpu_count - 1 on this machine); "
        "pass 1 to force single-process",
    )
    p_disc.add_argument(
        "--no-feasibility-filter",
        action="store_true",
        help="keep every enumerated topology, skipping the endpoint-behaviour screen",
    )
    p_disc.add_argument(
        "--excluded-equivalents",
        action="store_true",
        help="after the search, screen the same-size topologies the skeleton excluded against "
        "the recommended model and report the ones that fit it exactly; needs --skeleton, and "
        "costs about as much as the search itself",
    )
    p_disc.add_argument(
        "--progress",
        action="store_true",
        help="print a progress line to stderr during screening",
    )
    p_disc.add_argument(
        "--no-drt",
        action="store_true",
        help="skip the DRT structure probe printed beside the report (it never affects the"
        " search either way)",
    )
    p_disc.add_argument("--generations", type=int, default=30)
    p_disc.add_argument("--population", type=int, default=40)
    p_disc.add_argument("--max-elements", type=int, default=DEFAULT_MAX_ELEMENTS)
    p_disc.add_argument(
        "--growth-width",
        type=int,
        default=GROWTH_DEFAULT,
        help="above --exhaustive-limit, evaluate every one-element extension of the best N "
        "topologies of each completed size instead of stopping. Off by default (0): the search "
        "reaches a six-element truth three screening fits after the five-element enumeration "
        "ends, but that it changes the reported answer is not measured yet, and it roughly "
        "doubles the run. Try 4. The coverage line states what was grown separately from what "
        "was enumerated, because growth is not a completeness claim",
    )
    p_disc.add_argument("--top", type=int, default=10, help="how many candidates to report")
    p_disc.add_argument(
        "--csv",
        metavar="PATH",
        help="write the candidate table here as CSV; --top applies to it as well. A flat table "
        "cannot carry the coverage sentence, so read it beside the report rather than instead "
        "of it",
    )
    p_disc.add_argument(
        "-w",
        "--weighting",
        default="modulus",
        choices=["modulus", "unit", "proportional", "auto"],
    )
    p_disc.add_argument(
        "--seed-circuit",
        action="append",
        metavar="CIRCUIT",
        help="inject a known circuit into the initial population; repeatable",
    )
    p_disc.add_argument("--seed", type=int, default=0)
    p_disc.add_argument(
        "--criterion",
        choices=list(CRITERIA),
        default=DEFAULT_CRITERION,
        help="model-selection rule for the ranking, the Pareto front and the shortlist "
        "(default %(default)s). It does not change the recommendation, which is a rule about "
        "which parameters the data resolves; 'ftest' is a test rather than a score, so it "
        "ranks by AIC and then tests each step up the front. 'autocircuit criteria' explains "
        "each one",
    )
    _add_objective_argument(p_disc)
    p_disc.add_argument("--time-limit", type=float, help="wall-clock budget in seconds")
    p_disc.add_argument("--no-validate", action="store_true")
    _add_output_arguments(p_disc)
    p_disc.set_defaults(func=cmd_discover)

    # validate
    p_val = subparsers.add_parser(
        "validate",
        help="Kramers-Kronig consistency check (run this before trusting a fit)",
        description=(
            "Exit code 0 the data passed, 1 the data is inconsistent, 2 the test could not "
            "be applied because the Lin-KK model cannot express this response -- which says "
            "nothing either way about the measurement."
        ),
    )
    _add_data_arguments(p_val)
    p_val.add_argument("--mu", type=float, default=0.85, help="model-order criterion")
    p_val.add_argument("--limit", type=float, default=0.01, help="residual pass threshold")
    p_val.add_argument("--residuals", help="write per-point residuals to this CSV")
    p_val.set_defaults(func=cmd_validate)

    # drt
    p_drt = subparsers.add_parser(
        "drt",
        help="distribution of relaxation times: how many relaxations does this data show?",
        description=(
            "Invert a spectrum into a distribution of relaxation times. Answers how many "
            "distinct relaxations the sample shows and whether any of them is broadened "
            "enough to want a CPE rather than a C. Advisory: it constrains nothing, and "
            "'discover' does not use it to narrow the search."
        ),
    )
    _add_data_arguments(p_drt)
    p_drt.add_argument("--points-per-decade", type=int, default=10, help="density of the tau grid")
    p_drt.add_argument(
        "--regularisation",
        type=float,
        help="fix the smoothing strength instead of choosing it by GCV",
    )
    p_drt.add_argument(
        "--series-l",
        dest="series_l",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="include a series inductance (default: decided from the data)",
    )
    p_drt.add_argument(
        "--series-c",
        dest="series_c",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="include a series capacitance, for blocking data (default: decided from the data)",
    )
    p_drt.add_argument("--json", help="write a machine-readable report here")
    p_drt.add_argument("--distribution", help="write gamma(tau) to this CSV")
    p_drt.set_defaults(func=cmd_drt)

    # simulate
    p_sim = subparsers.add_parser("simulate", help="generate a synthetic spectrum")
    p_sim.add_argument("-c", "--circuit", required=True)
    p_sim.add_argument("-p", "--param", action="append", metavar="NAME=VALUE", required=True)
    p_sim.add_argument("-o", "--output", required=True, help="output .csv or .z file")
    p_sim.add_argument("--fmin", type=float, default=1.0)
    p_sim.add_argument("--fmax", type=float, default=1e6)
    p_sim.add_argument("--points-per-decade", type=int, default=10)
    p_sim.add_argument("--noise", type=float, default=0.0, help="relative noise level")
    p_sim.add_argument(
        "--noise-model", default="proportional", choices=["proportional", "absolute"]
    )
    p_sim.add_argument("--seed", type=int, default=0)
    p_sim.set_defaults(func=cmd_simulate)

    # convert
    p_conv = subparsers.add_parser("convert", help="convert between impedance data formats")
    _add_data_arguments(p_conv)
    p_conv.add_argument("-o", "--output", required=True, help="output .csv or .z file")
    p_conv.set_defaults(func=cmd_convert)

    # elements
    p_el = subparsers.add_parser("elements", help="list the available circuit elements")
    p_el.set_defaults(func=cmd_elements)

    # criteria
    p_crit = subparsers.add_parser(
        "criteria", help="explain the model-selection criteria discover can rank by"
    )
    p_crit.set_defaults(func=cmd_criteria)

    # objectives
    p_obj = subparsers.add_parser(
        "objectives", help="explain what --objective changes, and what it may not change"
    )
    p_obj.set_defaults(func=cmd_objectives)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ValueError, OSError, KeyError, IOFormatError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
