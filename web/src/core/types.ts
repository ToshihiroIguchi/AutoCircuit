// The shapes `autocircuit.web.bridge` sends back. These are transport records, not view models:
// a spectrum is held in exactly the form Python produced it so it can be handed back unaltered.

import type { WireArray, WireComplexArray, WireFloat } from "./wire";

/**
 * How an edit addresses the circuit: a structural action at one position in the tree.
 *
 * `move` names two positions rather than one -- it is the only edit that does -- because what a
 * target's path becomes once the source has been torn out is not something the caller can work
 * out, and working it out in TypeScript would be the second implementation of the tree
 * operations this front end refuses to have (`docs/STARTUP_AND_EDITING_PLAN.md` section 2.2).
 */
export type EditAction = "series" | "parallel" | "replace" | "remove" | "move";

/** One measured or simulated spectrum, as `Spectrum.to_wire()` writes it. */
export interface SpectrumWire {
  version: number;
  f: WireArray;
  z: WireComplexArray;
  metadata: Record<string, unknown>;
}

/** A Lin-KK verdict, as `KKResult.to_wire()` writes it. */
export interface ValidationWire {
  version: number;
  n_elements: number;
  mu: WireFloat;
  tau: WireArray;
  resistances: WireArray;
  r_ohm: WireFloat;
  inductance: WireFloat;
  capacitance: WireFloat;
  z_fit: WireComplexArray;
  residual_real: WireArray;
  residual_imag: WireArray;
  max_residual: WireFloat;
  rms_residual: WireFloat;
  runs_z: WireFloat;
  /** The resonance probe's residual and its runs z, or NaN when the probe did not run. */
  probe_rms: WireFloat;
  probe_runs_z: WireFloat;
  systematic: boolean;
  passed: boolean;
  /**
   * The three-way outcome. `fail` is a statement about the data; `inconclusive` is a statement
   * about the *model* -- the Lin-KK basis could not express this response -- and says nothing
   * either way about the measurement. Decided in `core/validate.py`, never re-derived here:
   * the order of its two questions is a measured detail, not an obvious one.
   */
  verdict: "pass" | "fail" | "inconclusive";
  residual_limit: WireFloat;
  /** The CLI's verdict text, carried verbatim so the UI never paraphrases the science. */
  summary: string;
}

/** One parameter of one element type, as the registry describes it. */
export interface ElementParamWire {
  name: string;
  unit: string;
  log_scale: boolean;
  hard_lo: WireFloat;
  hard_hi: WireFloat;
}

/** One entry of the element catalogue the palette is built from. */
export interface ElementWire {
  code: string;
  name: string;
  complexity: WireFloat;
  spice_form: string;
  params: ElementParamWire[];
}

/** The whole catalogue: every element the core knows, and the pools it groups them into. */
export interface CatalogueWire {
  elements: ElementWire[];
  pools: Record<string, string[]>;
}

/** A node of the schematic. `path` is how an edit request addresses it -- see `edit` below. */
export type CircuitNodeWire =
  | { kind: "element"; path: number[]; code: string; label: string; name: string }
  | { kind: "series" | "parallel"; path: number[]; children: CircuitNodeWire[] };

/**
 * One fittable parameter of the current circuit.
 *
 * `lower`, `upper` and `start` are present only when the request carried a spectrum: they are
 * the interval the fitter would search and the value it would start from, both derived from the
 * data's own scale. They are not a guess at the device under test, which is why this fitter
 * asks for no initial values.
 */
export interface ParameterWire {
  name: string;
  label: string;
  code: string;
  param: string;
  unit: string;
  log_scale: boolean;
  hard_lo: WireFloat;
  hard_hi: WireFloat;
  lower?: WireFloat;
  upper?: WireFloat;
  start?: WireFloat;
}

/** A parsed circuit: what the canvas draws and what the parameter table lists. */
export interface CircuitWire {
  circuit: string;
  canonical: string;
  n_elements: number;
  n_params: number;
  complexity: WireFloat;
  tree: CircuitNodeWire;
  params: ParameterWire[];
}

/** A model curve for parameters that have not been fitted. */
export interface PreviewWire {
  circuit: string;
  z_model: WireComplexArray;
  values: Record<string, WireFloat>;
  relative_error: WireFloat;
}

/** `Statistics.to_wire()`: the part of a fit that says whether to believe it. */
export interface StatisticsWire {
  n_data: number;
  n_params: number;
  ssr: WireFloat;
  chi2_reduced: WireFloat;
  stderr: WireArray;
  correlation: WireArray;
  aic: WireFloat;
  aicc: WireFloat;
  bic: WireFloat;
  caic: WireFloat;
  hqc: WireFloat;
  /** Under a Laplace approximation of the posterior; see `compute_statistics` in Python. */
  waic: WireFloat;
  /** WAIC's effective parameter count: how many parameters the data actually resolves. */
  p_waic: WireFloat;
  rank: number;
  warnings: string[];
}

/** One model-selection rule the running core offers, as `version` reports it. */
export interface CriterionWire {
  name: string;
  label: string;
  /** One sentence on what it is and what it assumes; shown as the menu's help text. */
  note: string;
}

/** `FitResult.to_wire()`, lossless: this is the transport record, not a report. */
export interface FitResultWire {
  version: number;
  circuit: string;
  values: WireArray;
  z_model: WireComplexArray;
  residuals: WireArray;
  statistics: StatisticsWire;
  weighting: string;
  success: boolean;
  message: string;
  n_restarts: number;
  /** RMS |Z_model - Z_data| / |Z_data|, as a fraction; the weighting-free fit quality. */
  relative_error: WireFloat;
  restart_spread: Record<string, WireFloat>;
  fixed: Record<string, WireFloat>;
  elapsed_s: WireFloat;
}

/**
 * What the `fit` operation answers with.
 *
 * `residual_real` and `residual_imag` are the weighted residuals the fit minimised, split by
 * Python rather than here: their concatenation order is a detail of the objective function, and
 * a front end that assumed it would mis-plot silently if it ever changed.
 */
export interface FitWire {
  fit: FitResultWire;
  relative_error: WireFloat;
  residual_real: WireArray;
  residual_imag: WireArray;
  /** Non-identifiability and restart-spread warnings, worded as the CLI words them. */
  warnings: string[];
  /** The CLI's own report text, carried verbatim. */
  summary: string;
}

// -- The topology search ---------------------------------------------------------------------
//
// A search is the one thing the bridge holds state for, because it is a pair of generators that
// keep the enumeration and the shortlist quota between batches. These records are the batches
// going out and the results coming back; every decision behind them was taken in Python.

/** One screening job: the topology, and the cost above which its polish is not worth running. */
export type ScreenTaskWire = [circuit: string, abandonAbove: number | null];

/** One refit job: the topology, and the full-budget fit settings to run it with. */
export type RefitTaskWire = [circuit: string, restarts: number, seed: number];

/**
 * The pool selection that means "no pool": the spectrum chooses.
 *
 * Not one of the catalogue's named pools, and it must not become one. Naming a pool is an
 * assertion about the part -- `CLAUDE.md` rules out asking a non-expert to make it, so this is
 * the default -- and the search widens the default pool itself only when its own completed fit
 * says the data needs an element it lacks (`docs/POOL_FROM_SPECTRUM_PLAN.md`).
 */
export const AUTO_POOL = "auto";

/**
 * The pool selection that means "the codes checked in the panel, and nothing else".
 *
 * The CLI's `--pool` already accepts a comma list of arbitrary codes (`main.py`); this is that
 * same freedom on the web side, where a `<select>` of named pools could previously offer only
 * `auto` or one of the catalogue's presets. Not a named pool in `catalogue.pools` -- it must
 * never collide with one the core registers.
 */
export const CUSTOM_POOL = "custom";

/**
 * One reported circuit read as internal structure, and what its equivalence class says about it.
 *
 * The numbers are geometry-free by decision, not by omission: `Z(f)` fixes a capacitance and
 * cannot fix a permittivity, so nothing here needs an area or a thickness. `invariant` marks the
 * ones every member of the class agrees on -- and `class_spread` is the *measurement* of that
 * agreement rather than a restatement of the flag, so a claim of invariance can be checked
 * against what the class actually did.
 */
export interface InterpretationWire {
  circuit: string;
  quantities: Array<{
    name: string;
    value: WireFloat;
    unit: string;
    invariant: boolean;
    stderr?: WireFloat;
    note?: string;
  }>;
  modes: Array<Record<string, unknown>>;
  modes_available: boolean;
  relaxations: Array<Record<string, unknown>>;
  notes: string[];
  /** The class, the interpreted circuit first. */
  class_members: string[];
  /** How many relaxations each member shows, in `class_members` order. Differing is the point. */
  class_relaxation_counts: number[];
  class_spread: Array<{
    name: string;
    unit: string;
    invariant: boolean;
    values: WireFloat[];
    /** Null when the class median is 0 and the members disagree: a relative spread is undefined. */
    spread: WireFloat | null;
    reported_by: number;
  }>;
}

/**
 * The `model` objective's answer: a circuit, the band it is good over, and by how much.
 *
 * Every readout here is marked `invariant` in `core/interpret.py`, which is what licenses the
 * heading it is shown under -- the equivalence class does not matter for this purpose, because
 * its members have the same terminal Z over this band. `core/objective.py` decides that list;
 * nothing here re-derives it.
 */
export interface ModelReportWire {
  circuit: string;
  band: { f_min: WireFloat; f_max: WireFloat };
  relative_error: WireFloat;
  worst_relative_error: WireFloat;
  chi2_reduced: WireFloat;
  readouts: Array<{
    name: string;
    value: WireFloat;
    unit: string;
    invariant: boolean;
    stderr?: WireFloat;
    note?: string;
  }>;
  esr_curve: Array<{ f_hz: WireFloat; esr_ohm: WireFloat }>;
  equivalents: string[];
  n_unresolved: number;
  notes: string[];
}

/** What the user came for. Orthogonal to the mode, and it changes the report and nothing else. */
export type Objective = "model" | "interpret";

/** One analysis rendered for one objective; exactly one of the two bodies is present. */
export interface ObjectiveWire {
  objective: Objective;
  label: string;
  notes: string[];
  unavailable?: string;
  model?: ModelReportWire;
  interpretation?: InterpretationWire;
}

/** `discover_objective`'s answer: the structured report and the rendered sentences. */
export interface ObjectiveAnswer {
  objective: ObjectiveWire;
  /** Rendered by the core and shown verbatim, exactly as `completeness` is. */
  summary: string;
}

/** How many topologies of each size the search is about to look at. */
export interface SearchLevelWire {
  n_elements: number;
  candidates: number;
}

/**
 * Why the pool being searched is the pool being searched, when the spectrum chose it.
 *
 * The two readings behind it disagree on purpose and both are carried: a *shape* reading of the
 * spectrum, and whether the base pool's own completed fit left a systematic residual. Neither
 * is sufficient alone (`docs/POOL_FROM_SPECTRUM_PLAN.md` §5), so the report states what fired.
 */
export interface PoolChoiceWire {
  /** What the search started from. */
  base: string[];
  /** What it ended up searching: `base` plus `added`. */
  pool: string[];
  /** Element codes the data asked for. Empty means asked and nothing to add. */
  added: string[];
  /** Codes considered and declined, each with the reason it was declined. */
  rejected: Array<{ code: string; reason: string }>;
  /** The decade band the low-frequency reading looked at; null where unconstrained. */
  low_band: Array<number | null>;
  /** How many decades of 45-degree branch the shape reading found. */
  diffusion_decades: WireFloat;
  /** Runs-test z of the base pool's best completed fit; null when it could not be computed. */
  residual_runs_z: number | null;
  /** Which reading fired, as a three-state label rather than a boolean. */
  triggered: string;
  /** The report's own wording, rendered rather than paraphrased. */
  sentence: string;
}

/** What `discover_start` committed to, before anything is fitted. */
export interface SearchPlanWire {
  job: string;
  candidates: number;
  levels: SearchLevelWire[];
  limit: number;
  floor: number;
  pool: string[];
  /**
   * Whether that pool is the caller's assertion or the search's starting point.
   *
   * True when nobody named a pool: the search then screens the default pool, and only if *that
   * pool's own completed fit* still leaves a systematic residual does it widen and screen again
   * (`docs/POOL_FROM_SPECTRUM_PLAN.md`). So the plan shown here is the first of up to two.
   */
  derive_pool: boolean;
  skeleton: string | null;
  mode: string;
  screen_chunk: number;
  refit_chunk: number;
}

/** A batch of tier-1 work, with how far the screen has got. `tasks` is null when it is done. */
export interface ScreenStepWire {
  tasks: ScreenTaskWire[] | null;
  /** Enumeration-only: never counts growth's own rows, so `screened <= total` always holds. */
  screened: number;
  total: number;
  /** Best-scoring topology so far, without its score -- a screening cost is not reportable. */
  best: string | null;
  /** True on the second pass, over a wider pool. `screened` and `total` restart with it. */
  widened: boolean;
  /**
   * How many topologies the growth stage (above the element limit) has screened so far. No
   * `total` exists for this -- growth generates candidates as it runs and cannot size a
   * denominator in advance -- so it is reported as a bare, ever-rising count.
   */
  grown: number;
  /** True while `next_screen` is driving the growth stage rather than the enumeration. */
  growing: boolean;
  /** The pool being screened right now. */
  pool: string[];
  /** The per-size breakdown of the space being screened now, which a widening replaces. */
  levels: SearchLevelWire[];
}

/**
 * One candidate as a results row: what it is, how well it fits, what it cannot pin down.
 *
 * Every criterion is on the row, not only the one that ranked it: they cost nothing to carry,
 * and `score` names which of them the ordering came from so the table can label its column
 * rather than print a bare number under a heading the reader has to guess.
 */
export interface CandidateRowWire {
  circuit: string;
  canonical: string;
  n_elements: number;
  n_params: number;
  complexity: WireFloat;
  /** Which criterion `score` is. `"ftest"` scores as AIC -- a test provides no axis. */
  criterion: string;
  score: WireFloat;
  aic: WireFloat;
  aicc: WireFloat;
  bic: WireFloat;
  caic: WireFloat;
  hqc: WireFloat;
  waic: WireFloat;
  p_waic: WireFloat;
  chi2_reduced: WireFloat;
  /**
   * RMS |Z_model - Z_data| / |Z_data|, as a fraction.
   *
   * The row's other accuracy numbers come from the *weighted* residuals, so their scale moves
   * with the weighting the search ran under; this one does not, and it is the same quantity the
   * Fit screen puts under a manual fit, which is what lets a row here be compared with one.
   */
  relative_error: WireFloat;
  n_unresolved: number;
  /** Parameters whose standard error exceeds their own value. */
  unresolved: string[];
}

/** A batch of tier-2 work, with the Pareto front of everything refitted so far. */
export interface RefitStepWire {
  tasks: RefitTaskWire[] | null;
  refitted: number;
  shortlisted: number;
  front: CandidateRowWire[];
  /**
   * Whether the search has another pass after this tier.
   *
   * Tier 2 running out is not necessarily the end: under a derived pool the completed fit is
   * the evidence the pool question needs, so a widening starts here and the driver goes back to
   * screening; or the best exhaustive fit still looks underfit and the genetic fallback opens
   * instead (`evolve` below says which). A driver that stopped at the first `tasks: null` would
   * report the narrow, unfallen-back-to pool.
   */
  more: boolean;
  /**
   * Which of the two `more` can mean: true when the fallback just opened, so the next call is
   * `discover_evolve` rather than `discover_screen` (a pool widening).
   */
  evolve: boolean;
  /**
   * Largest element count the exhaustive stage (and any pool widening) actually finished, sent
   * on every response rather than only once `evolve` is true -- so a driver can say what the
   * fallback is escalating past the instant it opens. Null before the first tier-2 pass ends.
   */
  complete_up_to: number | null;
  /** The element cap the genetic fallback would search up to, if it runs. */
  max_elements: number;
}

/**
 * One offspring for the genetic fallback's own tier 1, wire-safe as a plain tuple -- the same
 * shape :data:`~autocircuit.core.discover._EvolveTask` already has, field for field.
 */
export type EvolveTaskWire = [
  circuit: string,
  seed: number,
  warm: Record<string, number> | null,
  reference: number | null,
  warmAccept: number | null,
  needSearch: boolean,
  restarts: number,
  popsize: number,
  maxiter: number,
  tol: number,
];

/** One offspring's outcome: its polish, its search, either the fit's wire form or null. */
export type EvolveOutcomeWire = [FitResultWire | null, FitResultWire | null];

/** A batch of the genetic fallback's own tier-1 work: a fixed-length sliding window, not a
 *  whole generation (`evolve_plan`'s own docstring has the full protocol). `tasks` is null
 *  when the fallback is done, at which point the search's tier 2 answers from `discover_refit`
 *  again, on the fallback's own shortlist. A slot inside a non-null `tasks` is null when there
 *  is nothing left to propose for it -- dispatch nothing there, and report that slot's outcome
 *  back as null too. */
export interface EvolveStepWire {
  tasks: (EvolveTaskWire | null)[] | null;
  /** The fallback's own progress counter: a generation is the only honest denominator this
   *  stage has, mirroring `core.discover._evolve`'s `on_progress` calls on the command line. */
  generation: number;
  generations: number;
}

/**
 * The finished -- or stopped -- search.
 *
 * `completeness` and `summary` are the CLI's own sentences and are rendered verbatim. What a
 * search is allowed to claim is the part of this report that matters most and the part a
 * paraphrase would quietly get wrong: `complete_up_to` describes the *screen*, and
 * `refit_progress`, when it is not null, says that the ranking below it is partial.
 */
export interface ReportWire {
  /** The search this is the report of; the report screen asks the same worker for more later. */
  job: string;
  /**
   * Every candidate, grouped by the response it produces -- singletons included.
   *
   * The grouping is the structure of the answer and not an annotation on it: two topologies in
   * one class are exact reparameterisations, and no impedance measurement can prefer one. It
   * arrives grouped rather than being reconstructed here from rows that happen to score alike.
   */
  equivalence_classes: string[][];
  /**
   * Asserted elements the fit could not pin down, or null when nothing was asserted.
   *
   * Null and `[]` say different things: null is "no skeleton", `[]` is "the data tested it".
   * [measured] A non-empty list is what a *wrong* skeleton looks like -- it leaves no trace in
   * the residuals or in chi² (`docs/PARTIAL_TOPOLOGY_PLAN.md` §3.2).
   */
  unsupported_assertion: string[] | null;
  /** Per front row, how many distinct places the skeleton sits in it; above one is ambiguous. */
  skeleton_placements: Record<string, number> | null;
  n_evaluated: number;
  /** Zero unless the genetic fallback ran, in which case how many of its generations completed. */
  generations: number;
  complete_up_to: number | null;
  /**
   * The pool the spectrum chose, or null when the caller named one.
   *
   * Null and an untriggered choice are different answers: null means a pool was *asserted*, and
   * a choice with an empty `added` means the data was asked and had nothing to add. `sentence`
   * is the report's own wording and is rendered rather than paraphrased, for the same reason
   * `completeness` is -- and `completeness` already contains it.
   */
  pool_choice: PoolChoiceWire | null;
  /** Coverage reached before the pool was widened. Widening costs a completeness level. */
  base_complete_up_to: number | null;
  elapsed_s: WireFloat;
  pool: string[];
  mode: string;
  skeleton: string | null;
  /**
   * What every reported row was refitted under.
   *
   * The Fit screen adopts these three when a row is handed to it, because the hand-off's promise
   * -- that refitting there re-runs the same global search and lands in the same place -- holds
   * only while the settings match (`docs/STARTUP_AND_EDITING_PLAN.md` section 1). They come from
   * the search rather than from what this page asked for, and `refit_restarts` has no copy here
   * at all: it is the job's own default.
   */
  weighting: string;
  seed: number;
  refit_restarts: number;
  refit_progress: [refitted: number, shortlisted: number] | null;
  stopped: boolean;
  completeness: string;
  summary: string;
  criterion: string;
  criterion_label: string;
  /** The column heading for `score`: AIC's when the criterion is the F-test. */
  score_label: string;
  /**
   * What the criterion picks -- which is not what this report recommends.
   *
   * The recommendation is the simplest model that fits as well as any *and* whose parameters
   * the data resolves; the criterion is a penalty term, and minimising one routinely lands on
   * a circuit with a parameter whose standard error exceeds its own value. Both are marked.
   */
  by_criterion: string | null;
  /**
   * Why `by_criterion` differs from `recommended`, or null when they agree (or there is
   * nothing to compare -- no candidates, or the criterion is the F-test, which is a nesting
   * test rather than a chi-squared-band comparison). `"unresolved"` is the common case: the
   * criterion's pick has a parameter whose standard error exceeds its own value.
   * `"inside_band"` is the case that looks the same in a table and is not: every parameter of
   * the criterion's pick is resolved, and `recommended` was preferred only for being simpler
   * within the same statistical band. `"outside_band"` is the least common: the criterion
   * preferred a fit that is not even inside that band. Not yet surfaced in the UI; carried on
   * the wire so a reader of the raw report is not told the wrong one of these three reasons.
   */
  by_criterion_decline_reason: "unresolved" | "inside_band" | "outside_band" | null;
  candidates: CandidateRowWire[];
  pareto: CandidateRowWire[];
  recommended: string | null;
  unresolved_everywhere: boolean;
}

// -- What a skeleton excluded -----------------------------------------------------------------
//
// A pass of the same shape as the search, over the topologies the skeleton removed from
// consideration: it is screened in batches, it can be stopped, and what it may claim afterwards
// depends on how much of it ran. That last property is the reason it exists at all.

/** What `excluded_start` committed to, before any of it is screened. */
export interface ExcludedStartWire extends ExcludedReportWire {
  /**
   * The spectrum every screen in this pass runs against.
   *
   * The reported candidate's *fitted* response, not the measured data: an exact
   * reparameterisation reaches a noise-free target to machine precision, which the sample's
   * noise would mask. Python chooses it; this side only carries it to the workers.
   */
  target: SpectrumWire;
}

/** A batch of the pass, with how far it has got and what it has found so far. */
export interface ExcludedStepWire {
  tasks: ScreenTaskWire[] | null;
  screened: number;
  total: number;
  equivalents: string[];
}

/** What the pass may claim, finished or stopped -- the difference is inside `summary`. */
export interface ExcludedReportWire {
  job: string;
  /** The search this pass is about. */
  search: string;
  /** The reported candidate whose response the excluded topologies were screened against. */
  circuit: string;
  skeleton: string;
  size: number;
  /** Topologies of that size containing the skeleton: the ones the search evaluated. */
  kept: number;
  /** Topologies of that size that do not, and were therefore never fitted. */
  excluded: number;
  /** How many of those were actually checked. Below `excluded` when the pass was stopped. */
  screened: number;
  partial: boolean;
  equivalents: string[];
  elapsed_s: WireFloat;
  finished: boolean;
  stopped: boolean;
  /** The CLI's sentence, verbatim; it says whether the pass was complete. */
  summary: string;
}

// -- The structure probe, and the files that leave the browser --------------------------------

/** One relaxation read off the distribution. */
export interface DrtPeakWire {
  tau: WireFloat;
  f_peak: WireFloat;
  weight: WireFloat;
  fwhm_decades: WireFloat;
  ideal_fwhm_decades: WireFloat;
  /** Wider than this inversion makes an ideal Debye peak: a distributed process, so try a CPE. */
  broadened: boolean;
}

/**
 * A distribution of relaxation times, as `DRTResult.to_wire()` writes it.
 *
 * Advisory, and never fed back into the search: a DRT peak count read off a regularised
 * inversion of noisy data must not be able to delete the right answer from a search that still
 * calls itself exhaustive (`docs/DISCOVERY_V2_PLAN.md` §3.4). Check `well_described` first --
 * a spectrum the Debye model cannot represent still produces peaks, and they mean nothing.
 */
export interface DrtWire {
  version: number;
  n_relaxations: number;
  well_described: boolean;
  r_inf: WireFloat;
  r_polarisation: WireFloat;
  inductance: WireFloat;
  capacitance: WireFloat;
  lam: WireFloat;
  lam_rule: string;
  max_residual: WireFloat;
  rms_residual: WireFloat;
  tau: WireArray;
  gamma: WireArray;
  peaks: DrtPeakWire[];
  z_fit: WireComplexArray;
  residual_real: WireArray;
  residual_imag: WireArray;
  /** The CLI's own advice lines, carried verbatim. */
  hints: string[];
  summary: string;
}

/** One downloadable file, rendered in Python by the code the command line writes it with. */
export interface ExportArtifactWire {
  filename: string;
  mime: string;
  content: string;
}

/**
 * What build the worker is running; checked at start-up against what this bundle expects.
 *
 * Everything here is answerable by the first load stage, which is numpy only -- the handshake
 * that guards against a stale bundle, the two wire versions of the data path, the readers and
 * the criteria menu. The fitter's own versions arrive later, in `RuntimeWire`
 * (`docs/STARTUP_AND_EDITING_PLAN.md` section 3.2).
 */
export interface VersionsWire {
  bridge: number;
  spectrum: number;
  validate: number;
  formats: string[];
  /**
   * Which operations the first stage can already answer.
   *
   * The worker sends anything else only once scipy is in. It comes from the core because a copy
   * of the list here could disagree in the direction that matters: an operation the front end
   * believed was light would be answered "scipy is not installed" instead of answered.
   */
  light_operations: string[];
  /** The model-selection menu, from the registry in the running build rather than from here. */
  criteria: CriterionWire[];
  default_criterion: string;
}

/** What the second load stage adds: the versions of the parts that need scipy. */
export interface RuntimeWire {
  fit: number;
  drt: number;
}

/** A spectrum the user has loaded, with the bookkeeping the UI adds around it. */
export interface LoadedSpectrum {
  /** Stable across trims, so a spectrum keeps its identity in the table when its window moves. */
  id: string;
  /** The file it came from, as the user named it. */
  label: string;
  /** As read, before any trimming. Kept so the window can be widened again. */
  original: SpectrumWire;
  /** What every other screen sees: `original` restricted to the current frequency window. */
  current: SpectrumWire;
  validation: ValidationWire | null;
  validationError: string | null;
  validating: boolean;
}
