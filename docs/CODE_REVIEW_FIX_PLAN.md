# Code review fix plan (2026-12-17)

A read-only review of `src/autocircuit` by five subagents. One ran the health checks; the other
four each reviewed an area: discover; fit, elements and stats; enumerate, interpret, spice and DRT;
and io, CLI and web. Every finding below was confirmed by a script or traced through the code;
the ones marked **[spot-checked]** were also re-run independently before this plan was written.
Findings that could not be substantiated were dropped.

## 0. Baseline

| Check | Result |
|---|---|
| `pytest` (full) | 1135 passed, 19 skipped (ngspice absent), 0 failed, 27 min 44 s |
| `mypy` (strict config) | clean, 38 files |
| `ruff check` | clean |
| `ruff format --check` | **35 files would be reformatted** (formatting only) |
| `npm run check` | clean (tsc, schematic gate, samples-check) |

The suite is green, so every item below is a defect **no existing test covers**. Each fix lands
with a regression test that fails before the fix.

## 1. Gates that apply to every phase

- **G-EV5.** `benchmarks/ev5_fingerprint.py --mode exhaustive,auto,evolve` must be byte-identical
  before and after, on all three `REFERENCES`. Phase B is designed to change only the report text
  on paths those references do not take. A fingerprint change is investigated, never waived.
- **G-O1.** `benchmarks/o1_objective.py` stays byte-identical. The objective must still never
  reach a number.
- **G-check.** `mypy --strict`, `ruff check`, and `npm run check` / `npm run smoke` whenever
  `web/` or the bridge is touched.
- **Targeted tests per phase, one full `pytest` at the end** (the full suite takes about 28 min).

## 2. Phase A: wrong numbers in core (highest priority)

| # | Where | Defect | Fix |
|---|---|---|---|
| A1 | `core/circuit.py` `_canonicalize_values` (~l.479-503) | **[spot-checked]** Groups siblings by `_canonical(child)`, which sorts leaves, so it swaps parameter blocks whose layouts differ. On `p(R1,C1)-p(C2,R2)`, `[100,1e-6,1e-9,10]` becomes `[1e-9,10,100,1e-6]`: a capacitance is moved into a resistor slot. `fit.py` applies this to every restart's start vector and to the restart-uniqueness check, so mode 1 (user-written circuits) gets corrupted starts and can raise false "not unique" warnings or hide real ones. | Group by an order-preserving structural key (the unlabelled `_format` string). Equivalently, permute only branches whose leaf-code sequences are identical. Test: the impedance is invariant under `canonicalize_values` for mixed-order siblings. |
| A2 | `core/interpret.py` `_limit` (~l.462-478) | The convergence test uses an absolute slack of `LIMIT_RTOL * max|Z|`. With a small ESR under a large spectrum, the reported `r_inf`/`r_dc` is off by 10-100x: `R1=0.01` reads as 0.122 (n=0.5) or 1.03 (n=0.4). The value is marked **invariant** and feeds `r_polarisation` and the `model` objective's `r_dc`. | Test convergence relative to the value itself and `floor`. Require the last two decades to agree. Return `None` otherwise. |
| A3 | `core/interpret.py` `_cancel`, `_modes_from_roots` (~l.337-380) | `np.roots` splits repeated roots by about 1e-8 (double) to 6e-6 (triple), which exceeds `CANCEL_RTOL=1e-6` and the real/complex threshold. Equal-tau blocks then lose a pole or report a fake resonance with Q around 1e8. **This breaks invariance across an equivalence class**: `R1-p(R2,C1)-p(R3,C2)` with equal tau and `R1-p(R2+R3,C)` disagree. | Reduce the rational function with a polynomial GCD (or a multiplicity-aware cancellation) before taking roots. Classify a root as real when its imaginary part is relatively small (about 1e-5). Test: the equal-tau pair above gives identical poles and zeros. |
| A4 | `core/interpret.py` `_block_tau` (~l.570), shares (~l.610-640), zero parameters, `interpret_class` (~l.880-900) | (a) A negative R with a CPE makes `float ** fractional` complex, and `math.isfinite` then raises `TypeError`, crashing the report. (b) The share denominator includes skipped blocks, so the shares sum to less than 1. (c) A zero parameter empties the interpretation with no note. (d) When the class median is 0 and members disagree, the spread is `inf`, a bare `Infinity` in CLI `--json`. | (a) Guard non-positive values before the power and add a "not passive" note. (b) Sum only the reported blocks. (c) Emit a note. (d) Emit `None`. |
| A5 | `core/stats.py` HQC | The guard is `log_n > 0`; it should be `log_n > 1`. For n < e, HQC is finite and rewards parameters. Reachable only with one frequency point. | Fix the guard and add a test. |

## 3. Phase B: report sentences that contradict the numbers (`core/discover.py`)

This project's rule is that honest reporting outranks a satisfying answer. Each item below is a
report that looks healthy and is not.

| # | Where | Defect | Fix |
|---|---|---|---|
| B1 | `_best_runs_z` (~l.2354, 2660) | **[spot-checked]** Empty input returns `-inf` rather than NaN, which `descriptors.py` uses for "not run". When the feasibility filter removes every candidate, (i) `--pool auto` widens with the sentence "runs z -inf", (ii) the genetic fallback fires, and (iii) the report says the best fit "still showed a systematic residual", although no fit existed. | Return `nan`. State explicitly that no candidate survived the feasibility filter. |
| B2 | ~l.2302-2308, 2400 | `choose_pool` runs before the `remaining > 0` check. When the time budget is already spent, `pool_choice.added` claims elements were added that were never searched. | Clear `added` (or add a "not searched" state) when widening is skipped. |
| B3 | ~l.3207-3223 | The `mode="auto"` fallback drops `evolved.refit_progress`, so the "only N of M shortlisted have fitted parameters" warning disappears. This is exactly what `_with_refit_note` exists to prevent. | Propagate the field. |
| B4 | ~l.979 | The growth note prints the constant `GROWTH_WIDTH` (4), not the width actually used. | Store `growth_width` on the result **outside `to_dict()`**, or EV5 changes (see `PARAM_BUDGET_PLAN.md` phase 3). Print the width actually used. |
| B5 | `_evolve` parallel time-limit branch (~l.3113-3131) | Finished outcomes are dropped on a time-limit break: only the futures still running are sent. Between 1 and `workers`-1 fits are lost, and `n_evaluated` is understated. | Merge the finished outcomes into `drain` before `plan.send`. |
| B6 | ~l.2382 | After pool widening, `candidates[:5]` is the base pool's top five, not the overall top five, so a better widened candidate never seeds the genetic search. | Sort by score first. |
| B7 | ~l.882-892 | With `max_params` and `complete_up_to == 0`, an exhaustive run is described as "sampled, not exhaustive". | Check `max_params` before the `< 1` branch and word the case. |
| B8 | `pareto_front`, the `sort` calls | A NaN score (`waic` with non-finite leverage) is never dominated and orders arbitrarily. | Map non-finite scores to `inf` in one shared key, as `_refit_order` already does. |
| B9 | ~l.2226-2255 | `mode="evolve"` accepts `max_params`, `exhaustive_limit` and `growth_width`, then ignores them. | Raise `ValueError` for `max_params`, following the skeleton precedent. Document the other two, or reject them too. |

## 4. Phase C: input readers (`io/*`, `cli/main.py`)

A wrong reader means wrong data, and every number downstream inherits it. The target user cannot
detect it.

| # | Where | Defect | Fix |
|---|---|---|---|
| C1 | `cli/main.py` `main` | **[spot-checked]** `IOFormatError` derives from `Exception`, so the commonest user error (a bad file) prints a full traceback. | Catch it and print `error: ...`, exit 2. |
| C2 | `io/__init__.py` `read`, `read_many` | A Touchstone file that fails its own parse silently falls through to `generic_csv`, which reads S11 magnitude and angle as Re/Im and drops the GHz scaling. | When the extension or content sniff positively identifies a reader, raise that reader's error. |
| C3 | `generic_csv._classify_header`, `_UNIT_SUFFIXES` | **[spot-checked]** A unit suffix is stripped and never applied: `Frequency_kHz,Real_kOhm` reads 1 kHz as 1 Hz and 2 kOhm as 2 ohm. | Carry the multiplier (k, M, G for Hz; m, k, M for Ohm). Refuse units it does not know. |
| C4 | `generic_csv.py:353` | The phase-unit heuristic `any(|phase| > 3.2)` reads small degree values as radians: -3 deg becomes -3 rad. A `(deg)` header is ignored. | Use the header unit when present. Warn when falling back to the heuristic. |
| C5 | `_detect_delimiter`, `_canon`, `_split_line` | A `;` delimiter with decimal commas is detected as comma-delimited. Quoted headers and quoted cells never match. | Prefer `;` when it is on every line, then convert decimal commas. Unquote via the `csv` module. |
| C6 | `generic_csv.read_many` | A blank line after the header, or a trailing footer, breaks the browser path while the CLI accepts the same file. The CLI silently merges two sweeps into one spectrum. | Treat a block as a sweep only if it has a header or at least 3 numeric rows. Warn on dropped blocks. |
| C7 | readers / `Spectrum` | One f = 0 (DC) row rejects the whole file. | Drop f <= 0 and non-finite rows in the readers, with a warning. |
| C8 | `keysight.py` | `"Frequency[Hz]","Z[ohm]"` headers are not recognised, and the units in brackets are ignored. | Strip and apply bracketed units. **Verify against a real Keysight export or the manual first.** |
| C9 | `touchstone.py` (~l.140) | In a v2.0 file, Z/Y data are multiplied by z0 (a x50 error), and `[Two-Port Data Order]` is ignored. | Read `[Version]` and `[Two-Port Data Order]`. **Verify against the Touchstone 2.0 specification first**; the reviewer could not. |
| C10 | `cli/main.py` `_load`, the readers' `**hints` | `--negate-imag` and other hints are silently ignored by readers that do not use them. | Warn (CLI) or add a `metadata["warnings"]` entry when a hint goes unused. |
| C11 | `generic_csv` vs `zview` | **[spot-checked] Sign convention, which needs a decision (section 7).** The generic reader treats a bare `Z''` as -Im(Z) and negates it, and reads `-Z''` as-is. So a standard `-Z''` column (positive for a capacitor) comes out inductive. The zview reader treats `Z''` as Im(Z). The same columns therefore get opposite signs depending on header text. | See section 7. |

## 5. Phase D: minor and robustness

| # | Where | Fix |
|---|---|---|
| D1 | `core/spectrum.py` | `@dataclass(frozen=True, eq=False)`. `==` and `hash` currently raise. |
| D2 | `core/wire.py` `encode_payload` | Convert `np.generic` via `.item()`. |
| D3 | `core/fit.py` `_Problem.__init__` | Raise when a user-supplied log-scale bound is <= 0, instead of clamping it to 1e-300. |
| D4 | `core/fit.py` `search_space` | Use the arithmetic mean as the start for linear parameters. It only affects the preview curve; no number changes. |
| D5 | `core/spice.py` | Say in the netlist comment that the ladder error is **per element**. Optionally verify the assembled netlist. |
| D6 | `core/drt.py` `_linear_solve` | Guard spectra with fewer than 3 points. |
| D7 | `web/job.py`, `web/bridge.py` | Make a duplicated `submit_screen`/`submit_refit` idempotent. Reject a string `pool` other than `"auto"`. Name the missing key instead of a bare `KeyError`. |
| D8 | `core/fit.py` `cost` vs `cost_vectorized` | The two treat non-finite values differently (penalty for the whole candidate versus per element). **Measure only.** Unifying them would change DE trajectories, and therefore EV5. Ship only with a G-EV5 investigation, so this plan does not include it by default. |
| D9 | repo-wide | `ruff format`: a separate, mechanical commit at the very end, so no fix diff is buried in reformatting. |

Out of scope here: an inductor Q readout in the `model` objective, which is a feature gap and
not a defect.

## 6. Execution

Four implementation subagents (`sonnet`) on **disjoint file sets**, so they can run in parallel
without stepping on each other:

1. **A + D1-D4**: `core/circuit.py`, `core/interpret.py`, `core/stats.py`, `core/spectrum.py`,
   `core/wire.py`, `core/fit.py` (bounds and start only).
2. **B**: `core/discover.py` only.
3. **C (minus C11)**: `io/*`, `cli/main.py`.
4. **D5-D7**: `core/spice.py`, `core/drt.py`, `web/job.py`, `web/bridge.py`.

Each subagent writes a failing regression test first, fixes, and runs its own module's tests.
Subagents 1 and 2 also run G-EV5. Then one full `pytest`, G-O1, `npm run check`/`smoke`, and the
D9 formatting commit.

## 7. Decision needed: `Z''` sign convention (C11)

- **Option 1 (recommended).** `Z''` means Im(Z), as in ZView and `Z = Z' + jZ''`. `-Z''` and
  `-Im(Z)` are negated. Both readers then agree. This changes what an existing generic CSV with a
  bare `Z''` header reads as.
- **Option 2.** Keep the bare `Z''` behaviour; only fix `-Z''`/`-Im(Z)` and add a warning
  whenever a bare `Z''` is interpreted. The disagreement with the zview reader stays.

## 8. Outcome (2026-12-19)

Implemented by four parallel subagents plus one follow-up agent, then reviewed.

- **Done:** A1-A5, B1-B9, C1-C11, D1-D3, D5-D7. C11 follows the user's decision: `Z''` is
  Im(Z) and an explicit leading minus is negated, in both the generic CSV and ZView readers.
  Follow-ups: `web/job.py` sets `growth_width_used`; `ObjectivePanel.tsx` accepts a null class
  spread; the "unasked" pool sentence in `descriptors.py` no longer claims a search that did not
  run; `benchmarks/measured/datasets.py` drops the now-redundant `negate_imag` hint for the
  Kendall dataset (bit-identical Z either way).
- **Changed during review:**
  - B8 first mapped every non-finite score to `inf`, which would have ranked an exact fit
    (`-inf`, SSR == 0) last. Now only NaN is demoted, and only NaN is kept off the front.
  - B9 first also refused `exhaustive_limit` and `growth_width` under `mode="evolve"`. That broke
    EV5's own benchmark, which passes them to every mode. Only `max_params` is refused, as
    section 3 specified.
- **Not done:**
  - D4: `search_space`'s `start` is the fit template for parameters a partial `initial` does not
    name, so it is not preview-only.
  - D8: measure-only by design.
  - D9: `ruff format`, kept for a separate commit.
  - The `SystemExit` exit-code half of C1: `tests/test_cli.py` relies on it.
- **Noticed, not changed:** the Keysight reader reads `THR` (radians on the instrument) as
  degrees, and an existing fixture depends on it. Needs a real export before it is touched.
- **Gates:**
  - G-EV5: byte-identical (`--mode exhaustive,auto,evolve`, all three references).
  - G-O1: byte-identical.
  - Full `pytest`: 1196 passed, 20 skipped, 0 failed.
  - `mypy` and `ruff check`: clean.
  - `npm run check` and `npm run smoke`: pass.

### 8.1 Second review (2026-12-19)

A `/code-review` of the result found five defects in the fixes themselves. All five are fixed,
with tests in `tests/test_review_fixes_followup.py` and `tests/test_discover_review_fixes.py`:

- **Format identification was too eager.** The C-phase rule ("an identified reader's failure
  is not passed to the generic reader") counted every content guess as an identification. That
  included a free-text `#` comment mentioning S and RI, which then made a plain CSV unreadable.
  Now only an extension, or a signature line no other format writes, identifies a file:
  `io/__init__.py`'s `_identified`, and `_is_touchstone_option_line` for a real option line.
  Weaker guesses still fall back to the generic reader.
- **The B2 pool sentence was false.** When the budget was spent, codes the band had admitted
  went into the "none survived the band" sentence. `PoolChoice.unsearched` now holds them, and
  the sentence says the time budget ran out before the widened pool was searched. The new field
  is not in `to_dict`.
- **Area-normalised impedance units were refused.** `Ohm cm2`, `Ω·cm²` and `ohm*cm^2` raised
  "unknown unit". They are now read with only the ohm prefix applied, and a warning says the
  fitted values are per area.
- **The bridge's missing-key message relabelled unrelated lookups.** Every KeyError named after
  a string absent from the payload was renamed. Now only a lookup on the payload itself (a
  `_Payload` dict subclass) is renamed.
- **The parsimony tournament still keyed on raw NaN scores.** It now uses `_score_key` like the
  plain branch.

Noticed and not changed: a file with a `Freq (Hz)` and `Z'` header is sniffed as ZView. The
ZView reader ignores header units, so `Z' (kOhm)` is read unscaled on that path. This bug
predates the C phase.
