# CLAUDE.md

## Language policy

- **Conversation with the user: Japanese.**
- **Everything else: English.** This includes code, identifiers, comments, docstrings,
  documentation, commit messages, CLI messages, log output, test names, and Web UI strings.
- Do not mix Japanese into source files or docs, even in comments.

## Model / cost policy

Fable and Opus are very expensive. Delegate work to cheaper models via subagents:

- **Simple investigation** (locating code, summarizing a file/library, checking a format spec,
  routine web lookups): spawn a subagent with `model: "haiku"`.
- **Simple implementation** (boilerplate, a well-specified function, straightforward tests,
  format readers following an existing pattern, mechanical refactors): spawn a subagent with
  `model: "sonnet"`.
- Reserve the main (expensive) model for architecture decisions, numerical-algorithm design and
  debugging, fitting/optimization logic, and anything with subtle correctness requirements.
- When a task decomposes into several independent simple parts, run the cheap subagents in
  parallel.

## Project overview

### Purpose

**AutoCircuit takes measured impedance-vs-frequency data of an electronic component and
returns both the equivalent-circuit topology and its parameter values.** Three sentences say
what that is for, and they are the tie-breaker whenever a design decision is arguable:

1. **Search the circuit out of the data, parameters included.** Not "fit a circuit the user
   already wrote down" — that is one supported mode, not the goal. The goal is that the data
   chooses the topology *and* the values.
2. **The circuit is a means, not the end: the target is what is inside the part.** Impedance is
   swept over many frequencies on a ceramic (or another passive component), the equivalent
   circuit is extracted, and the circuit is then read as internal structure — grain versus grain
   boundary, dielectric loss, electrode and interface contributions, ESR/ESL and skin effect.
   **The only input is the spectrum: frequency and impedance, and nothing else.** No sample
   geometry, no part number, no material data sheet. This is a decision, not a gap to be filled
   later, and it draws a hard line through what "internal structure" may mean here — see the
   consequence below.
3. **Automate the two steps that used to require an expert, so that a non-expert gets the same
   answer.** Historically a human chose the topology and hand-picked fitting initial values, so
   the result depended on who ran it. Both steps are to be automated well enough that an analyst
   with little background reaches a defensible answer.

Consequences that follow from those three, and that outrank local convenience:

- **A knob the target user cannot set correctly is not a feature.** Point 3 is broken by any
  required input that only an expert could supply — initial values above all, but also
  algorithm internals. Budget-shaped controls ("how long", "how thorough", "how large a
  circuit") are the user's; search internals must have measured defaults instead of being
  handed over. "What kind of part is this?" is *not* a budget control and is ruled out by the
  next consequence.
- **The automatic path takes the spectrum and nothing else; every other input is an optional
  narrowing the user asked for.** `pool` and `skeleton` (mode 2) stay, because a user who does
  know something about the part may say so and the report already states what the constraint
  excluded. But nothing beyond frequency and impedance may ever be *required*, and the software
  must not ask what kind of part this is — that question is precisely the expert judgement
  point 3 exists to remove, and a non-expert's wrong answer to it would silently narrow the
  search. Whatever the search would have gained from an answer must instead be **derived from
  the spectrum's own shape**: presence of a resonance, the low-frequency slope, a 45-degree
  diffusion branch, the number of relaxations the data can distinguish.
- **Geometry-free quantities are in scope; absolute material constants are not, and never will
  be.** Z(f) fixes a capacitance; it cannot fix a permittivity, because the two differ by A/d,
  a factor the spectrum does not contain. So permittivity, conductivity, layer thickness and
  every other quantity needing an absolute length or area are **out of scope by decision** —
  not "not yet". What survives the geometry ban is a large and useful set, and it is the set to
  build out: ESR, ESL, self-resonant frequency, Q, tan δ, time constants τ = RC, relaxation
  frequencies, the number of relaxations the data can actually distinguish, each block's share
  of the total polarisation, and dimensionless *ratios* such as grain-to-grain-boundary
  capacitance. Those are internal structure stated in the only terms the input supports.
- **Point 2 is under way and not finished.** `core/interpret.py` computes the geometry-free
  readouts from a fitted circuit -- `autocircuit fit --objective interpret`, and
  `objective.interpretation` in the `--json` report. What it is built around is the split that matters: every quantity is marked
  **invariant** (the same for every topology in the equivalence class, because it is a property
  of `Z` -- terminal resistances, self-resonance, tan delta, and the poles and zeros of `Z(s)`)
  or **form-dependent** (a feature of the tree that was reported, such as a block's `R*C`).
  Gate I1 has both halves: the invariant quantities must agree across an exact
  reparameterisation, *and* the form-dependent ones must be seen to disagree, because a label
  nothing can falsify is not a label. The **discovery** report carries one on both front ends
  (`discover --objective interpret`, and the Report screen's panel), and it reads the recommendation's
  *whole equivalence class* rather than the recommendation alone -- [measured] the class agrees on the invariant quantities to
  2e-11 across independently fitted members, and disagrees about how many relaxations the part
  shows, which is exactly the reading a non-expert would otherwise take as a finding.
- **Honest reporting outranks a satisfying answer**, because point 3 removes the expert who
  would otherwise catch an over-claim. This is why discovery reports a Pareto front and
  equivalence classes rather than "the answer", and why every claim below is either measured or
  marked as not.

### Objectives — what the user wants out, which is not what the search does

There are two reasons to bring an impedance spectrum here, and they want different reports from
the *same* analysis:

- **`model`** — an equivalent circuit to use, typically in a simulator. Deliverable: the SPICE
  subcircuit plus the band it is valid over. Readouts: ESR(f), ESL, self-resonant frequency, Q,
  minimum |Z|, tan δ, DC resistance. Bode is the plot that matters. Its claim is complete and
  checkable from the data alone: *this reproduces the measured Z over this band*.
- **`interpret`** — what the spectrum says is happening inside the part. Deliverable: the
  processes the data can distinguish — how many relaxations, each one's τ and relaxation
  frequency, each block's share of the total polarisation, the CPE exponent as a measure of how
  distributed a process is, whether there is a diffusion branch and of which kind, and
  dimensionless ratios such as grain-to-grain-boundary capacitance. Nyquist and DRT are the
  plots that matter. Its claim is always conditional.

**Objective and mode are orthogonal axes and must not be conflated.** The mode says how much of
the topology the user fixes and it changes the *search*; the objective says what the user wants
out and it must change **only the report**.

**The invariant: the objective never reaches a number.** `discover()` and `fit()` do not take it
— it is a parameter of the reporting layer, so the rule is enforced by construction rather than
by convention. Two people with the same spectrum must get the same circuit and the same values
whatever they came for; the moment an objective narrows the pool, reorders the Pareto front or
changes what is recommended, the analyst-independence that is this project's whole differentiator
against ZView is gone. Nothing upstream needs to differ, and that was checked rather than
assumed: the pool is derived from the data rather than fixed (see the consequence above, and
`docs/POOL_FROM_SPECTRUM_PLAN.md` — the CLI default is now `--pool auto`, which searches
`("R","C","L","CPE")` and widens it only when *that pool's own completed fit* leaves a
systematic residual, because the obvious shape detector was built and measured not to separate
the composite spectra that matter; the browser is not yet wired), every element exports to
SPICE because `core/spice.py` synthesises
ladders from the impedance function rather than per element, and
parsimony-with-every-parameter-resolved is the right recommendation rule for both.

**Gate O1 — the objective changes no number.** The full pipeline run under both objectives on the
same spectrum and seed produces a **byte-identical** `DiscoveryResult` wire payload; only the
rendered report differs. Fingerprint it the way EV5 does. **Implemented and measured** on all
three references (`benchmarks/o1_objective.py`, `docs/OBJECTIVE_PLAN.md`), and it has two halves:
the byte comparison, and the *structural* one that actually holds the property — `discover()` and
`fit()` take no objective and neither module imports the reporting layer, so a value that cannot
reach the search cannot change it.

**Why the split exists at all is the equivalence classes, not the vocabulary.** `R1-p(R2,C1)` and
`p(R1,C1-R2)` fit the same data to 1.2e-15. Under `model` that is harmless — same terminal
behaviour, either one exports and simulates identically, and asking which is "right" has no
content. Under `interpret` it *is* the question: whether R2 is a grain boundary or an electrode
interface is exactly that difference in form, and the spectrum does not contain the answer. So
what the objective legitimately changes is **how loudly the report says the data cannot decide** —
loudest under `interpret`, where a non-expert is most likely to read a topology as a mechanism.

**Multi-condition (temperature- or bias-series) joint fitting is out of scope, by decision.**
An earlier draft of this file argued that several sweeps at different temperatures or bias
points, fitted to one circuit simultaneously with an Arrhenius law across conditions, is the
only instrument available here that can *break* an equivalence class (`R1-p(R2,C1)` versus
`p(R1,C1-R2)`), and stays inside the frequency-and-impedance rule because it only adds more
spectra. **That argument is withdrawn, not because it does not work — a full implementation was
built and measured to work (`docs/IMPACT_PLAN.md` §3, gates A1-A4 passing) — but on
reconsideration of where the boundary of this software sits.** A temperature or a bias point is
an experimental condition, not a property of `Z(f)`, and deciding *what physical law* the part's
parameters follow across those conditions (Arrhenius, as opposed to Vogel-Tammann-Fulcher, a
power law, or none) is squarely the analyst's own physics judgement to make outside this
software, not a narrowing this software should offer even as an opt-in candidate — unlike
`pool` and `skeleton`, which narrow *which circuit elements* may appear and leave every physical
interpretation of the fitted numbers to the analyst. This software's job stops at producing the
per-condition circuit and its parameters; relating those parameters across conditions is out of
scope the same way permittivity and geometry are. See `docs/IMPACT_PLAN.md` §3 for what was
built and why it was withdrawn rather than shipped or reworded.

### Modes

Three modes, which differ only in how much of the topology the user fixes (and note that this is
an axis orthogonal to the objective above):
1. **Manual topology**: the user supplies the whole equivalent circuit; AutoCircuit fits all
   parameters **without any user-supplied initial values** (global optimization; this is the key
   differentiator vs. ZView).
2. **Partial topology** (implemented, gates measured; see `docs/PARTIAL_TOPOLOGY_PLAN.md`):
   the user supplies a *skeleton* — the
   part they already know is there, such as a series ESR/ESL on a capacitor or an electrolyte
   resistance on a cell — and the search adds the remaining elements. The candidate space is
   defined generatively, as every topology that reduces to the skeleton once the added elements
   are removed, so it is enumerated by growing the skeleton rather than by filtering the full
   space. (A skeleton is a *constraint*; `discover(seeds=...)` is a *hint* that merely adds
   circuits to the candidate list. They are not the same feature, and a seed that does not
   contain the skeleton is an error rather than a silent choice between them.)
3. **Full auto**: both the circuit topology and its parameters are discovered automatically,
   reported as an accuracy-versus-complexity Pareto front plus equivalence classes — never as
   a single "the answer", because different topologies are frequently exact
   reparameterisations of one another. Exhaustive enumeration up to 5 elements, with the
   genetic search as a fallback above that (see `docs/DISCOVERY_V2_PLAN.md`).

**A user-supplied constraint narrows what the report is allowed to claim, and saying so is not
optional.** Mode 2 is the same shape as two failures this project has already measured — a
screening budget that drops the truth while its equivalents stay on the shortlist, and a DRT
peak count that would delete the right answer from a search still calling itself exhaustive
(`docs/HANDOFF.md` §3, `docs/DISCOVERY_V2_PLAN.md` §3.4). In all three the report still *looks*
healthy. So a constrained search must state its constraint in `complete_up_to`'s sentence
("every plausible topology up to N elements **that contains this skeleton**"), and must report
which equivalence-class members the skeleton excluded: choosing between forms the data cannot
distinguish is something the user did, never a finding.

Other pillars: full ZView-equivalent element set plus skin-effect and Maxwell-Wagner support,
SPICE netlist export (with RC/RL ladder synthesis for fractional elements), readers for common
instrument formats (ZView/Solartron, Keysight CSV, Touchstone, generic CSV), CLI first, then a
static-site Web UI running the same core via WASM (Pyodide).

### Start here

1. `docs/HANDOFF.md` — current state, environment quirks, and the hard-won facts that must not
   be re-derived or accidentally "fixed".
2. `docs/IMPLEMENTATION_PLAN.md` — the overall design. Claims marked **[measured]** are
   backed by `benchmarks/`; do not contradict them without re-running the benchmark.
3. `docs/DISCOVERY_V2_PLAN.md` — exhaustive-first topology discovery. **Implemented**; kept
   because its corrections record why several obvious-looking choices are wrong.
4. `docs/PARTIAL_TOPOLOGY_PLAN.md` — skeleton-constrained discovery (mode 2 above).
   **Implemented; gates P1–P4 measured.** Its §3 is the part that matters — what a constrained
   search is allowed to claim — and §3.2 is where a guess was replaced by a measurement: a
   wrong skeleton is invisible in the residuals and in chi², and surfaces only as an asserted
   element the fit had to switch off.
5. `docs/WEB_UI_PLAN.md` — phase 6, web UI. **Complete: all seven steps done and measured**, and
   the site is live at <https://toshihiroiguchi.github.io/AutoCircuit/> (a lossless
   `FitResult` across a worker boundary, so the browser fans out both tiers, 287 s → 123 s; the
   Data screen, whose Lin-KK verdicts match the CLI's digit for digit; the Fit screen, whose
   fits match the CLI's to every reported digit — gate W1; the Discover screen, whose search
   matches the CLI's front row for row — gates W2 and W4; the Report screen, whose downloads
   are the files the CLI writes — gate W6; and the finish — example data, light/dark, honest
   loading states, and a deployment workflow that gates on the type check and the Pyodide smoke
   run). Its §2.3 is where a browser contradicted a number taken from Node, §2.4 is
   where a measurement retired an assumption the transport had been designed around (a fit is
   *not* bit-reproducible across interpreters, only its reported digits are), §2.5 is where
   a measurement showed one clause of a gate to be unachievable — tier-2 progress cannot stream
   once a second, because one refit takes several — and the gate was rewritten around what was
   measured rather than quietly reinterpreted, §2.6 is where a report that can be *stopped*
   turned out to need a weaker sentence than the one it was written with, §2.7 is where a
   step shipped with two of its gates still open and said so instead of reading them down, and
   §2.8 is where those two were answered in opposite ways. **W3 is met on a rested machine and
   missed on a loaded one** — the cold start went ~13 s → ~5 s once the build began shipping
   bytecode instead of source, so a first fit is finished ~6.6 s after navigation when this
   machine is rested and ~13 s when it is not, which is reported as the pair it is rather than as
   the flattering half — and **W5 is retired**: its `file://` half was measured to be
   impossible for any packaging of this application, and its offline half was declined rather than
   built, because a service worker would put a cache between every visitor and a site that
   republishes on every push. A gate written from an expectation is withdrawn with the measurement
   beside it, never reworded into something the build already does.
6. `docs/METRICS_AND_UX_PLAN.md` -- the seven model-selection criteria and six UI questions.
   **Implemented; gates M1-M3 measured.** Its §2.3 is where WAIC had to be given a stated
   approximation rather than refused or faked, §2.4 is why an F-test is offered as a *test* and
   never as a score, §2.5 is what a criterion is not allowed to change (the recommendation), and
   and §1.5 is where **both** versions of the obvious cold-start fix were built and neither
   survived its own measurement: a document's preload cache does not serve a Web Worker's fetch
   (17 MB downloaded twice), and doing it inside the worker cut the stage it targeted by 3-4x
   while making the *total* worse, because the load is bandwidth-bound. The stage breakdown said
   win and the total said loss; that is the part to remember.
7. `docs/SCREEN_STATE_PLAN.md` — where a result lives and where it is shown. **Implemented; gates
   G1–G4 measured.** Its §3 is the one to read before wiring any two screens together: it
   enumerates five arrangements for the Discover→Fit hand-off and rejects the obvious one, because
   installing a Pareto row as "the fit" converts *one of several topologies the data cannot tell
   apart* into an assertion. §7's G2 is that argument measured rather than asserted — the search's
   refit and an independent refit on the Fit screen agree to every digit (AIC −324.335,
   χ² 0.13180), so carrying the values across would save a refit and change nothing. The rule this
   phase establishes is *a result belongs to the session, a screen owns only what is being typed*;
   the corollary is that a screen which may not hand its result on owes the user a full view of
   it, which is why Discover now plots. §8 records where a "before" measurement was
   over-claimed at a 200 ms sampling interval and was left as the timeline it is rather than
   restated.
8. `docs/STARTUP_AND_EDITING_PLAN.md` — three questions the deployed site raised, and the three
   different kinds of answer they got. **Implemented; gates E1–E5 measured.** Its §1 is the one to
   read before touching the Discover→Fit hand-off: carrying the *topology and not the fit* is
   right and stays, but the sentence it prints ("refitting there lands in the same place") was
   false whenever the search had been run at a weighting or seed the Fit screen did not share —
   measured as the same topology coming back with a capacitance 2.6× different — so the settings
   now travel with the topology. §2.2 is why *moving* an element is one Python operation
   (`move_subtree`) rather than a remove and an insert the browser re-derives a path for. §3 is
   the staged load: **scipy is 18.3 MB of the 41 MB a first visit fetched and nothing on the Data
   screen uses it**, so the page comes up on numpy and fetches the fitter behind it — which is
   *not* the prefetch `METRICS_AND_UX_PLAN` §1.5 rejected, because nothing is fetched earlier than
   before, only later. §6 is where splitting the bytecode overlay the obvious way produced a
   22-byte file that broke nothing and would have cost every visitor a recompile. **§8 is the
   second half of §3 and was added after the site had been live for a while**: making the page
   usable sooner did not make it *look* unfinished while it was, and [measured] a first visit from
   GitHub Pages is 22.3 s to read data and 28.5 s to fit, spent staring at a fully painted page
   whose only disclaimer was an eleven-point caption in the header. The load state now sits in the
   content column, the tab strip marks what is not live, and the finish is announced instead of
   merely ceasing — and there is still no progress bar, because `loadPackage` reports no bytes and
   an animated bar would look identical to a dead worker. **§9, added 2026-09-13, prices the one
   lever §8.3 left unpriced: is the stdlib bytecode (2.5 MB -> 7.1 MB, `precompile.mjs`) worth its
   4.51 MB over a real link, measured rather than assumed from a Node-only, no-transfer-cost
   number.** A byte-rate-limited server (`web/scripts/serve-throttled.mjs`) and a variant build
   that ships the stdlib pristine (`set-stdlib-variant.mjs`) found **the bytecode wins at every
   rung tested, cold and warm** — including 0.67 MB/s, this project's own measured GitHub Pages
   rate: the pristine build is slower to "data ready" (27.13 s vs 25.61 s) and "fit ready"
   (56.95 s vs 55.00 s) even there, because compiling 559 stdlib modules in an interpreter
   already measured 3-5x slower than CPython costs more than the transfer it saves. The warm-
   cache gap is the sharper number: with no transfer cost to offset in either build, the pristine
   stdlib still costs 1.4-1.6 s more on *every single revisit*, because the browser's Python
   process never persists a `__pycache__` the way an installed interpreter would. Nothing ships
   from this section — the pre-registered rule for dropping the bytecode was not met, decisively
   rather than marginally — but the reusable instrument stays for pricing the next such proposal.
9. `docs/SCHEMATIC_PLAN.md` — how the Fit screen draws the circuit. **Implemented; gates S1–S4
   measured.** The picture is computed rather than laid out: `web/src/core/schematic.ts` turns the
   parsed tree into coordinates, which is what makes "every wire is axis-aligned", "no wire ends
   in mid-air" and "a junction dot exactly where three or more wires meet" assertions rather than
   screenshots — `npm run schematic`, and `npm run check` runs it, so a broken schematic cannot
   be published. Its §3 is the part to read before adding an element symbol: R, C and L are drawn
   as IEC 60617 has them, and everything else is drawn as a box carrying its code **because no
   standard symbol for a CPE or a Warburg exists**, which is a fact about the field and not a
   placeholder to be improved on. §5 records the five mutants the geometry gate was shown to
   catch, one of which it did not catch until a check was added for it.

10. `docs/EVOLVE_SEARCH_PLAN.md` — the genetic search, which is what `mode="auto"` falls back to
   above five elements and the only part of discovery that had **no quality gate at all**.
   **Implemented, all six steps; gates EV1, EV2, EV3 and EV5 measured, and EV4 shipped with two
   of its three clauses recorded as failed rather than reworded.** The claim this fallback is now
   allowed to make is EV1's, and it is a ratchet with a ceiling: [measured] **5 of 9 truths
   reported and 3 of 9 recommended** on the three 6–7 element references, against a 1/9, 1/9, 0/9
   baseline — which must never be reported in the same breath as the exhaustive stage's 30/30,
   and which leaves one of the three references at 0/3. Its §1 is four measurements saying the
   fallback is worse than merely unmeasured — a six-element truth never evaluated in 349 s, an
   archive that is never retired so selection pressure falls 8.2× over 12 generations, and
   **82% of the reported Pareto rows carrying screening-grade numbers** in violation of the rule
   `discover.py` states at its top. That last one is fixed (step 2, gate EV2) and §3.2.1 is the
   part to read before touching the shortlist: extracting the per-size quota into
   `_quota_by_size` silently dropped the tiebreak that decides between *exactly equal* scores —
   which is what an exact reparameterisation looks like — and the whole suite passed with the
   bug in place; only a byte-for-byte fingerprint of an exhaustive run caught it (gate EV5). Its
   §1.5 records a suspicion that measurement demoted rather than confirmed, and §3.2 records a
   parameter sweep the plan asked for that turned out to be **arithmetically incapable of
   showing a difference**. G5 of `DISCOVERY_V2_PLAN.md` is withdrawn there, with the reason
   beside it. **EV1's bar is now written from a completed baseline of 1/9** — a *ratchet plus a
   ceiling*, because a pass fraction cannot be invented out of one recovery in nine, and because
   the exhaustive stage's 30/30 and the fallback's 1/9 must never be reported as one capability.
   Step 3 (parameter inheritance) passes EV3 on both halves, and §3.3.1 is the part to read
   before touching any tier-1 fit: the warm polish was running at the **publication** local
   budget inside a *screen*, so two of ten polishes cost as much as the global search they
   replaced, and the gate first read +39% at 120 s and +7% at 600 s because of it. The same
   section records the other way a two-sided gate nearly went wrong — it was read as *failed* on
   a count of one event against zero, and the response to a bar that cannot resolve its own
   question is more seeds, never a reworded bar. §3.2.1's fourth bullet is the newest and the
   cheapest to re-learn the hard way: step 2's refit deadline had **no order behind it**, so the
   report walked past a candidate ranked *1 of 270* and published forty others. The quota says
   which candidates deserve a refit and says nothing about the sequence; a tier that can stop
   early needs both. **§3.4.3 and §3.4.4 are step 4, and they are the clearest case in this repo
   of a saturated arena ranking nothing.** Step 4 bounded the set the search breeds from at
   `population` — a width nobody had measured, because it was the number already in the argument
   list — and then split it across islands. A ladder run down to zero says the answer is not a
   width at all: `pool_bound=0` and `pool_bound=1` are the *same arm on every seed*, since the
   best-scoring candidate cannot be dominated, so what ships is the Pareto front by itself
   (`BREEDING_EXTRA`, 65/120 against the old rule's 7/120 at an unsaturated budget). The islands
   were **built and then removed**: at the 900-fit budget the round had been using, all eleven
   arms score 120/120 and the islands appear to win — and at 150 fits they lose to a single pool
   of their own width. Two islands survived to 480 seeds before McNemar demoted them (p = 0.216).
   Three separate readings were withdrawn rather than softened, and the paired test that could
   not see a hit-rate difference at all was fixed rather than trusted. **§3.5 is step 5, and
   neither of its two knobs moved a default** — which is the result, not a failure to find one.
   Adaptive parsimony does nothing at any scaling short of the degenerate limit, and its best
   rung looked like 77/120 against 65/120 at p = 0.03 before 480 seeds made it p = 0.32: the same
   counts, control and p as the two-island arm §3.4.4 had already demoted. §3.5.2 is the one to
   read, because it is about the *instrument* rather than the knob. Every arena this round had
   built freezes the **same truth**, and the mutation sweep's strongest arm turned out to win by
   moving weight toward parallel insertion on a truth that is three parallel blocks — it loses by
   the same margin on a series-shaped truth, and the mirror arm reverses both signs. So the sweep's
   answer is that the insert-series and insert-parallel weights must stay **equal**, which the
   shipped tuple already was and nothing had checked; an asymmetric setting is the software
   deciding what kind of part this is from inside the search. A third arena — same truth, same
   data, element cap 6 → 7 — then separated the one remaining candidate (a lower delete weight)
   from the fact that both arenas' truths sat at the cap. **The browser is wired too**
   (`docs/EVOLVE_WEB_PLAN.md`, bridge version 14): `evolve_plan`/`evolve_refit_plan` give both of
   this fallback's tiers the same generator shape `screen_plan`/`refit_plan` already have, so
   `web/job.py`'s `DiscoveryJob` can drive them across a browser's Web Workers the same way it
   already drives exhaustive search. This adds no mode switch — `docs/WEB_UI_PLAN.md` section 7's
   "no generator behind the genetic stage" is fixed by making `discover(mode="auto")`'s own
   trigger (`_is_underfitted`, the same function, not a reimplementation) reachable in the
   browser, not by exposing a manual "force evolve" control. Unlike `pool` and `skeleton`, a
   `mode` choice encodes no knowledge about the part, so it is not the same kind of opt-in
   narrowing; the CLI ships `--mode` anyway for an audience that already carries every other
   algorithm-internal flag, and the browser withholds it because it is the front end built for
   a non-expert to reach an expert's answer (`docs/EVOLVE_WEB_PLAN.md`, which also retracts an
   earlier, weaker citation of `docs/TOPOLOGY_6PLUS_PLAN.md` X3 for this point — X3 scored only
   *automatic* escalation rules and never evaluated a manual toggle). Gate W-EV1 — the browser driven end to end through `bridge.handle`
   against `discover(mode="auto")` on a spectrum engineered to make the fallback fire for a real
   reason — passed on every compared field, JSON export included, with a byte-identical
   fingerprint (`benchmarks/ev5_fingerprint.py --mode evolve`) proving both of the fallback's own
   tiers refactor-safe first. **§3.6 Step 7 and §3.7 Step 8, added 2026-09-12, are now measured
   at pilot scale.** Step 7: the loop's only stopping conditions are a generation cap, `time_limit`
   checked at generation boundaries, and a tier-2 refit deadline — no plateau/stagnation/diversity
   check at all. Two candidate fixes were measured against a false-stop-rate bar on a frozen-table
   simulation (480 seeds, two arenas): plateau-based stopping is **rejected outright** (54-74%
   false-stop rate on the harder arena at every `K` tried — a plateau of several generations is
   normal in a run that later succeeds, exactly as §1.1's own table already warned), and
   archive-diversity-collapse detection is safe (0% false stop) but too conservative to be useful
   as tested (fired on 11/480 and 0/480 runs). Nothing ships. **[measured, live, 2026-09-12]**
   the diversity-collapse rule was re-tested on real `discover(mode="evolve")` runs rather than
   the frozen-table proxy (`benchmarks/six_plus/stopping_live.py`, new; drives the real
   `evolve_plan` through `_evolve`'s own dispatch loop): all nine `six_plus` truths × 3 seeds,
   same grid. **The live result matches the pilot exactly** — zero false stops wherever the rule
   ever fired (2/27 and 1/27 at the two loosest settings, 0/27 everywhere else in the grid) —
   confirming "safe but too conservative to be useful" on real search trajectories, not only a
   simulation. Nothing ships. Step 8: `random_topology`'s
   series/parallel seeding bias showed the exact `mut_series_hi`/`mut_par_hi` signature §3.5.2
   already established for the mutation operator — measured on 480 seeds across three arenas
   (adding a cap-7 series arena to separate the effect from a cap confound, per §3.5.3's own
   precedent) — and was **shipped**, `0.55` → `0.5`, with the measurement in the function's own
   docstring. The tournament/elite-width sweep and the two lower-priority items were not
   attempted. **§3.8, added 2026-09-13, measured a two-element insertion step** (a web-UI review
   question: should the search emit motifs like `p(R,C)` as a set? A hard-coded motif *library*
   is ruled out on inspection alone as the same shape-bet §3.5.2 already rejected; the narrower,
   testable version is `mutate` sometimes inserting `series(A,B)`/`parallel(A,B)` — an even coin,
   both drawn from `pool` — instead of one element). **[measured, `motif_rate=0.30`, 480 seeds]
   passes its own pre-registered symmetry rule**: wins on the one informative parallel/CPE-dense
   arena (`land_rclcpe6`, p=0.0085) and does not lose on either series arena (p=0.125 both,
   numerically ahead on both) — the plain R/C/L parallel arena (`land_rcl6`) saturated at 100%
   both ways and settled nothing, the same saturated-arena trap `SEARCH_ALGORITHM_SCREENING.md`
   §4.2 already names. `motif_rate=0.15` fails the win clause (p=0.0147, short of the 0.01 bar).
   This is the first operator in this document to clear its own symmetry rule rather than be
   rejected by it. Two mistakes were caught and corrected before trusting any number: a first
   pilot at `arms.py`'s own `--budget 450` default hung for minutes, traced by profiling the
   *unmodified* `arm_ga_bounded` to `_unique_best` recomputing `canonical_form()` over an
   ever-growing, never-deduplicated archive every generation — a pre-existing property of the
   shipped arm, not of the new code, fixed by giving the new benchmark's `--budget` no default
   and pointing at this section's own established unsaturated budgets (150 / 40); and the first
   `land_series_rcl7` sweep silently ran at `--max-elements` 6 instead of 7, caught because its
   hit counts were suspiciously identical to the cap-6 arena's, and re-run correctly. **Nothing
   shipped to `discover.py` this round** — scope was measurement and a verdict only; production
   wiring still needs an EV3-style real-fit throughput/recovery gate first, per every other step
   in this document. **That gate ran 2026-09-15/16** (`benchmarks/six_plus/motif_gate.py`, 30
   seeds x 2 real arenas x 2 arms, `discover(mode="evolve")` at `time_limit=300s, workers=8`,
   sized by a pre-registered pilot): throughput rose significantly on both arenas (19-23%
   faster, p<0.001), score showed no significant difference, and `PROPOSE_RETRY_CAP` exhaustion
   *fell* under the motif operator rather than rising — the opposite of the interaction this
   round worried about. Recovery could not be read at this budget (`par6` saturates 30/30 on
   both arms, `ser6` falls short of the pre-registered 10-discordant-pair floor), so the ship
   decision rests on the fallback basis the pre-registered rule named in advance for exactly
   this case, not on a demonstrated recovery win. **Shipped**: `discover.py` gains
   `MOTIF_RATE = 0.0` and a `motif_rate` keyword threaded through `mutate`/`_propose_child`/
   `_next_generation`/`_SteadyState` the same way `MUTATION_WEIGHTS` is — reachable from the
   benchmarks, not from `discover()`. `ev5_fingerprint.py --mode exhaustive,auto,evolve` is
   byte-identical on all three `REFERENCES` at the shipped default; four new tests in
   `tests/test_discover.py` cover the operator, its `max_elements` decline, the RNG
   short-circuit, and its absence from `discover()`'s signature. **The default stays `0.0`** —
   this round shipped the lever, not a new default, since recovery evidence (as opposed to
   absence-of-harm on two proxies) was never obtained. See `docs/EVOLVE_SEARCH_PLAN.md` §3.8 for
   the full numbers, including a bug in this round's own analysis code (a non-inferiority clause
   that failed on a significant *improvement*) caught and fixed before any verdict was drawn.

11. `docs/KK_RESONANCE_PLAN.md` — the Lin-KK test and the resonance its basis cannot express.
   **Implemented; gates K1–K4 measured.** Its §2 is the one to read, and it is the whole point
   of the document: the obvious fix was *built* and the measurement rejected it. Giving the
   basis complex poles keeps the solve linear and does fix the resonator, and it **destroys the
   test** — an uncounted 200-column resonant bank fits a 61-point spectrum drifting 1000% to
   0.00% residual with random residual signs, because 122 equations cannot constrain 223
   unknowns. So the bank is a *probe* asked only of spectra that already failed, budgeted at
   15% of 2N columns, able only to turn `fail` into `inconclusive` and never into a pass —
   which is what makes it safe to add to the check that protects every other result here.
   §5 says what is still not fixed and does not pretend otherwise: this test cannot validate a
   resonator, and a spectrum of pure noise still passes.

12. `docs/POOL_FROM_SPECTRUM_PLAN.md` — the default element pool, which used to be a decision
   about the part rather than about the data. **Implemented in the core and the CLI (`--pool
   auto`); gates C1–C5 measured; the browser is wired too (§8 of
   that document), with its report measured equal to the CLI's row for row.** Two of its sections are the ones to
   read. §3 is where the obvious detector — find a 45-degree branch, add the diffusion elements —
   was built and *rejected by its own measurement*: it separates a pure diffusion spectrum from a
   pure relaxation one completely and lands `R1-p(R2,CPE1)-Wo1` at 0.20–0.60 decades against a
   no-diffusion range of 0.00–0.50, so on the composite spectra that are the realistic case there
   is no threshold at all. §5 is the instrument that replaced it, and the trap it walked into
   first: a systematic residual means *either* the vocabulary is too small *or* the element limit
   is, the runs test cannot tell them apart, and the two remedies pull against each other because
   widening the pool costs a completeness level. At the production limit of five the ambiguity
   resolves — but so does most of the signal, because given five elements the default pool builds
   an eight-parameter CPE stack that reaches the noise floor in place of a three-parameter
   Warburg. **`W` is the one code with a measured reason never to add**: a CPE at `n = 0.5` *is* a
   semi-infinite Warburg, matching it to 1.3344% against 1.3344%. And §1's other half is why the
   whole exercise is not cosmetic: `Ws`, `Wo` and `G` are transmission lines that no finite tree
   of R, C, L and CPE reproduces, and the default pool's best answer for them is 4x to 17x the
   noise floor.

13. `docs/SEARCH_ALGORITHM_SURVEY.md` and `docs/SEARCH_ALGORITHM_SCREENING.md` — what could
   replace the topology search, and what a cheap round of measurement says about it. The survey
   is a map with no measurement in it; the screening round is the measurement, and **it
   contradicts the survey's own top recommendation**, so read them in that order and trust the
   second. Its method is the part to reuse: `evolve-gate` costs 2.5–3 h per arm because its
   budget is wall-clock and it fits as it goes, so the round screens every topology in the space
   *once* into a frozen table and then compares searches in **fits** rather than seconds
   (`benchmarks/screening_round/`). Four things it settled, all against expectations. **The
   criterion is not the problem** — the truth's class ranks 1–17 on every arena built. **The
   element cap is not the problem** — 6 against 7 changes nothing. **A compiled kernel cannot be
   the answer** — the impedance kernel is 36–47% of a screen's own time, so Amdahl caps C/C++/
   numba at 1.4–1.7x against a 13x gap. And what *is* the problem is CPE, in two ways at once:
   1.77 s against 0.87 s per fit, and a truth-class density falling 0.55% → 0.085% because the
   pool multiplies the space by 10 and the exact equivalents by 1.5. §4.2 is the section to read
   before trusting any A/B in this repo: **every arm ties on the 11,033-topology arena and they
   separate on the 21,057 one**, so a round that had stopped at the cheap arena would have
   reported "nothing beats the incumbent" and been wrong — the same shape as `screen` versus
   `screen-rank`. Three arms do beat it (120/120 against 87/120), and what they share is not
   their operators but that they **bound the set they breed from**.

14. `docs/OBJECTIVE_PLAN.md` — the objective axis, which says what the user wants out and is
   **orthogonal to the mode**. **Implemented in the core, the CLI (`--objective`,
   `autocircuit objectives`) and the browser (`discover_objective`, the Report screen's
   `ObjectivePanel`); gate O1 measured on all three references.** Its §2 is the part that
   matters: the invariant is held *by construction*, since
   `discover()` and `fit()` cannot receive an objective and neither imports the reporting layer
   — a byte comparison passing while the parameter existed would only say the two runs happened
   to agree on those spectra. §4.1 is where the obvious default was wrong (`--objective`
   defaulting to `model` makes "asked for model" and "asked for nothing" the same thing, so two
   contradictory flags were accepted silently), and §4.3 is the one place this layer could
   quietly over-claim — the `model` report's sentence that every equivalent topology agrees is
   licensed only by every readout being marked invariant, so a test asserts that rather than
   trusting the list. §4.5 is a bug the browser's strict-JSON wire had been hiding: a class that
   agrees on a *zero* was reporting infinite disagreement, and that one value made the whole
   response undeliverable rather than merely odd.

15. `docs/AUTOEIS_COMPARISON.md` — the first time this project ran a competing tool instead of
   citing one. **Run and stopped early; the plan beside it is `docs/AUTOEIS_COMPARISON_PLAN.md`.**
   The headline is that there is no headline: on five- and six-element truths at both tools'
   defaults, **neither recovered the circuit** — 2/7 with a truth-equivalent anywhere in this
   project's candidate list and **0/7 as its recommendation**, AutoEIS 0/7 on both, p = 0.50
   against `d` = 6. Four sections are worth the read and only one is about AutoEIS. §2.2 is the
   defect the round found *here*: `generations` is 0 on all forty runs, so **the genetic fallback
   never ran once** — its trigger is a runs test at `z < -3.0` and the measured residuals sit at
   −0.45 to +0.67, because a five-element answer reproduces these spectra to within what 1% noise
   hides. `EVOLVE_SEARCH_PLAN.md`'s 5/9 was never the limit; the trigger's sensitivity is. §1.5c
   is why the arena's small truths could not settle anything — 30 of 40 runs have the truth
   *inside* `complete_up_to`, so below six elements this project does not search for the truth, it
   enumerates it. §1.5d records the user's decision to score only five elements and up, with the
   objections that were put and overruled. And §2.1 records that the round was stopped after its
   result was seen, as a departure from its own stopping rule rather than as a machine-time stop.
   §0 stands on its own whatever happens to the comparison: AutoEIS's vocabulary is `R, C, L, P`
   with **no Warburg**, its default alphabet excludes the ideal capacitor and its filters delete
   any circuit keeping one, its default path **does not honour its seed** (measured, not read off
   the FIXME), its preprocessing **deletes 6–37% of a sweep before its search sees it**, and a
   clean `pip install autoeis` today produces a build whose last stage crashes on `arviz` 1.x.
   §0.3 carries two withdrawn readings, both the same error: a stall diagnosed from the process
   table that was not a stall.

16. `docs/TOPOLOGY_6PLUS_PLAN.md` — six elements and up, which is where the automatic path stops
   working. **Experiments run and recorded; the growth stage is implemented and shipped
   opt-in; X4, X6, X7, X2 and X3 are all complete (§5.9, §5.11, §5.10, §5.12). X3's measurement
   did not produce a trigger worth shipping — see §5.12.**
   Its §2 is the part to read first, because
   it is the reframing the rest depends on: "six elements does not work" is **four** independent
   problems — whether the spectrum distinguishes six elements from five at all (**information**),
   whether the class is reached (**search**), whether it is fitted well enough to *score*
   (**parameters**), and whether it is then recommended (**reporting**) — and fixing one alone
   changes nothing, which is exactly what happened to `EVOLVE_SEARCH_PLAN.md`. The round's five
   most useful measurements, in the order they change what you would otherwise do:
   **(a)** the tier-1 screen's verdict is a **basin lottery** for a minority of topologies and
   *budget does not fix it* — one circuit screens at 0.0141 or 33.78 on the seed alone, and 25x
   the population-generations product moves neither number, while a second draw takes the mean
   penalty across 360 sampled topologies from 37.7x to 1.06x; **(b)** on
   `LARGE_REFERENCES[2]` the **shipped publication budget reaches the truth's own optimum 2 times
   in 12** with the true topology given and noise-free data, and 20 restarts take it to 12/12 —
   so gate EV1's arena is measuring the fitter as much as the search; **(c)** all three
   `LARGE_REFERENCES` carry a parameter whose leverage is *below the noise*, while all three
   small references are clean, and `recommended` is built to reject exactly such a candidate;
   **(d)** the **feasibility filter assumes the measurement window reaches the model's
   asymptote**, and silently deletes a truth whose self-resonance sits at the edge of its own
   sweep — a gap in gate G3 rather than a contradiction of it; **(e)** the rational-approximation
   route (`scipy.interpolate.AAA`, a Loewner pencil, a stabilisation diagram) is **exact without
   noise and useless with it**, 0.04–0.20 exact-recovery at 1% noise, so no production code
   follows from it. What *was* built is a **growth stage**: above the exhaustive limit the search
   stops enumerating and grows — every one-element extension of the best `GROWTH_WIDTH`
   topologies of each completed level — reaching the six-element truth's equivalence class
   [measured] **three screening fits after the five-element enumeration ends**. It ships
   **off by default** (`GROWTH_DEFAULT = 0`, `--growth-width 4` to ask for it) because the search
   evidence is strong and the *report* evidence is not in yet, and because switching it on made
   the web tests alone run longer than the whole suite had. The rule that governs it is §4.7's:
   `complete_up_to` describes the enumeration and growth may never raise it, so `grown_to` is a
   separate field and the coverage line says "That is not a completeness claim" in words. Both
   front ends grow through one `growth_plan` generator; the browser's first version derived
   coverage from a list the growth stage appends to and therefore over-claimed completeness,
   which is the failure the whole §4.7 discipline exists to catch. **X4, run end to end on six
   shapes [measured, §5.9]: growth is not a uniform win.** It recovers `par6`, `mix6`, `par7` and
   `mix7` completely — 12/12 recommended — and it recovers neither `ser6` nor `ser7` (0/6), for a
   topology-shape reason (a near-degenerate extra reactive element, residual already inside the
   noise floor at five elements) rather than a budget one. That is why `GROWTH_DEFAULT` stays `0`
   rather than flipping on: doing so would silently promise a recovery that does not happen for
   series-shaped parts. **X7 [measured, §5.10]** used the same 54 runs to ask what parsimony costs
   when it declines a truth-equivalent that reached the front: only the two `ser6`/`grow` seeds
   qualify, and in both the declined candidate's AICc is 29–34 points better and every one of its
   parameters is resolved (`n_unresolved = 0`) — not the unresolved-extra-parameter case the
   `recommended` docstring describes, and not the "front's top two are indistinguishable" case
   axis R anticipated either. The actual reason is `PARSIMONY_CHI2_FACTOR = 2.0`: both candidates
   sit within that band of the best chi², so `recommended`'s `(complexity, aicc)` tie-break picks
   the simpler one regardless of the AICc gap, and the report's own printed sentence — "better
   numerically, but the extra elements are not supported by the data" next to "0 of them
   unresolved" in the same line — used to say the wrong reason out loud. **Fixed**
   (`docs/IMPACT_PLAN.md` item D1): `DiscoveryResult` now names the real reason
   (`unresolved`/`inside_band`/`outside_band`) and prints a sentence that matches it, with no
   number changed. The rate and size of the cost are what X7 asked for and both are answered.
   **X6 [measured, §5.11]** gave `_evolve` the `workers` parameter `_exhaustive` already had —
   `--workers` under `--mode evolve` silently did nothing before this. With `generations` set
   high enough that `time_limit` binds instead of the iteration cap, eight cores bought 39-48%
   more generations than one at *lower* wall clock on both `par6` and `ser6`, which is a real win
   and nowhere near an 8x one (roughly 5-6% scaling efficiency per core, likely because each
   generation dispatches two sequential batches — polish, then search — each well under
   `population = 40` once the cache-hit majority `EVOLVE_SEARCH_PLAN.md` §1.3 already measured is
   subtracted out). **It changed no recovery outcome**: `par6` was already reported, on the front
   and recommended at `workers=1` given enough generations, and `ser6` stayed off the front and
   unrecommended at `workers=8` despite 48% more generations and 413 distinct topologies fitted —
   the same reading §5.9 and §5.10 already gave that shape, that its obstacle is the residual
   already sitting inside the noise floor rather than search reach. So the asymmetry X6 measured
   (single-threaded evolve against six-way exhaustive) was real and worth fixing, and it was never
   the reason any six-element truth went unrecovered. **X2 [measured, §5.12], the identifiability
   ladder over all 6 truths × 12 (noise, points-per-decade) cells = 72 cells:** `par6`, `mix6`,
   `par7` and `mix7` never approach "not distinguishable" anywhere on the grid (worst cell 24.2x,
   an order of magnitude clear), while `ser6` and `ser7` sit at or near `gain≈1` across most of it
   and cross into "not distinguishable" at or near the project's standard 1%-noise/10-ppd cell
   (`ser6` 1.258x, `ser7` 1.012x) — **shape predicts the crossing far more than element count
   does**, and the seventh element made the series shape's crossing worse rather than better. This
   is why `GROWTH_DEFAULT` stays `0`: the search evidence (X4) and the identifiability evidence
   (X2) agree on which shape growth should not be trusted for. **X3 [measured, §5.12], the
   decision rule that would read this grid and fire only when the extra element is real, is
   complete — and it did not produce a trigger worth shipping.** Scored on a 108-row labelled set
   (X2's 72 real boundaries plus 36 more built the same way from three five-element negative
   controls) against four candidates — the current runs test, a nested F-test between the best
   smaller-size model and its own one-element extensions, a parametric bootstrap of that
   statistic, and X9's pole count read as a margin — **no candidate dominates the incumbent runs
   test on both recovery and false-positive rate**: the runs test is 52.78% recovery / 0.00% false
   positives, the F-test is 80.56% / 16.67%, the bootstrap (which calibrates the F-test's
   boundary-null problem correctly, landing within one event of its own 5% target) is 51.39% /
   5.56% — dominated by the plain runs test — and the pole-count margin is 11.11% / 22.22%,
   dominated on both axes and the fourth independent measurement in this repository finding
   pole-order estimation unreliable under noise. `_is_underfitted` is unchanged and
   `GROWTH_DEFAULT` stays `0` for the reason X4 already gave it, now doubled: no report-side check
   measured here is trustworthy enough to promise the user the sixth element is real, and the
   series shape X2 flagged is where every candidate agrees least — at the project's own standard
   cell, `ser7` is read "no" by all four. **X10 (§5.13, complete)** answered a narrower question a
   user's own request raised: growth's inability to reach eight elements was never a measured
   ceiling, only `GROWTH_REACH = 2` capping growth at `complete_up_to + 2` — a hard seven-element
   wall regardless of `max_elements`. Raising it to 3 recovers an eight-element four-block
   Maxwell-Wagner chain (`par8`, the parallel shape X4 already found reliable) on 10/10 seeds and
   its mixed-shape sibling `mix8` on 5/5, at the same ~1.5-1.7x cost §5.5 measured for one growth
   level, without over-growing past the truth's own size when given a further element of headroom
   (10/10 at `max_elements=9`); the series-shaped sibling `ser8` stays at 0/5, unchanged from the
   already-documented `ser6`/`ser7` failure at reach 2 — not a new regression reach 3 introduces.
   `GROWTH_REACH = 3` shipped; `GROWTH_DEFAULT` stays `0` for the same reason it always has. **The
   browser is wired too** (bridge version 12): the Discover panel's "Grow past the element limit"
   checkbox and "Grow to" input send `growth_width`/`max_elements`, which the bridge already
   accepted but no client had ever sent. The coverage sentence needed no browser-side change to
   read correctly, since it is the CLI's own rendered verbatim. **The genetic fallback itself —
   distinct from growth, and the thing this whole document's X-series measures the quality of —
   is also now reachable in the browser**, via `docs/EVOLVE_WEB_PLAN.md` (bridge version 14); see
   item 10 above for what shipped and what gate W-EV1 measured. **X11 (§5.14, complete)** found
   that X10's own reach-3 result was unreachable from the browser's own default: the Discover
   panel's "Element limit" has shipped at 4, not the CLI/core's 5, since the screen was
   introduced, so reach 3 there caps growth at `4+3=7` and `par8` was never reachable no matter
   what "Grow to" asked for (confirmed, 0/2). Reach 4 from that same base-4 start recovers `par8`
   on 8/8 seeds and `mix8` on 5/5 at the same per-run cost X10 measured, leaves `ser8` at 0/3
   (unchanged, not worsened), and does not over-grow three smaller truths (`par5`/`par6`/`par7`,
   5/5/3 seeds, all still recommended at their true size) despite four levels of headroom being
   available from a shallower base than X10 tested. `GROWTH_REACH = 4` shipped on that measurement.
   A second, independent staleness was found and fixed alongside it: `max_elements`'s default of
   7 (`discover()`, `job.py`, `--max-elements`) predates `GROWTH_REACH` ever passing 2, so even the
   CLI's own already-shipped reach 3 was silently capped at 7 instead of the 8 §5.13 had already
   measured safe — raised to 8 everywhere the value is mirrored. And the browser's "Grow to" input
   carried the same shape of bug apart from the default value: its numeric range was a flat 15
   unrelated to what "Element limit" made reachable, so a value it accepted could be silently
   unreachable regardless of which limit was in play. It now bounds itself at
   `Element limit + GROWTH_REACH`, states the relationship in a hint, and `DiscoverScreen.tsx`
   clamps a stale `maxElements` back into range whenever "Element limit" changes or growth is
   turned on.

17. `docs/SEARCH_TIME_PLAN.md` — where the topology search spends its time, and the levers on
   it. **§3.1 implemented and shipped, §3.2 measured and its fix rejected, §4.2 measured and
   its flag rejected, §4.1 measured and its own decision rule keeps it a lever rather than a
   default, §4.3 implemented and shipped, §3.3 implemented and shipped in half (the CPE kernel
   substitution ships, the buffer-reuse half measured inside the noise floor and does not), §3.5
   measured at full scale and rejected, the rest is still plan only.** It is deliberately *not*
   about the 13x F2
   gap `SEARCH_ALGORITHM_SCREENING.md`
   measured: it collects the F1 and F3 levers the earlier rounds set aside — the per-topology
   setup that is 23–33% of a screen and mostly per-*dataset* work recomputed 2,976 times, a
   chunked `Pool.map` whose idle turned out to be 31.7%, the second screening seed whose
   recovery arm is coded and has never been run, and `_evolve`'s two-barrier dispatch behind
   X6's 5–6%-per-core scaling. Its §2 is the list of what is settled and must not be re-tried,
   §5 states the ceiling before anything is built (perhaps 1.5–2x on a screen, not 13x), and
   §6's gates are byte-identical fingerprints for the levers that change no number and
   reported-digit equality for the one that changes bits. **§3.1, the `FitContext` hoist, is
   done and its own gate is where the plan's a priori numbers met a real machine**: the
   byte-identity half held exactly (three references, `ev5_fingerprint.py` before/after,
   identical), but the two numeric targets did not survive contact — `profile_eval.py`'s setup
   bucket cannot move at all because that script calls `screen()` without a `FitContext` and so
   never exercises the hoisted path, and the wall-clock win measured 10.4% at `workers=1`
   against a 15% target and vanished into a 28–36 s run-to-run spread at `workers=8`, on a
   machine this repository already knew ran 2x slower loaded than rested. Both targets are
   revised down to what was measured rather than reworded to look met, and the change ships
   anyway because it is free when unused and a real win on the one path (`workers=1`) the
   browser actually takes. **§3.2 is the sharper lesson**: the idle was real (31.7%, confirmed
   by pid-tagged instrumentation of the dispatch), but the fix the plan itself proposed
   (`Pool.imap`, smaller chunksize) does not touch the actual cause — `Pool.map`'s own
   chunksize heuristic already rebalances *within* a batch, so the barrier is the batch
   *boundary*, and only a bigger batch (`WORKER_CHUNK` 64→256) moves the number (31.7%→13.4%
   idle, confirmed twice). That fix was implemented, and it **fails its own byte-identity
   requirement**: on the skin-effect reference, a bigger batch shares a stale `abandon_above`
   threshold across more candidates, and that measurably changes which candidate reaches the
   tier-2 shortlist on at least one CPE/SKINF pair — disproving `discover.py`'s own
   long-standing, never-tested comment that a stale threshold "can never change a result." The
   change was reverted rather than shipped on the strength of that comment. **§4.2, the
   sub-tree re-screen flag, is the third rejection and the one that also caught a stale
   benchmark**: its own decision rule was "ships only if it catches the majority of >100x
   mis-screens at a flag rate under 50%," and the 360-topology sample that rule was meant to
   run against turned out to be unreproducible with today's code at all — every one of its
   rows' seed-0 cost differs from a fresh `screen()` call by 0.1–0.5%, confirmed **not** caused
   by §3.1's hoist (`core/fit.py` checked out at the commit before it reproduces today's number
   exactly, not the sample's). The measurement was rebuilt fresh and self-consistently instead,
   covering every enumerated topology in the same three arenas (446/446/2171) rather than a
   120-row sample: the flag catches **100%** of the measured >100x mis-screens, and flags
   **70.6–78.7%** of everything, nowhere near "under 50%." No tolerance rescues it — the
   mis-screen rows' own violation ratios against their sub-topology (1.20x–8.17x) fully overlap
   the ordinary-noise rows' ratios (up to 5.8x–8.2x), because the flag compares one single-seed
   draw against another single-seed draw of a *different, smaller* topology, which is exactly as
   exposed to the same basin lottery as the parent it is trying to check. Nothing shipped.
   **§4.1 closes the loop §4.2 opened**: the recovery arm §5.7.2 had deferred (`seeds2` in
   `benchmarks/six_plus/recovery.py`, coded but never run) was finally run on the same nine
   truths and three seeds X4 used, and against the decision rule written before the run —
   "ships as the default only if it moves at least one truth from lost to reported, and
   removes none" — it moved **zero** of the eighteen large-truth recovery cells (0/18 both
   before and after, unchanged by shape). This is not a contradiction of §5.7.2's own basin
   ratio (37.7–41.4x at one seed, 1.06–1.16x at two): that measurement was about the sampled
   landscape's noise, and these nine truths' own screened landscapes were never shown to
   contain a mis-screen for a second seed to repair. `screen_restarts=2` stays an available
   lever, not the shipped default — the fourth item in this section to be measured and not
   ship, after §3.2 and §4.2's rejections and alongside §3.1's more qualified acceptance.
   **§4.3 is the fifth measurement in this section and the second to ship**: `_evolve`'s
   generation loop now proposes children until `population` distinct canonical forms are in
   hand (a duplicate previously spent a slot for nothing, `EVOLVE_SEARCH_PLAN.md` §1.3's 15/40 →
   22/40 cache-hit finding), and its two sequential `executor.map` calls (polish, then a full
   barrier, then search) are merged into one worker function per candidate, because the accept
   decision under `warm_accept = inf` needs only `best_cost` at that complexity — known
   before dispatch, not after. Both halves of gate T4 passed: frozen-landscape hit rate is
   unchanged at 480 seeds on two arenas (McNemar p = 0.63, p = 0.50), and real-fit throughput at
   300 s / `workers = 8` rose far past X6's own 380/413 baseline — `par6` to 1366, `ser6` to
   1095. One thing was measured and recorded rather than smoothed away: at `workers = 1`,
   `ser6`'s `reported` flag flipped `true` → `false` between baseline and post-change despite
   evaluating 2.6x more topologies, which is not part of T4's decision rule and is not a quality
   regression — `recommended` was `false` on that cell both before and after — but is exactly
   the same single-draw RNG sensitivity `TOPOLOGY_6PLUS_PLAN.md`'s basin-lottery finding already
   names for tier-1 screening, now seen once in the fallback's own stream. **§3.3 is the sixth
   measurement in this section and the one that shipped only half of itself.** Its two candidate
   levers were measured independently rather than together, because the plan's own bullets had
   already kept them apart: replacing `ConstantPhaseElement.impedance`'s `(1j*omega)**n` with
   `exp(n * log(1j*omega))`, and reusing the population buffers `to_values_batch`/
   `cost_vectorized` allocate fresh on every one of a screen's ~41 calls. Isolated,
   the CPE substitution cuts `cost_vectorized` 31-33% on CPE-bearing topologies and 0% on a
   non-CPE control — the exact causal fingerprint a real, CPE-specific win should leave — well
   past the quarter-reduction bar §3.3 sets. Buffer reuse alone measured 3-5% on *every*
   topology tried, including the non-CPE control, which is indistinguishable from this
   instrument's own noise floor (±5-8%, visible on that same control, which should show exactly
   0% for an inert change and does not) — it does not clear its own bar and was reverted rather
   than kept for a number the control case cannot tell apart from noise, especially since
   keeping it would also keep a new hazard: the buffer it returns is aliased across calls, so a
   caller retaining a reference past its own use silently reads a later population's values.
   T5's "reported digit" comparison had to be built rather than reused, because the raw
   `--json` payload is full `repr()` precision — the same precision `ev5_fingerprint.py`
   already fingerprints byte-exactly — so it was run instead against `DiscoveryResult.summary()`,
   the text a CLI user actually reads, on all three references: identical before and after
   except the wall-clock line, with the by-product that full exhaustive discovery wall-clock
   fell 18.7-31.7% across all three. The byte fingerprint does differ, as the plan predicted,
   and one difference is worth its own line: on the Randles reference, an exactly-tied
   exact-reparameterisation pair (`p(R1-CPE1,R2)-CPE2` / `p(R1,CPE1)-R2-CPE2`, same score to
   every digit) swapped which member the restart search lands on, R1/R2 fully exchanged rather
   than perturbed — both still reported, still each other's listed equivalent, unchanged in
   `.summary()` — the same basin-lottery family §4.3 already names for the evolve fallback's
   RNG stream, seen here for the first time at the ULP level of one kernel's own arithmetic.
   **§3.4's cheap count is the section's seventh and last measurement, and it closed the order
   of work in the direction the section's own bound did not expect.** Clustering all five
   existing frozen landscape tables by screened cost at the same `1e-6` relative tolerance
   tier 2's own equivalence check uses gives **4.4-5.9x multiplicity over whole tables**, and
   restricting to same-size topologies only — the closer match to the section's own
   `R1-p(R2,C1)` / `p(R1,C1-R2)` example — **3.8-4.9x at each table's largest, most expensive
   size class**, both well past the "under ~1.3x" bound the section said would close the
   question as bounded-small. It closes anyway, because the two reasons already on record for
   not building a dedupe (no cheap predictive test runnable *before* fitting; tier 2 refits
   every equivalence-class member regardless of what tier 1 skipped) do not depend on the size
   of the number — so this is recorded as a larger-than-hoped, still-unbuilt opportunity rather
   than a lever this plan ships. Part of the all-sizes number is a distinct, honestly-separated
   phenomenon and not the section's own example: an over-parameterised superset topology whose
   extra element gets fitted to irrelevance lands on exactly its subset's cost, which the
   same-size breakdown shows is not the whole story — genuine same-size duplication is large on
   its own. All seven steps of section 7's order of work are done. **§3.5 proposed thinning the
   frequency points fed to the DE global stage during screening** (correctness constraint:
   `w_re`/`w_im` sliced with the same index set as `omega`/`z`; pre-registered bar: a fancier
   thinning method must beat plain uniform decimation, not merely beat no thinning). **[measured,
   480 seeds, 2026-09-12] Rejected.** A 60-seed pilot had found hit rate unaffected and 25-52%
   wall-clock reduction, but wide enough Wilson CIs that the section's own rule withheld a verdict
   pending the full run. The full 480-seed run confirms hit rate really is unaffected (McNemar
   `p=0.48`/`p=0.64`) but finds **no wall-clock reduction at all once machine contention from
   concurrent work is removed** — a first run (concurrent with other experiments) reproduced a
   large-looking gap that halved uniformly across all three conditions on a clean, isolated
   re-run, leaving the *relative* pattern flat (if anything marginally worse for the thinned
   conditions). The likely mechanism, matching `docs/SEARCH_SPEEDUP_PLAN.md` ideas C/D's own
   finding elsewhere in this document: at `SCREEN_POPSIZE=8, SCREEN_MAXITER=40`, per-iteration
   dispatch overhead dominates the wall-clock at this problem size, so shrinking the array these
   calls operate over does not move the total. H2 (method comparison) was never evaluated on its
   own terms, since it is conditioned on H1 shipping a baseline to compare against; the harness
   built for it still measured a real, informative result on one dataset (`adaptive` thinning beat
   `uniform` significantly, `p=0.0005`, on `zenodo-21700-id15`'s genuinely irregular frequency
   axis) which is recorded as a number only, not a verdict. `core/fit.py` is unchanged.
   **§8, added 2026-09-13 (`benchmarks/speedup/where_time_goes.py`), is a direct decomposition
   of one `screen()` call rather than another lever -- nothing ships from it.** §1's own
   27.6-36.1% DE-bookkeeping share came from one `cProfile` run and had never been cross-checked
   by an unbiased method; an unbiased null-cost/real-cost comparison (normalized per DE
   iteration, since the null arm was measured to still converge early even with a real-valued,
   non-constant cost -- it collapses the population's spread in exactly the coordinate the
   convergence test watches) finds **48-67%**, confirming §1's number rather than overturning it.
   A `cProfile` decomposition of a full `screen()` call (after fixing a found-and-corrected
   cold-start artifact: the first topology profiled with no warm-up call read as 89% "other")
   agrees in order of magnitude (30-39%), and separately prices the finite-difference Jacobian
   `least_squares(method="trf")` relies on everywhere in this codebase at ~44-49% of the local-
   polish stage's own time -- real, but that whole stage is only 2.8-4.2% of a screen because
   `abandon_above` skips it for most candidates, so an analytic Jacobian would save at most
   ~1.5-2% of total screen time. Four named micro-inefficiencies (a constant-impedance element's
   redundant allocation, a per-leaf dict lookup already resolved in `Circuit._specs`, a doubly-
   entered `np.errstate`, omega-only subexpressions recomputed on every population evaluation)
   were priced individually and are each real in percentage terms (+28% to +99% depending on the
   pair) but **collectively under 0.05% of one screen's total time**, arithmetically too small
   to matter regardless of the percentages. One of these microbenchmarks was also measured to
   *flip direction* depending on what ran earlier in the same process (+31% one way in isolation,
   -218% the other immediately after this script's own DE-heavy stages) -- fixed by having
   `--profile`/`--micro` skip the unrelated stage by default rather than trusting numbers taken
   back-to-back with it. The section's own conclusion: the only lever with real, uncommitted
   headroom is SciPy's own DE bookkeeping (48-67%), not shipped or attempted this round --
   `docs/PARAM_OPTIMIZER_PLAN.md` already measured a *different* optimizer replacement (L-SHADE)
   regressing a known-hard reference before being withdrawn, so this is recorded as a priced,
   ranked candidate for a future round, not a recommendation to act on unmeasured. **That future
   round ran the same day and shipped — see item 25, `docs/DE_KERNEL_PLAN.md`.**

18. `docs/DISCOVER_UX_PLAN.md` — usability fixes on the Discover path, from two rounds of user
   review of the CLI and web front ends. **Implemented, items A-G; verified by `npm run check`,
   `npm run smoke`, `tests/test_cli.py`, `tests/test_discover.py` and the full `pytest` suite (no
   quantitative gate — these are usability fixes, not a search property to measure).** The CLI's
   `--workers` now defaults to `cpu_count - 1` on the desktop path (`main.py`'s argparse default
   only); the library's own `workers: int = 1` defaults are unchanged, so the Pyodide-safety
   contract `_worker_pool` documents still holds for anything importing `autocircuit.core.discover`
   directly. The Data screen's Example Data panel now collapses each manifest group into a
   `<details>`, open only for the first group, with a count in every closed heading. The Discover
   screen's Pool control is now Auto/Custom only; the named presets (`"component"`,
   `"electrochemical"`) moved into the custom panel as quick-fill buttons that replace the checkbox
   selection rather than a dropdown entry sitting next to `auto` — which is the point, since a named
   pool is the same "what kind of part is this" assertion this project otherwise only allows as an
   opt-in narrowing — and the checkboxes now show the same `SymbolPreview` the Fit screen's
   `ElementPalette.tsx` already draws. And the Discover -> Fit hand-off now auto-runs the fit once
   on arrival, via a one-shot `autoFitToken` counter bumped only by `App.fitCircuit`; the fitted
   *values* still do not travel (`SCREEN_STATE_PLAN.md` section 3, unchanged) — only a request to
   refit does, so the Fit screen still computes its own number rather than displaying the search's.
   **A second review (§ "second review round") raised five more points, and investigating them
   before writing code changed the answer for three of the five.** Loading an Example dataset now
   holds "Loaded ✓" on the clicked button for 2 s and auto-scrolls the loaded-spectra table into
   view — [browser, Playwright] confirmed the group-collapse above was already live, so the actual
   defect was that a successful, correctly-working click produced zero visible change in the
   viewport, not that the panel was showing too much. The Discover screen's Workers control is now
   tucked inside a collapsed "Advanced" `<details>` rather than sitting beside controls that change
   the search's answer — its auto-fill from `navigator.hardwareConcurrency` (`defaultPoolSize()`)
   was already shipped, so only its visual prominence needed fixing. The CLI's `--progress` output
   now announces, once each, the two points a search escalates beyond a plain exhaustive run —
   pool-widening and the genetic fallback — via a new `discover(..., on_stage=...)` parameter that,
   like `on_progress`, is reporting-layer-only and changes no number the search returns; **this
   request did not apply to the browser**, which the code and the smoke test already assert never
   runs the genetic fallback at all (`SearchPanel.tsx`, `smoke.mjs`). The other two points were
   investigated and left alone: the switch to the genetic fallback is already pool-size-sensitive
   as an emergent property of the exhaustive stage's `max_candidates` enumeration ceiling rather
   than a raw element-count threshold, but turning that into a deliberately calibrated two-axis
   rule is an `EVOLVE_SEARCH_PLAN.md`-scale benchmark project and was not attempted; and the
   startup library-loading concern is two already-closed questions —
   `STARTUP_AND_EDITING_PLAN.md` §3's staging and `METRICS_AND_UX_PLAN.md` §1.5's rejected
   prefetch — plus a scipy replacement, which is a different scale of project than anything else
   in this document and was not attempted without being asked for specifically. **A fourth review
   round, 2026-09-12, found and fixed the one remaining gap**: both front ends already narrated
   the escalation live (`cli/main.py`'s `on_stage`, `web/src/components/SearchProgress.tsx`'s
   `"evolving"` banner, confirmed still correct by actually driving both), but the *persisted*
   report — what `summary()` prints and what `report.completeness` renders on the Report screen —
   said nothing beyond "over N generations" once the fallback ran, because
   `DiscoveryResult.completeness()` had a sentence for pool-widening and one for growth but none
   for the fallback itself. Fixed with `_with_evolve_note` (`discover.py`, wired through
   `_with_refit_note`, the common wrapper every `completeness()` path already passes through, so
   both front ends' persisted reports picked it up with zero React changes — confirmed with
   Playwright against a live `npm run dev` session, not merely read from the component source).
   Scoped to `mode == "auto"`, since an explicit `mode="evolve"` request is the caller's own
   choice and already gets its own "sampled, not exhaustive" sentence. No wire-schema field was
   added (`generations > 0` is already public); verified with new tests
   (`tests/test_discover_exhaustive.py`, `tests/test_discover_growth.py`, an extra assertion on
   gate W-EV1 in `tests/test_web_job.py`), `mypy --strict`, `ruff check`, the full relevant
   `pytest` suite, `npm run check`, and `npm run smoke`.

19. `docs/CRITERION_SELECTION_PLAN.md` — whether `DEFAULT_CRITERION` (`stats.py:39`) was the
   right default against BIC, CAIC, HQC or AICc, which no document had measured before this.
   **Implemented and measured; `DEFAULT_CRITERION` moved `"aic"` → `"bic"` on 2026-09-04.** Its
   scoping argument is the part worth not re-deriving even now the answer is in:
   `DiscoveryResult.recommended` is built to ignore `criterion` entirely by design
   (`discover.py`, chi2-band parsimony plus an always-AICc tie-break), so the open question was
   narrower than "which criterion is right" — whether the *screening-stage* ranking `criterion`
   does control (`_quota_by_size`/`_screening_score`) ever changes which topologies survive to be
   `recommended`-eligible at all (element count and parameter count diverge once CPE is in the
   pool), and how often the separately reported `by_criterion` value disagrees with `recommended`
   or overfits a small truth. **[measured] It does not change eligibility**: AIC and BIC agreed on
   both `recovered` and `recommended_correct` on all 37 matched cells with zero mismatches
   (`benchmarks/discovery_v2.py`'s `REFERENCES`/`LARGE_REFERENCES`, `benchmarks/six_plus`'s nine
   truths — full grid for two, the project's standard 1%-noise/10-ppd cell for the rest, a
   deliberately scoped-down slice of the plan's full prescribed grid; see that plan's §9 for
   exactly what ran), and all six scored criteria tied truth-by-truth on the nine-truth
   standard-cell check. What moved the default is the fallback axis the plan's own decision rule
   falls back to when eligibility ties: `by_criterion`, the secondary "what the criterion alone
   would pick" line, named something larger than a five-element truth in 15 of 19 negative-control
   cells under AIC and 0 of 19 under BIC — a gap that replicated independently across three
   separate slices of the data, not an artefact of one truth. See that plan's §9-10 for the full
   numbers and exactly what shipped (`stats.py`, a `tests/test_web_light.py` assertion, the
   Discover screen's placeholder default, `METRICS_AND_UX_PLAN.md` §2.6, `README.md`).

20. `docs/IMPACT_PLAN.md` — what would move the project most with effort disregarded, ranked
   against the three purpose points. Five items in order of effect, **D1, B and C implemented, A
   built and then withdrawn, E and D2 still plan only.** **A** multi-condition joint fitting (a
   temperature or bias series fitted to one circuit with a per-parameter-class
   Arrhenius/shared/free law chosen by BIC) was fully implemented and its gates A1-A4 measured
   passing (`core/multicondition.py`, since removed) before being **withdrawn on a scope
   decision, not a technical failure**: relating parameters across experimental conditions via a
   named physical law is the analyst's own physics judgement, not something even an opt-in
   candidate this software offers should decide — see the "Objectives" section above and
   `docs/IMPACT_PLAN.md` §3 for the full reasoning and what was measured before the withdrawal.
   **B** — `weighting="auto"` (`core/noise.py`), a noise scale σ(f) estimated from
   the spectrum itself so `--weighting` stops being a knob the target user cannot set. **Shipped
   as an explicit opt-in only, on no path a default**: gate N1 passes (a GCV-selected local
   quadratic recovers the injected noise to within 0.6–1.1x on all three `REFERENCES`), N4
   passes (a resonance-bearing fit still lands on the truth despite σ being badly over-estimated
   near the pole — the safe failure direction), but a 1-seed slice of gate N2 found the
   recommended candidate changing on two of three references, which is the plan's own
   two-regression bar for "stays a lever, not a default." §2.2 is the part worth reading before
   touching `core/noise.py`'s constants: the estimator went through three designs in one
   session, each replaced only after being measured wrong — a fixed-fraction window tuned until
   the Maxwell-Wagner reference passed (withdrawn as a constant fitted to the test, not a
   mechanism), then a per-spectrum leave-one-out cross-validated window (measured to
   under-smooth the capacitor reference by about half, a documented property of plain LOOCV
   bandwidth selection), then the shipped design: the same cross-validation with the
   generalised (GCV) degrees-of-freedom correction `autocircuit.core.drt` already uses for its
   own regularisation strength, which closed the capacitor gap without disturbing the other two
   references. **C** — a measured-data arena (`benchmarks/measured/`), because the repository
   had no real spectrum and every gate to date was on data generated from the vocabulary being
   searched. **Implemented at 7 real, licensed datasets** (impedance.py's bundled examples plus
   two Zenodo battery cells and a reference-electrode benchmark; zero from the ceramic
   literature despite that being this project's named use case — none were found publicly
   available with an embedded frequency axis and a clear licence, recorded as a gap rather than
   filled with a reconstructed one). New `io/gamry.py` and `io/biologic.py` readers, verified
   against the real vendor files rather than only hand-built fixtures. **Gate R2 is the result
   that matters most**: `relative_error` (weighting-independent) is a normal 0.16-12.5% on every
   dataset, so the fits themselves are fine, but `chi2_reduced` is unusable under either
   weighting this project has — three to six orders of magnitude too *large* under
   `weighting="auto"` (item B's noise estimator, gated only on synthetic data, fails badly on a
   43-72 point real sweep) and three to six orders of magnitude too *small* under
   `weighting="modulus"` (whose near-1 chi2 on synthetic references was always a coincidence of
   `simulate()`'s own noise model, not a real calibration). Split-half stability (R3) passed on
   1 of 7 datasets under the strict literal-topology check used, against an 80% bar. See
   `docs/IMPACT_PLAN.md` §4 for the full dataset table and the reasoning; §2's item B section
   now cross-references this, since it is the reason N1-N4's synthetic-only scope is load-
   bearing rather than a formality. **D** — D1 (the
   `recommended()` sentence naming `unresolved`/`inside_band`/`outside_band` instead of always
   the first) is done; D2 (the genetic fallback running on the user's time budget instead of a
   trigger measured twice not to fire) is not. **E** profile/bootstrap intervals for the three
   quantities the report decides on. **Gate E1 is run** (`benchmarks/uncertainty/coverage_e1.py`,
   `IMPACT_PLAN.md` §7.1): the linearised 95% interval passes cleanly on all three `REFERENCES`
   plus `par6`/`par7`/`ser6`/`ser7` — none of the CPE-bound or correlated-pair failure this
   section expected — and fails catastrophically (27–61% and 58–97% coverage, not a marginal
   miss) on `mix6`/`mix7`, by a different, unanticipated mechanism: a nested `R2,C2` pair and a
   separate outer `p(R3,C3)` block become near-interchangeable (1.2–5.4% relative impedance
   difference) because both truths' inner `p(R1,C1)` sub-block's corner frequency sits just above
   the sweep's own bottom edge, and a noisy draw's global search lands in whichever of the two
   basins fits that draw better — invisible to the within-fit restart-uniqueness check, since all
   5 restarts of one fit converge to the *same* basin regardless of which one. Gate E2's
   profile-likelihood design does not answer this failure mode, since profiling around a found
   optimum cannot reveal a comparably-good distant basin it never visited; a from-scratch
   parametric bootstrap might, untested. **[measured] The swap reaches `interpret()`'s own
   relaxation report and is not cosmetic**: on a confirmed swapped-basin draw, the real
   1.24%-share, 140 Hz relaxation is not reported as uncertain, it *disappears*, replaced by a
   spurious 0.01%-share artefact three decades away in tau, unwarned — the exact kind of
   over-claim this file's honesty section exists to catch. **[measured] Widening the sweep
   window does not cleanly fix it** (30.0% → 58.3% → 15.6% → 57.8% coverage across four window
   widths, non-monotonic), so that is not the mechanism a remedy should be built around; nothing
   shipped, and a general detector is scoped like this repository's other multi-day algorithm
   rounds, not a same-session patch. §5 lists what was considered and left out with
   the measured reason beside each, §8 gives the order D1 → B → (A, withdrawn) → C → E → D2, and
   §3 records the reversal of an earlier survey correction that had called activation energies
   in scope on geometry grounds alone — true as far as it went, but superseded by the scope
   decision above that relating parameters *across conditions* is not this software's job
   regardless of whether the resulting number needs a geometry.

21. `docs/PARAM_OPTIMIZER_PLAN.md` — whether the parameter fitter's global stage
    (`core/fit.py`'s `_global_stage`, `scipy.optimize.differential_evolution`) could be replaced
    by a more modern optimiser. **Measured, not shipped.** Ten alternatives were implemented and
    compared at equal cost-function-evaluation budget (`benchmarks/screening_round/param_opt.py`,
    extended with a Wilson-interval gate this round added): L-SHADE decisively beat the incumbent
    on both Phase 1 arenas (a non-overlapping-CI win at 63% of the NFE on the R/C/L arena, a tie
    at 75% of the NFE on the harder R/C/L/CPE one), while SHADE, JADE, CMA-ES, PSO, a real-coded
    GA, `dual_annealing`, `basinhopping`, a from-scratch GP-EI Bayesian optimiser and `shgo` all
    tied or lost (`shgo` was excluded from the wider run on its own evidence: 361.7 s for one
    topology against under 1 s for every other arm, and it still missed the basin). Phase 2 wired
    L-SHADE into production and found it withdrawn its own decision rule earned: a T5-style
    `.summary()` comparison matched on 5 of 6 references and regressed the sixth (a `LARGE_
    REFERENCES` entry already documented in `docs/TOPOLOGY_6PLUS_PLAN.md` as a known hard,
    multi-modal landscape) from 5/12 seeds reaching the noise floor to 0/12, and the full test
    suite then surfaced three failures on small, noise-free circuits in
    `tests/test_discover_skeleton.py` — a robustness gap, not merely a quality trade-off, which is
    the stronger of the two reasons the round stopped. `core/fit.py` is unchanged; the
    experimental `core/lshade.py` module was removed rather than left unused in the production
    tree, and the benchmark harness's new arms stay as a measurement instrument, the same way
    CMA-ES and Sobol multi-start already did from the round that rejected them.

22. `docs/PARAM_BUDGET_PLAN.md` — whether the exhaustive search should be budgeted by free
    parameters rather than raw element count, since a `C` costs one and a `CPE` costs two.
    **Phases 0-7 done (all seven items of that plan's §9); phase 8 (moving the default) is
    blocked on R3's absolute level, not on E.2's stop rule below — that trip was re-measured at a
    proper seed axis and retracted, see the correction after item 5 below — phase 9 (browser) not
    attempted.** R3 was then re-measured with the equivalence-class-aware check
    `docs/IMPACT_PLAN.md` §4.4 had left unbuilt (`docs/SMALL_SAMPLE_REVIEW.md` A-2 follow-up,
    2026-09-14): 31% (elements) / 60% (`params<=6`), both still short of the 80% bar, so item 8's
    blocker does not move — but `params<=6`'s advantage over the element axis is now
    statistically significant (p=0.0129, robust to the weighting used, p=0.0074 under
    `modulus`) where the strict `stable` field saw none (p=0.2101).
    `discover(max_params=...)` and `--max-params` ship as an opt-in lever, default `None`, and no
    default has moved. The originally suspected mechanism does not exist: tier 1 and
    tier 2 already feed `n_params` to the chosen criterion, and `recommended`'s first key,
    `Circuit.complexity`, **was** a weighted sum rather than a count — see item 6/7 below for why
    that is now stated in the past tense — so no code path lets a CPE win a
    comparison for being counted as one element. What *is* raw element count, unconditionally, is
    the budget, the `complete_up_to` coverage claim and the tier-2 refit quota, and those are
    measurably distorted — at element cap 5 on the default pool, 79% of the enumerated space
    carries more free parameters than the entire `R,C,L` cap-5 space allows, while a parameter
    budget of 6 costs about a quarter *less* work (the topology-count view said "+8%"; that is the
    wrong quantity, because the mix shifts away from the expensive element, 84.9%→32.3%
    CPE-bearing) and reaches every six-element `R,C,L` topology exhaustively — the reach
    `TOPOLOGY_6PLUS_PLAN.md` built the whole growth stage for and still ships off by default. The
    plan's own §8 records what its first draft missed before any code was written: no truth
    anywhere in this repository is small in elements and large in parameters, so every existing
    benchmark would return a vacuous pass and parameter-dense negative controls have to be built
    before anything is wired (§9 phase 2); a parameter budget is derivable from the spectrum's own
    `n_data` in a way an element count never could be, which `CLAUDE.md`'s own "derived from the
    spectrum's own shape" rule was not checked against until this pass. Every phase states in
    advance what result means "do not ship," and a null result is acceptable after phase 1.
    **Phase 1 [measured]**: the parameter-axis enumerator (`core/enumerate.py`'s
    `enumerate_topologies_by_params`/`enumerate_up_to_params`/`count_topologies_by_params`, plus
    `core/circuit.py`'s `count_params`) reproduces the element-axis enumerator exactly on
    unit-parameter-cost pools and agrees with an independent naive filter on mixed-cost pools;
    `tests/test_enumerate.py` is untouched byte-for-byte, and `ev5_fingerprint.py` is
    byte-identical before/after, since nothing in `discover.py` calls the new code yet.
    **Phase 2 [measured]**: three parameter-dense negative-control truths built
    (`benchmarks/six_plus/param_dense_truths.py`, ratio 1.4-1.6, all passing the same four-part
    admission screen `six_plus/truths.py` uses) since F7 found none exist anywhere in this
    repository. Even on today's element axis, with the truth's own topology exhaustively
    enumerated, recovery of these CPE/SKINF-dense truths is seed-dependent and well under
    100% (1/3, 2/3, 1/3 recommended across seeds) — the basin-lottery mechanism
    `TOPOLOGY_6PLUS_PLAN.md` §2(a) already measured for tier-1 screening, now confirmed on the
    class this plan's Phase 3 will budget. `benchmarks/measured/`'s real-data R2/R3 gates were
    re-run as the "before" baseline (R2 1/7 in-band, R3 2/7 stable at 29% against an 80% bar,
    both consistent with `IMPACT_PLAN.md` §4's existing numbers) — with a caveat worth carrying
    forward: `measured.py`'s default `--time-limit` is unbounded, and one real dataset's
    `mode="auto"` fallback ran for approximately two hours of continuous CPU time before being
    killed, so every future run of that script needs an explicit `--time-limit`.
    **Phase 3 [measured]**: the budget is wired opt-in — `Enumeration` carries its own `axis` and
    `element_cost`, `complete_up_to` keeps its exact meaning and is *derived* as
    `complete_up_to_params // m` rather than repurposed, the parameter-budget path prints a
    coverage sentence of its own that states which element count it does cover and why the next
    one up is outside the budget, and `max_params` is refused outright with `skeleton` or
    `growth_width > 0`. The non-negotiable gate — `ev5_fingerprint.py` byte-identical on the
    element path — **passed only on the second attempt**, and the first is the part to remember:
    adding the three new fields to `to_dict()` changed the fingerprint on every reference while
    changing no number, because EV5 fingerprints that dict and an always-null key is still a key.
    The wire schema keeps them out until phase 9; `completeness()`'s prose carries them meanwhile.
    **G1 passed on both axes** (all three `REFERENCES`, two seeds: `reported`/`on_front`/
    `recommended` 6/6 either way), and the cost proxy F6 predicted from topology counts held in
    direction but not in size once it was real fits — 3.5-4.3x faster on the widest pool, a wash
    on one, 15% *slower* on the one whose pool prices `W` at one parameter, so a later ladder over
    `P` has to be read per pool. **E.1's honesty reading tripped its own pre-registered stop rule,
    unanimously (9/9 runs), and that is the most useful result the phase produced**: under a
    budget outside a truth's own cost, the search correctly failed to find it and *every* run
    instead recommended a wrong five-element circuit with `n_unresolved = 0`, under a coverage
    sentence claiming completeness only to three elements — true in every clause, misleading
    regardless, the exact shape `docs/HANDOFF.md` §3 already lists several of. Fixed rather than
    shelved, since the rule's own wording asked for a fix: `DiscoveryResult
    ._with_recommendation_note` now says so whenever a recommendation's size exceeds
    `complete_up_to`, worded like the growth stage's own equivalent note, and — the detail worth
    keeping — the gap was never parameter-specific (a `seeds=` circuit or the genetic fallback
    could always have triggered it on the element axis; nothing ever checked), so the fix applies
    on both axes. Re-verified byte-identical on the element path after the fix. **E.2 [measured,
    2026-09-10] tripped the lever's own stop rule.** Re-running `benchmarks/measured/measured.py`
    pipeline/split-half at `--max-params 6 --time-limit 60` against the element-axis baseline
    above: R2 is unchanged (1/7 in-band either way, the same dataset), but R3 falls from 2/7
    (29%) to **0/7 (0%)** — stop rule (e), "E.2's R3 falls," as written. Both numbers sit far
    below the 80% bar and the swing is two datasets out of seven, so this is not chased further
    as a mechanism this round, but it is recorded as the trip it is rather than read past on
    sample size — a plausible cause is the same one G1 already measured for this pool shape,
    `--pool auto`'s wider CPE/W-heavy candidates pushing `complete_up_to` down to as little as 3
    elements under a budget of 6, so odd/even halves are compared inside a smaller, more
    screening-dependent region than the element-cap-5 baseline explores. This changes nothing
    about the shipped, off-by-default status, but it means `docs/PARAM_BUDGET_PLAN.md`'s item 8
    (moving the default) is now explicitly blocked on addressing this finding rather than merely
    pending E.2's measurement. **Retracted, 2026-09-14 (`docs/SMALL_SAMPLE_REVIEW.md` A-2):** the
    element-axis baseline this trip rests on turned out non-reproducible — two byte-identical
    invocations of it disagree on `impedancepy-zplot`, the one dataset the "2/7" has ever been
    stable on — and the full 7-dataset × 5-seed grid on both axes found 8/35 (22.9%) elements vs
    **14/35 (40.0%) params≤6**, the opposite direction from the original trip, 16 discordant
    pairs giving real power, exact McNemar p = 0.2101 — not significant. The stop-rule trip is
    withdrawn; item 8 stays blocked only on R3's absolute level (23–40%, either axis, against an
    80% bar), a different and still-open reason. **Item 5 (X4 at P=7) [measured, 2026-09-10]: the parameter budget
    does not make `TOPOLOGY_6PLUS_PLAN.md`'s growth stage unnecessary.** `--max-params 7` on an
    `R,C,L`-only pool enumerates exhaustively to exactly seven elements, the same reach `grow`
    gets from growth; scored against the pre-registered rule ("supersedes growth iff it beats
    `grow` on `reported` for the six/seven-element truths on every shape and matches `base` on
    the control") on the same nine `six_plus` truths × 3 seeds `TOPOLOGY_6PLUS_PLAN.md` X4 used.
    The rule fails on its first tested shape: `params7` **loses** to `grow` on `ser6`'s
    `reported` (0/3 against 2/3), so it does not beat `grow` on every shape, regardless of tying
    or even winning elsewhere (`par6`/`mix6`/`par7`/`mix7` tie 3/3=3/3; `ser7`'s `reported` goes
    0/3 → 3/3 but its `recommended` stays 0/3 either way, so nothing the report says changes) —
    and it costs 2.3-2.8x more than growth on the six/seven-element cells for a recovery rate
    that is, at best, tied. **Corrected, 2026-09-14 (`docs/SMALL_SAMPLE_REVIEW.md` A-1): the
    original "most likely the tier-1 screening lottery" guess for both single-truth swings was
    wrong.** Re-measured at n=33 seeds, both sharpened into decisive, opposite-signed effects
    rather than washing out: `grow` reaches `ser6`'s class 17/33 against `params7`'s 0/33
    (p < 0.0001); `params7` reaches `ser7`'s class 12/33 against `grow`'s 0/33 (p = 0.0005). The
    mechanism was not chased further — out of that re-measurement's own scope — but the effect is
    real. `recommended` still never moved (0/33 either truth under `params7`), so the ship
    verdict is unchanged: `GROWTH_DEFAULT` stays `0` and nothing about `max_params`'s shipped,
    off-by-default status changes.
    **Item 6 (re-key the tier-2 quota) [shipped, all gates measured 2026-09-11].** `_quota_by_size`
    bucketed the tier-2 refit shortlist on element count while `_screening_score` already charged
    for parameters and the Pareto front dominates on `Circuit.complexity` — 5 buckets guarding a
    19-value axis on the default pool's cap-5 space. Re-keyed to `n_params`; `MIN_REFINE_PER_SIZE`
    lowered `5 → 3` by a pre-registered rule read off a free, no-fitting replay of a frozen
    21,057-topology landscape before any code changed. Ships a provable, tested corollary: inside
    a fixed-parameter-count bucket every scored criterion is `deviance(cost)` plus a constant, so
    the tier-1 shortlist is now criterion-invariant, voiding `docs/CRITERION_SELECTION_PLAN.md`
    §2(a)'s mechanism by construction rather than merely by low measured rate (updated there in
    the same commit). Full-cost G1 (`discovery_v2.py gate`, 3 references × 2 seeds, before/after)
    is 6/6 both before and after with **byte-identical recommended circuits on every cell**;
    `criterion_selection.py`'s Q1/Q3 slice (24 cells, before/after) shows `recovered` unfallen at
    100%/100% and `by_criterion_overfits` not risen (aic falls 83.3%→75.0%, bic unchanged), with
    23 of 24 cells identical on every field and the one that differs moving only the secondary
    `by_criterion` line, never `recommended`.
    **Item 7 (the `Circuit.complexity` surcharges) [measured and shipped 2026-09-12: a clean
    tie].** Four elements (`W`, `CPE`, `SKINF`, `SKINW`) carried a surcharge above their own
    parameter count; `Element.complexity`'s comment called this "deliberately expensive" for
    elements that "absorb a lot of unexplained behaviour", a rationale `HN`'s own value (`4.0`,
    no surcharge at all) already contradicted. An arm A (today's table) / arm B
    (`complexity = n_params`) comparison, run against the pre-registered rule from item 6's own
    §7, tied on every cell that could move it: 0 of 12 `criterion_selection.py` negative-control
    cells differ on `recovered`/`recommended_correct`/`by_criterion_overfits`, and 0 of 9
    `param_dense_truths.py` cells differ on `reported`/`on_front`/`recommended` — the param-dense
    `reported` total (4/9) reproduces Phase 2's own basin-lottery baseline (1/3, 2/3, 1/3) exactly
    on both arms. Neither clause of the rule fired, so the surcharge collapsed:
    `Element.complexity` is now a property returning `float(self.n_params)` for every element,
    replacing twelve per-class constants that could drift out of sync with `n_params` on their
    own; `Circuit.complexity` keeps its own name so a future weighting has one place to be
    reintroduced if a measurement ever justifies one. EV5 before/after (all three `REFERENCES`):
    `n_evaluated`, `complete_up_to` and `recommended` byte-identical on all six rows; the Pareto
    front's *membership* shifts on two of three references in the direction the mechanism
    predicts (a surcharged element's complexity falling to match a plain R/C/L candidate's changes
    which one dominates) — explicable, not a regression, and `recommended` never moved.

23. `docs/EVOLVE_COMPUTE_SKIP_PLAN.md` — what the genetic fallback already skips (a persistent
    best-wins canonical-form cache, propose-until-unique breeding dedup, two-tier screening, and
    warm-start inheritance with a "close enough" skip — but no early-abandon in tier 1, unlike the
    exhaustive path), and four proposed additions. **Written 2026-09-12; §3.1 (idea 2c
    integration) built, measured and shipped 2026-09-13 -- the broad, steady-state scope; §3.2
    built, measured and reverted 2026-09-12; §3.4's cheap proxy count also ran 2026-09-12; §3.3
    still plan-only.** **§3.1 [measured, shipped, 2026-09-13]**: `evolve_plan` is now a true
    steady-state (overlapping-generation) proposer rather than a discrete-generation loop --
    parent selection at proposal time against a live-updated archive, not at a fixed generation
    boundary, which is what `docs/SEARCH_SPEEDUP_PLAN.md`'s own idea 2c write-up said the real win
    needed. A new `_SteadyState` class proposes one individual at a time (elite repeats first,
    against the *true* `population`'s own quota rather than a dispatch window's width, then
    tournament-bred children via `_propose_child`, factored out of `_next_generation`'s own body
    so both share one implementation, verified behaviour-preserving before anything else changed);
    `evolve_plan`'s protocol became a **sliding window** (`EvolveBatch.tasks:
    list[_EvolveTask | None]`, a fixed-length window continuously refilled slot-by-slot as
    outcomes return) rather than a whole-generation batch. Both gates passed decisively:
    **`workers=1` byte-identity held exactly** (four real `discover(mode="evolve")` configurations,
    compared field-for-field including the full candidate list, against the unmodified code in a
    disposable `git worktree`), the 480-seed McNemar quality gate found no hit-rate drop on either
    frozen arena (`land_rcl6.json` 245/480 vs 247/480, p = 0.9007; `land_series_rcl6.json` 253/480
    vs 254/480, p = 1.0000), and the `workers=8`/300s throughput gate **roughly doubled**
    `n_evaluated` on both truths (`par6` 1366 → 2835, `ser6` 1095 → 2310) against the post-T4
    baseline. The CLI driver moved to `concurrent.futures.ProcessPoolExecutor` +
    `wait(FIRST_COMPLETED)`; the browser gained an `evolve_chunk` constructor parameter (default
    `REFIT_CHUNK`) so it dispatches its own worker-pool width instead of exactly one offspring at a
    time regardless of how many Web Workers it has -- four JS/Python test drivers that unpacked
    every window slot unconditionally needed the same one-line fix (skip a `None` slot, report
    `None` back). Full suite green: `pytest` 1125 passed/19 skipped/0 failed (one test that spied
    on `_next_generation` directly was updated to spy on `_breeding_pool` instead, since the
    steady-state path no longer calls `_next_generation` at all), `mypy --strict`/`ruff` clean,
    `npm run check`/`npm run smoke` clean including the browser's own genetic-fallback check at
    its new default width. `_next_generation` itself is untouched and still real, shipped code for
    every other caller. Idea 2c's underlying dispatch-mechanism speedup was already measured in
    isolation before this: 33.6% from replacing a generation's synchronous `executor.map` barrier
    with continuous dispatch (`docs/SEARCH_SPEEDUP_PLAN.md`), never inside the real loop until now.
    **§3.2 [measured, 2026-09-12]**: `fit()` gained an `abandon_above` parameter
    mirroring `screen()`'s own (an abandoned candidate keeps a real, finite-AICc `FitResult`, its
    Jacobian from a cheap finite difference, rather than a degenerate one), wired into
    `_evolve_one`'s search-stage call at `ABANDON_FACTOR * reference`. Correctness held at reduced
    scale (3 seeds, `workers=1`: `recommended` and the full Pareto front byte-identical with the
    check on or forced off) — but the speed clause failed: 99 real search-stage calls from a live
    evolve run, replayed with and without the check, showed 26% triggering the abandon path for
    only a **3.5% wall-clock reduction**, the same "the shortened stage isn't the dominant cost"
    shape `docs/SEARCH_TIME_PLAN.md` §3.5 found for spectrum thinning that same week. **Reverted**
    (`fit.py` and `discover.py` both, via `git checkout`) rather than left shipped-but-useless;
    `tests/test_fit.py`'s 46 tests re-run clean after the revert. **The cheap count (§3.4)** found
    that of 21 archived candidates from one `discover(mode="evolve")` run on a 10-element truth, 12
    numeric equivalence classes formed, 7 of them multi-member, covering 76% of the archive —
    extending `SEARCH_TIME_PLAN.md` §3.4's already-known frozen-table multiplicity finding to a
    live evolve archive, on one run, without changing that finding's own disposition (still a
    count, not a decision to build).

24. `docs/ALGEBRAIC_EQUIVALENCE_PLAN.md` — preliminary experiments (not a build plan) for
    detecting equivalent-circuit degeneracy algebraically or via a precomputed table, the two
    heavier approaches beyond the numeric post-hoc clustering `SEARCH_TIME_PLAN.md` §3.4 already
    measured. **Both spikes run 2026-09-12, the second with the user's explicit authorization to
    install SymPy as a dev-only dependency; a full production build of either approach is not
    attempted, and remains its own, separate decision.** The precomputed-
    table spike found the opposite of what it expected: **size is not the binding constraint** —
    the full `n<=8` default-pool table (1,205,566 topologies, measured by
    `count_topologies`/`enumerate_topologies`, not projected) is ~43 MB raw JSON / ~5.7 MB
    gzip-compressed, comfortably inside the 17–41 MB cold-start budget
    `STARTUP_AND_EDITING_PLAN.md` §3 already fights to hold. **Build time is**: the only
    dataset-independent way to populate such a table without a symbolic engine is to screen every
    topology once and cluster by cost, and this project's own already-measured per-screen costs
    put that at roughly 42–54 hours of continuous 8-worker compute for one pass — about two orders
    of magnitude past this document's own "a few hours" bar, and a cost that recurs on every
    canonicalization or pool change. This inverts the plan's original framing: a cheap dictionary
    is not a free-standing alternative to the symbolic-engine spike, it is *downstream* of it (or
    of an equally cheap algebraic shortcut), because only an algebraic method makes populating the
    table's class assignments cheap in the first place. **The SymPy spike then ran and passed all
    three of its own pre-registered clauses** (`benchmarks/speedup/idea_sympy_equivalence.py`):
    zero false positives on 18 negative-control comparisons, both known equivalent-pair cases
    (idea A's closed form, idea A2's order-2 Foster/Cauer pair) recognised — one to exact symbolic
    zero, one to a 3.4e-20 relative residual, comfortably inside a 1e-6 tolerance the spike found
    it genuinely needs (float-derived closed-form parameters essentially never cancel to a literal
    `0`, a real correction to the plan's first-draft design, not a loosened bar) — and per-pair
    timing (worst 0.11 s) well inside the "~1 s" ceiling. Confirmed at the scale tested (R/C/L
    only, hand-supplied equivalent pairs); no general-purpose detector or production table was
    built, and both remain the user's own decision to authorize.

25. `docs/DE_KERNEL_PLAN.md` — `SEARCH_TIME_PLAN.md` §8's one unclaimed lever (SciPy's own DE
    bookkeeping, 48–67% of the global stage), built and shipped. **Implemented and measured,
    2026-09-13.** A bit-exact route was tried first: `core/de.py`'s prototype reproduces
    `scipy.optimize.differential_evolution`'s own RNG stream and output exactly (72/72 bit-exact
    cases) but was not fast enough (0.76–0.87x scipy's per-iteration time against a 0.75x bar,
    only 1/6 topologies clearing it) — the bit-exact and the fast routes turned out not to be the
    same thing here, and per the pre-registered stop rule this routed to a relaxed variant rather
    than shipping. The relaxed variant (one deliberate, non-bit-exact departure — donor indices
    for a whole DE generation drawn in one batched call instead of scipy's own per-candidate
    sequential shuffle) measured 35–46% faster per generation and passed a four-clause quality
    battery: two Wilson-CI frozen-landscape arenas (1125 paired samples, no significant
    difference on either), an end-to-end `.summary()` pipeline comparison (5/6 references
    identical or a benign already-known "which exact-equivalence-class member does a restart
    land on" relabeling, 1/6 a single unreplicated regression), and a 27-cell recovery check
    (cell-for-cell identical to the incumbent). **The one clause that mattered most to get right
    is a lesson about sample size, not about the kernel**: a 12-seed reliability sweep of this
    project's hardest known multi-modal landscape (the same one `PARAM_OPTIMIZER_PLAN.md`'s
    L-SHADE regressed) read 5/12 vs 2/12 and looked like a decisive failure — exact McNemar on
    that draw is p=0.25 with only 3 discordant pairs, essentially no power, and a 120-seed
    re-run found no significant difference at all (p=0.84; baseline's *true* rate on that
    landscape is ~13%, not the 42% twelve seeds happened to show). Shipped:
    `core/de.py::de_best1bin` is what `fit.py:_global_stage`'s `workers=1` branch calls now;
    `pytest` is unchanged at 1132 passed/19 skipped, `mypy --strict`/`ruff`/`npm run
    check`/`npm run smoke` all clean. The benchmark instruments (both DE prototypes, the
    monkeypatch harness, the pipeline/known-trap/recovery scripts, and a new arm in
    `param_opt.py::ARMS`) stay in the tree per this project's own standing precedent for
    measurement code, whatever the ship verdict.

26. `docs/SMALL_SAMPLE_REVIEW.md` — a pass over this repository's own decision record looking for
    one specific failure shape: a change rejected, or a default left unmoved, on a negative
    reading from very few seeds or very few real datasets while every other reading was healthy.
    **Two of three candidates re-measured; the third deliberately not, and why is recorded rather
    than left pending.** **A-1** (`docs/PARAM_BUDGET_PLAN.md` item 5's `ser6`/`ser7` swing,
    attributed to "the tier-1 screening lottery" on n=3 seeds): **[measured] the guess was
    wrong.** At n=33 both swings sharpened into decisive, opposite-signed effects rather than
    washing out — `grow` 17/33 vs `params7` 0/33 on `ser6` (p<0.0001), `params7` 12/33 vs `grow`
    0/33 on `ser7` (p=0.0005) — a real, size/shape-dependent effect, not noise; `recommended`
    still never moved, so nothing about `max_params`'s off-by-default status changes. **A-2**
    (`docs/PARAM_BUDGET_PLAN.md` E.2's real-data split-half stability, a 2/7→0/7 swing under
    `--max-params 6`): **[measured] withdrawn, and the mechanism is sharper than "small sample"**
    — the command itself is not reproducible at the `--time-limit` it was measured under (two
    byte-identical invocations disagree on the one dataset the "2/7" was ever stable on), and the
    full 7×5 seed grid found 8/35 (23%) elements vs 14/35 (40%) params≤6, the *opposite*
    direction, 16 discordant pairs, p=0.21 — not significant. Item 8 (moving the default) stays
    blocked, now only on R3's absolute level failing its 80% bar, a different and still-open
    reason. **A-3** (`docs/IMPACT_PLAN.md` §2.4's `weighting="auto"` N2, a 1-seed,
    2-of-3-reference regression): **deliberately not re-measured** — the wider 37-cell grid would
    only ask whether that regression is mechanistic, and cannot remove the actual block, since
    §4.3's gate R2 already found `weighting="auto"`'s `chi2_reduced` 1000×-30000× outside its own
    assumed band on six of seven real spectra, independent of N2's sample size. Two near-misses
    already caught and resolved inside their own rounds (`docs/DE_KERNEL_PLAN.md` clause 3's
    12-seed illusion; `docs/EVOLVE_SEARCH_PLAN.md` §§3.4.4/3.5's 120-seed "significant" arms
    demoted at 480) are recorded as not needing re-measurement, alongside
    `docs/PARAM_OPTIMIZER_PLAN.md`'s L-SHADE withdrawal, which is convergent evidence (a
    regression plus independent test failures) rather than a lucky draw and so is not a candidate
    either. New shared instrument: `benchmarks/paired_stats.py::mcnemar_exact`, the same exact
    two-sided binomial `benchmarks/screening_round/arms.py::_sign_test` already used, factored out
    for reuse rather than re-derived.

27. `docs/VARPRO_PLAN.md` — eliminating one impedance scale per root child by linear least squares
    (every subtree is homogeneous in its scale, so this applies to every topology). **Measured
    2026-12-29, nothing shipped, `core/` unchanged.** Tier 1 **fails twice**: V3, then V9 on fresh
    seeds with a corrected bar and a tuned abandon factor — 0.87x the CPU time, but two
    low-complexity circuits vanish from the front on every `mw2` seed, because a parallel root is
    solved on the admittance and a poor fit is therefore scored far too harshly (§10.1). Tier 2
    (arm D) passes end to end (0.24x the tier-2 time), on the uniqueness warning and under Pyodide,
    all at `modulus`, and **fails under `unit`, `proportional` and `auto`** (§9). A `modulus`-only
    version was then built into the core, confirmed end to end on fresh seeds (V11), and **reverted
    because V12 failed** (§12): resonator circuits, where five restarts agree on a wrong basin and
    nothing warns — on `srf3` the true topology came back at 1500x its cost. The implementation is
    kept as `benchmarks/speedup/varpro_core.patch`. Cutting the refit budget
    *without* elimination fails: on all 9 losses the restarts agreed on a wrong basin. §6.1 is worth
    reading on its own: the shipped screen can mis-score a near-tied competitor 500x, so a "correct"
    recommendation can be luck. §13 asked whether the *shipped* `fit()` shares arm D's failure:
    [measured] no, 0 of 360 fits wrong on 18 truths including every resonator; `LARGE2` alone is
    12 of 20 wrong. Do not cut `restarts=5`: one restart finds `srf2_close` only 41% of the time.

Update these when decisions change.

## Stack and conventions

- Python >= 3.12, package name `autocircuit`, layout `src/autocircuit/`.
- Tooling: `pytest`, `ruff` (lint + format), `mypy` (strict on core modules). Install with
  `pip install -e .` (`uv` is not available on this machine).
- **`numpy` and `scipy` are the only runtime dependencies, and that is a hard rule** — it is
  what lets the same wheel run under Pyodide in the browser. The CLI therefore uses stdlib
  `argparse`, not `typer`/`click`. Do not add a runtime dependency without changing this file.
- No file-dialog/GUI/OS-specific code anywhere in `autocircuit.core`.
- All angular frequency internally: `omega = 2 * pi * f` in rad/s; data files store Hz.
- Impedance is `complex128` numpy arrays throughout; never split re/im into separate paths.
- Every circuit element implements the same interface (impedance function, parameter metadata
  with units/bounds/log-scale flag, SPICE synthesis hook).
- Tests: every element gets an analytic-value test; every fitter feature gets a synthetic-data
  round-trip test (generate from known circuit + noise, recover within tolerance).
