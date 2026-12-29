# Scale elimination (variable projection) for the global stage

**Status: measured 2026-12-27/28, bars fixed beforehand. E1 (tier 1) FAILS on V3 and does not ship.
E2 (tier 2) passes V4 with arm D, which is a candidate for a production patch, not yet a shipped
one: section 6.3 lists what is still unmeasured. `autocircuit.core` is not modified.**

## 1. The lever

`SEARCH_ALGORITHM_SURVEY.md` (h) listed VARPRO as limited to series R, series L and Foster
residues, and `SEARCH_TIME_PLAN.md` section 3.4 set it aside because "circuit impedance is not
linear in most of its parameters". Neither measured it, and both miss one fact: **impedance is
homogeneous.** Multiplying every R, L, A by `s` and dividing every C, Q by `s` multiplies the
impedance of any subtree by `s` and leaves every time constant alone. So every child of the root,
however deeply nested, carries exactly one linear parameter -- its impedance scale:

* **Series root**: `Z = sum_k c_k * phi_k(omega; theta)`, linear in `c_k > 0`.
* **Parallel root**: `Y = sum_k c_k * psi_k(omega; theta)`, linear in `c_k > 0`. The least
  squares is solved on `Y` with weights `w * |Z_data|^2` (first-order equivalent), and the
  candidate is then **scored on the real Z cost**, so the energy the search sees is honest.

One leaf per root child (the *gauge* leaf) is pinned at the centre of its own box, the search runs
over the remaining parameters, the `c_k` come from a small non-negative least squares batched over
the population, and the result is mapped back to natural parameters and polished by the ordinary
trust-region fit **in the full space**. Reported numbers, Jacobians and standard errors would
therefore come from the machinery that produces them today.

## 2. What the pilot measured (scratch prototype, 30 seeds, not evidence for shipping)

True topology given, one tier-1 screen at the shipped budget, hit = within 1% of the best cost
seen: `ser6` 9 -> 30 of 30, `mw4cpe` 15 -> 30, `srf2` 1 -> 26, `srf3_close` 1 -> 21; `mix5`
21 -> 22 and `LARGE_REFERENCES[2]` 1 -> 3, i.e. no real help there. No truth of 19 got worse. On
200 random five-element topologies per spectrum, best-quartile hit rate went 66 -> 82%, 26 -> 72%
and 46 -> 80%.

Separately, tier 2 was 77-79% of a serial run at `exhaustive_limit=4` on two references, nearly
all of it differential evolution. On 14 topologies of one spectrum, five restarts at the
*screening* budget matched `fit()` at about an eighth of the time -- with plain DE as well as with
elimination, so that saving is a budget finding and not a VARPRO one. It is not safe as it stands:
`srf3` stuck at 19.8 against 0.0157.

## 3. E1 -- tier 1

Arms: **A** `fit.screen()` as shipped; **B** the same budget (`popsize=8, maxiter=40`), same
abandon rule and same polish, with scales eliminated.

* **V1 (truths).** 19 truths (9 `six_plus`, 7 `speedup`, 3 `LARGE_REFERENCES`), 120 optimizer
  seeds each, one 1%-noise realisation. Hit = within 1% of the lowest cost either arm reached on
  any seed. **Pass:** pooled exact McNemar favours B at p < 0.01, *and* no single truth favours A
  at p < 0.05 after Holm correction over the 19.
* **V2 (landscape).** Five spectra (three `REFERENCES`, `par6`, `ser6`), each with its own pool,
  400 random enumerated five-element topologies. Both arms are judged at seed 0 against the best
  of three seeds of *both* arms, so the reference is symmetric. **Pass:** B hits significantly
  more often on the best-cost quartile (pooled, p < 0.01), loses on no spectrum at p < 0.05
  (Holm over 5), and total wall-clock over the same topologies is no higher than A's.
* **V3 (end to end).** `discover(mode="exhaustive", exhaustive_limit=5)` on the three
  `REFERENCES`, two seeds, tier 1 swapped only. **Pass:** `reported` stays wherever A has it, and
  no cell loses `recommended`.

## 4. E2 -- tier 2

Topologies: from V2's sample, the union of each arm's top 15 per spectrum (neither arm chooses the
arena alone), plus the 19 truths. Every arm ends in a `PUBLISH_LOCAL` full-space polish.

| arm | global stage |
|---|---|
| **A** | `fit(restarts=5)` as shipped, seed 0 |
| **A'** | the same at seed 1000 -- how often the incumbent loses to *itself* |
| **S** | five plain-DE restarts at the screening budget, escalating as D does, to A |
| **C** | five eliminated restarts at the screening budget, no escalation |
| **D** | C, and unless at least two restarts land within 1% of the best, five more eliminated restarts at the publication budget (`popsize=20, maxiter=400, tol=1e-8`), keeping the best |

S separates what the smaller budget buys from what the elimination buys.

**Bar, and one change made before measuring.** The proposal said "zero refits more than 1% worse
than A". A is itself stochastic, so a zero bar could reject an arm for losing a lottery the
incumbent also loses. **V4 passes for an arm iff** (a) its count of refits more than 1% worse than
A is no larger than A''s, (b) the count worse by more than 2x is also no larger than A''s, and
(c) its total time is at most half of A's. The zero-bar reading is reported beside it.

If both S and D pass, the simpler S is preferred unless D is also better than S on cost
(McNemar on "more than 1% worse than the best of all arms", p < 0.05) or at least 20% faster.

### 4.1 Readings fixed before the full run

The harness (`benchmarks/speedup/varpro.py`, `varpro_e1.py`, `varpro_e2.py`) needed these, and
they were settled after a wiring-only smoke test and before any full-size run:

* V2's quartile is `best <= 25th percentile` per spectrum; "loses on no spectrum" is judged on
  that quartile; the time clause sums all three seeds over all topologies.
* V4's "top 15" ranks by each arm's seed-0 screen cost.
* S and C use seeds 0-4, D's escalation 5-9. S's escalation returns the better of its own stage
  and A's result, and is charged A's time.
* The time clause is a sum, so a few topologies can decide it: the smoke test met one where a
  small-budget restart took 27-54 s, presumably in the `PUBLISH_LOCAL` polish. Median and
  per-topology ratios are reported beside the sum; **the bar stays on the sum.**
* The batched NNLS never re-adds a dropped variable. It disagrees with `scipy.optimize.nnls` on
  10.6% of random problems and is suboptimal for 0-3.6% of real population members. It is measured
  as it is, not improved mid-round.

## 5. What a pass would and would not mean

A pass licenses a production patch, not a changed claim. It does not fix `ser6`/`ser7`
recommendation (`TOPOLOGY_6PLUS_PLAN.md` section 5.10: the parsimony band decides that). Before
shipping, `restart_spread` needs its own check: five restarts that converge more reliably must not
make a non-unique parameter look unique. Results are for `modulus` weighting unless stated.

## 6. Results

Raw records: `benchmarks/speedup/varpro_v1.jsonl`, `_v2`, `_v3`, `_v4`.

**V1 PASS.** 2,280 pairs: hits 1278 -> 1929, A only 66, B only 717 (p = 5e-139); time 0.58x. No
truth favours A. `mix5`-`mix7`, `par5` and `ser5` show no significant gain, and `srf3` takes 1.48x
the time.

**V2 PASS, with little room on time.** Best quartile (500 pairs): hits 264 -> 368, A only 50, B
only 154 (p = 1.6e-13); no spectrum favours A, `ser6` alone is not significant. Total time 0.95x,
but `cap` is 1.30x and `ser6` 1.20x. In tier 1 this is a reliability lever, not a speed one.
The analysis first printed p = 1 and FAIL here: the counts were numpy int64 and `2**204` overflowed
to zero inside `paired_stats.mcnemar_exact`. The harness now passes plain ints and the value agrees
with `scipy.stats.binomtest`; no data and no bar changed. The other callers of that formula count
with Python integers, so no earlier verdict is affected.

**V3 FAIL: 1 of 6 cells loses `recommended`; `reported` holds 6/6.** E1 therefore fails as
pre-registered. Every cell is also slower end to end, by 10-37% (total 1.27x; cells ran under
uneven machine load, so read the direction rather than the digits).

### 6.1 Why the recommendation changed: the incumbent had missed a candidate

The cell is Randles, seed 1. `p(R1-C1,R2-W1)` has the same complexity as the truth
`R1-p(C1,R2-W1)`, and its best fit is within 0.06% of the truth's response everywhere. On this
noise draw it fits *better*, by 0.07 AICc (cost 0.0114210 against 0.0114266), so the
`(complexity, aicc)` rule picks it whenever it is on the table. The shipped tier-1 screen scored it
5.90, five hundred times its optimum; elimination scored it 0.011421. So the incumbent recommended
the truth because it had lost the competitor, not because it had rejected it.

That explains the failure and does not overturn it: the bar said no cell may lose
`recommended`. What it exposes is a reporting question, separate from any optimizer: two circuits
0.07 AICc apart are not distinguished by the data, yet they fall outside `EQUIVALENCE_RTOL = 1e-6`,
so the report names one of them without saying the other fits as well.

### 6.2 Why tier 1 got slower inside `discover()`

[measured, 90 V2 topologies per spectrum, abandon threshold as `discover` sets it] The global stage
is as fast or faster, but better raw costs get under the 100x abandon threshold, so many more
candidates reach the polish: 13 -> 39 of 90 on `cap` (polish 1.5 -> 42.7 s), 2 -> 24 on `mw2`,
18 -> 65 on `randles`. V2 ran with `abandon_above=inf` and could not see this; the omission is this
plan's. A retuned abandon rule is the obvious follow-up and has not been tried.

### 6.3 V4 and what is still open


**V4: C and D PASS, S FAILS.** 129 topologies (19 truths, 110 from V2):

| arm | >1% worse than A | >2x worse than A | >1% worse than best of all | time / A |
|---|---:|---:|---:|---:|
| A | - | - | 8 | 1.00 |
| A' | 4 | 1 | 7 | 0.87 |
| S | 9 | 9 | 14 | 0.62 |
| C | 2 | 1 | 3 | 0.27 |
| D | 1 | 0 | 2 | 0.36 |

* **The pilot's reading that the saving is mostly a budget finding does not hold.** Cutting the
  budget with plain DE is unsafe: on all nine of S's losses its restarts *agreed* on a wrong basin
  (most with costs hundreds of times A's), so the agreement test never escalated.
* The original "zero refits worse" bar is failed by every arm, the incumbent's own reseed
  included. D's single loss is 4%: `p(p(R1-CPE1,CPE2)-CPE3,C1)` on `par6`.
* C's one large loss is `srf3` (19.8 against 0.0157), which D's escalation repairs. D is therefore
  the arm to carry forward; it is also the only one with no loss beyond 2x.
* A itself is more than 1% off the best known fit on 8 of 129, D on 2.
* D's agreement test can be fooled in principle exactly as S's was. It was not here beyond the 4%
  case, and nothing in this round proves it cannot be.

Before D could ship: `discover()` end to end with tier 2 swapped (this round swapped tier 1 only);
the `restart_spread` check of section 5; weightings other than `modulus`; and the browser path.

## 7. E3 -- the open checks on arm D (registered 2026-12-28, before any E3 run)

`src/` stays unmodified. `fit_d` is arm D returning a real `FitResult`: stage 1 is five eliminated
restarts at the screening budget (seeds +0..4); unless at least two are within 1% of the best, five
more at the publication budget (seeds +5..9). Values, statistics and warnings come from the best
solution, and `restart_spread` from *all* restarts run, through `fit._restart_spread` itself.

**V5, `discover()` end to end.** `mode="exhaustive"`, `workers=1`. Tier 1 is untouched by D and
deterministic, so each cell runs it once under A and *replays* the recorded screen costs for A'
(tier 2 reseeded by +1000) and D; total time is recorded tier 1 plus the arm's own tier 2.
Cells: the three `REFERENCES` at limit 5 (seeds 0-1 for `cap`, 0-3 for `mw2` and `randles`), and the
seven measured datasets at limit 4 with pool R, C, L, CPE (seed 0, no truth). Pass iff
(a) no reference cell that A gets right loses `reported` or `recommended`;
(b) on measured data D's recommendation differs from A's in no more cells than A''s does, or every
extra difference has a lower D chi-squared on the refitted topology that caused it;
(c) D's summed tier-2 time is at most half of A's.

**V6, the uniqueness warning.** V4's 129 topologies, `modulus`. A reference panel independent of
every arm (five plain and five eliminated publication-budget restarts, seeds 2000-2009) says whether
a topology is non-unique: some parameter's `_restart_spread` over the panel exceeds the shipped
warning threshold. An arm *misses* when the panel flags and the arm has no restart warning; it is
*silent* when it then shows no warning of any kind. Topologies where the arm's cost is more than 1%
off the panel's best are counted separately. Pass iff D is silent no more often than the larger of
A and A', and D does not miss significantly more than A (exact McNemar, p < 0.05).

**V7, other weightings.** The same 129 topologies under `unit`, `proportional` and `auto`, arms A,
A', D. V4's three clauses, per weighting. `proportional` is the hard case: its real and imaginary
weights differ, so a parallel root's admittance solve no longer approximates the Z cost.

**V8, the browser's interpreter.** `fit_d` under Pyodide in Node on eight of the topologies: no
exception, chi-squared equal to the desktop's to 4 significant digits, and summed time at most half
of `fit()`'s there.

All four must pass for D to be put forward as a production patch.

## 8. E4 -- tier 1 again, with a corrected bar (registered 2026-12-28, before any E4 run)

**V3 stays a FAIL.** This is a new experiment, asked for by the user after seeing section 6. V3's
bar was badly posed: "no cell loses `recommended`" also penalises finding an equally good circuit
that the incumbent had mis-screened (section 6.1). It also had no clause on end-to-end time, where
E1 was worse. Both are corrected here, one looser and one tighter, and judged on noise seeds no
earlier round used. Tier 2 stays as shipped, so E4 measures tier 1 alone.

**Step 1, tune the abandon factor on the old seeds.** On the V3 cells (three `REFERENCES`, seeds 0-1,
limit 5) record each topology's raw global cost, polished cost and the CPU time of both stages, for
A and B, at the shipped factor 100. Replay the screen offline for B at factors 100, 30, 10, 5, 3, 2.
Choose the **largest** factor at which B's tier-1 CPU time is at most 0.9x A's in total and at most
1.0x on each reference, and the truth stays on the tier-2 shortlist in all six cells. If none
qualifies, E4 stops and fails on time. A keeps factor 100: it is the incumbent.

**Step 2 (V9), confirm on fresh seeds.** `discover(mode="exhaustive")`, limit 5, `workers=1`, A
against B at the chosen factor, both in one process with the order alternating. Seeds 2-4 for `cap`,
2-6 for `mw2` and `randles`: 13 cells. Pass iff all hold:

* (a) no cell loses `reported`;
* (b) no cell has a *real* loss of `recommended`. A loss is not real only when the replacement's
  complexity is no higher than the truth's **and** its cost is no higher than the truth's best known
  cost (lowest over both arms and a ten-restart refit), to 1e-6 relative. Every excused loss is
  listed by name;
* (c) summed CPU time of the whole `discover()` call: B at most A;
* (d) the Pareto front does not get worse: over all complexities on either arm's front, levels where
  B's best cost is more than 1% above A's are no more numerous than the reverse.

The factor is not revisited after step 2. A pass makes E1 a production candidate **together with** a
report change that names near-tied circuits; without it an excused loss still reads as a wrong
answer to the user.

### 8.1 Running order and how to resume

Started 2026-12-28 07:01, interrupted by a planned shutdown. Finished cells are kept and a rerun
skips them; a cell cut off midway starts over. No verdict is read from a partial file. From
`benchmarks/speedup`, one after another and never in parallel (the bars include time):

    python varpro_e3.py pipeline --out varpro_v5.jsonl
    python varpro_e3.py refits --out varpro_v6.jsonl
    python varpro_e3.py analyze --out varpro_v5.jsonl varpro_v6.jsonl
    python varpro_e3.py pyodide-cases --out varpro_v8_cases.json
    node varpro_pyodide.mjs varpro_v8_cases.json
    python varpro_e4.py trace --out varpro_v9_trace.jsonl
    python varpro_e4.py tune --out varpro_v9_trace.jsonl
    python varpro_e4.py confirm --factor <chosen> --out varpro_v9.jsonl
    python varpro_e4.py analyze --out varpro_v9.jsonl


## 9. E3 results [measured, 2026-12-29]

**V5, V6 and V8 pass. V7 fails under all three weightings, so arm D is not put forward**: section 7
required all four. The other project's R job was idle throughout (one process check a minute found
none until the last check, at the very end of `trace`).

| gate | result | detail |
|---|---|---|
| V5 | PASS | no reference cell of 10 lost; measured data: D differs from A in 0 of 7, A' in 1; tier-2 time 0.24x A |
| V6 | PASS | silent: D 1, A 3, A' 1; misses over 122 pairs: D only 5, A only 10, p = 0.30 |
| V7 `unit` | FAIL | >1% worse 15 (allowed 5), >2x worse 3 (allowed 1), time 0.69x (allowed 0.50) |
| V7 `proportional` | FAIL | >1% worse 14 (allowed 8), >2x worse 0 (allowed 3), time 1.37x |
| V7 `auto` | FAIL | >1% worse 17 (allowed 6), >2x worse 11 (allowed 5), time 0.92x |
| V8 | PASS | 8 of 8 topologies equal to 4 digits under Pyodide, time 0.41x |

Everything that passed (V4, V5, V6, V8) was measured under `modulus`, the default weighting.
Restricting D to `modulus` is therefore the reading the data suggests, but it was formed *after*
seeing V7 and is not a pass of section 7. It would need its own decision, and would leave the
fitter with two tier-2 paths.

## 10. E4 results

**Step 1 [measured, 2026-12-29]: factor 3 chosen.** The truth is on the tier-2 shortlist in all six
cells at every factor, for both arms. B's tier-1 CPU time relative to A's:

| factor | total | `cap` | `mw2` | `randles` | qualifies |
|---|---|---|---|---|---|
| 100 | 1.45 | 1.61 | 1.06 | 1.14 | no |
| 30 | 0.98 | 0.97 | 1.05 | 0.96 | no |
| 10 | 0.89 | 0.87 | 1.04 | 0.89 | no |
| 5 | 0.87 | 0.85 | 1.01 | 0.87 | no |
| **3** | 0.85 | 0.82 | 0.96 | 0.85 | **yes** |
| 2 | 0.82 | 0.78 | 0.96 | 0.84 | yes |

Factors 10 and 5 miss only on `mw2`, by 4% and 1%, which is within timing noise; the rule was
applied as written.

**Step 2 (V9) [measured, 2026-12-29]: FAIL, on clause (d).** 13 cells, no other heavy job running.

| clause | result | detail |
|---|---|---|
| (a) `reported` | PASS | none lost |
| (b) `recommended` | PASS | one loss, excused: `randles` seed 2 moved to `p(R1-C1,R2-W1)`, same complexity, cost 0.0130760 against the truth's best known 0.0130902 |
| (c) CPU time | PASS | 0.87x in total; `cap` 0.73x, `randles` 0.88x, **`mw2` 1.19x** |
| (d) front | **FAIL** | 10 levels worse, 0 better |

The truth was recommended in 10 of 13 cells under A and 9 of 13 under B. A itself misses `randles`
seeds 4 and 5 by the same near-tied competitor, so section 6.1 is a property of that spectrum.

### 10.1 Why the front got worse: poor fits are scored too harshly at a parallel root

The ten levels are two circuits, `p(R1,C1)` and `p(R1,CPE1)`, missing from B's candidate list on all
five `mw2` seeds. Neither is a good answer (cost 38 and 29 against the truth's 0.014), but they are
the honest low-complexity end of the front. The cause is in the step 1 trace, which was not
examined for it: `p(R1,C1)` has raw global cost 14517 under B against 37.97 under A, and
`p(R1,CPE1)` 192 against 29.06. At a parallel root the scales are solved on the *admittance* with
weights `w * |Z_data|^2`, which matches the impedance cost only when the model is close to the data.
A poor fit gets a bad score, is abandoned, and never reaches the polish that would correct it.
`p(R1,C1)` was already abandoned at factor 100, so the tuning is not the only cause.

Re-solving with weights taken from the previous model helps but does not finish the job [scratch
check, one spectrum]: `p(R1,C1)` goes 14640 -> 320 -> 218, still above a factor-3 threshold of
about 116. So this repair and the factor that makes B fast enough pull against each other.
It is also not the whole story of V7: of D's 46 losses there, 22 have a series root, where the
solve is exact.

### 10.2 Where this leaves the two levers

* **Tier 1 (E1): closed.** V3 and V9 both failed, and the most it bought was 13% of `discover()`'s
  CPU time, with one reference 19% slower.
* **Tier 2 (arm D): not put forward as registered.** Under `modulus` alone it passed V4, V5, V6
  and V8, and on the V5 cells it would cut tier 1 + tier 2 from 8236 s to 5218 s (0.63x). Using it
  for `modulus` only is a new decision (section 9), not a consequence of these results.

## 11. E5 -- arm D in the core, `modulus` only (registered 2026-12-29, before any code or run)

The user chose to adopt arm D for the default weighting. Restricting it to `modulus` was decided
after seeing V7, so it is confirmed on draws D has never been run on. The seeds of V9 are fresh for
D, since V9 kept the shipped tier 2.

**What ships.** `core/elimination.py` (the reduced problem, its NNLS, its global stage) and
`fit.refit()`, which is arm D when the weighting is `modulus` and plain `fit()` otherwise.
`discover._full_fit` calls it, which is the one place every tier-2 refit goes through: exhaustive,
growth, genetic fallback, worker processes and the browser. `fit()`, `screen()` and the `fit`
command are untouched. Everything a refit reports is still computed from a full-space polish at
`PUBLISH_LOCAL`.

**V10, equivalence to what was measured.** On V8's eight topologies `refit()` gives the same cost,
values, restart count and `restart_spread` as `varpro_fit.fit_d` (relative 1e-9), so V4, V5, V6 and
V8 carry over. Under every other weighting it is bit-identical to `fit()`.

**V11, `discover()` end to end on fresh draws.** V5's design with the production code as arm D.
Cells: `cap` seeds 2-4, `mw2` and `randles` seeds 4-8, and the seven measured datasets at search
seed 1: 20 cells. Pass iff
(a) no reference cell loses `reported`, and none has a real loss of `recommended` (V9's definition
of a real loss; excused ones are listed by name);
(b) V5's clause (b) on the measured cells;
(c) summed tier-2 time at most half of A's;
(d) front levels where D is more than 1% worse than A are no more numerous than those where A' is.

**V12, large and awkward circuits on fresh draws.** V4's 129 topologies under `modulus`, with new
noise seeds and new search seeds, arms A, A' and D, judged by V4's three clauses.

**Regression.** Full `pytest`, `mypy --strict`, `ruff`, `npm run check`, `npm run smoke`.

If V11 or V12 fails, the core change is reverted.

## 12. E5 results [measured, 2026-12-29]: V12 fails, the core change is reverted

| gate | result | detail |
|---|---|---|
| V10 | PASS | 8 of 8 topologies identical to `fit_d`; 24 of 24 other-weighting runs bit-identical to `fit()` |
| V11 | PASS | 20 cells: nothing lost, no recommendation changed on measured data, tier-2 time 0.29x, no front level worse |
| V12 | **FAIL** | >1% worse 7 (allowed 7), >2x worse 4 (allowed 5), **time 0.5018x (allowed 0.50)** |

No other heavy job ran during V11 or V12. The miss is 0.2 points and the ratio is noisy (bootstrap
95% over topologies: 0.27 to 0.90; median per-topology ratio 0.17), but the rule was "if V12 fails,
the core change is reverted", and re-running until it passes would not be a measurement. What the
time went on is also not noise: D's eight slowest topologies all contain an inductor.

**The quality miss matters more than the time.** On `srf3`, three parallel resonators in series, D
returns the *true topology* at cost 19.85 against 0.0132, from five restarts that agree with one
another, after 107 s against A's 9.8 s. Agreement is D's only trigger for spending more, so nothing
escalates and nothing warns. Three of D's four >2x losses are resonator circuits, and the fourth
(`LARGE2`) A' loses too. V12's clause (b) counts losses and passes this; it does not see that one
is a truth.

`src/` is back at the committed state. The implementation, with its tests, is kept as
`benchmarks/speedup/varpro_core.patch` (`git apply` on commit `11640da` restores it; `varpro_e5.py` needs it).
On the V11 cells it cut tier 1 + tier 2 from 11011 s to 8065 s (0.73x).

**This line is closed as it stands.** Reopening it needs a new idea for resonators, not another
restriction chosen after a failure: `modulus` only was already one of those.

### 12.1 A separate defect found on the way, fixed

An exact fit (SSR == 0, reachable on noise-free data) scores `-inf`, the best rank there is, and
`core/discover.py` treated any non-finite score as "could not be fitted". It did so in eight
places: the tier-2 refit, the genetic search's three tier-1 fits, the screening score, and the
three rules that choose its shortlist, order it, and rank its breeding pool. [measured] On noise-free `R1-C1-L1`
data the shipped code never listed the true circuit and recommended a larger one. All eight now
reject only NaN and `+inf`. On noisy data nothing moves: `ev5_fingerprint.py` is byte-identical
before and after on all three references, in `exhaustive` and in `evolve` mode.

## 13. E6 -- restarts that agree and are wrong, on resonators (registered 2026-12-29, before any run)

Section 12 closed arm D because five restarts agreed on a wrong basin. `fit()` rests on the same
premise, that agreement means the answer was found, and its own reseeded runs lost some of the same
circuits. The question is therefore about the *shipped* fitter: how often is agreement wrong, why,
and can the fit say so by itself? No core change follows from this section; a detector that clears
the bar is a proposal.

**Arena.** Every truth in `varpro_e1.truth_cases()`, its own topology given, 20 noise draws at 1%
(noise seed = search seed = 200-219), `fit()` at its defaults. Knowing the generating values gives
the cost at the truth, so a fit is **wrong** when its cost is over 2x that, with no best-of-many
estimate needed. **Agreed** means at least two of five restarts within 1% of the best.

**R1, how often.** Rate of *agreed and wrong*, per truth and for truths with and without an inductor.

**R2, why.** The hypothesis is that a resonance must be hit to within about its own width, so the
basin in `log(LC)` is about `1/Q` wide and global search rarely samples it. Test: from the true
values, shift one L by a factor, polish, and record the largest shift that returns to the truth.
The hypothesis holds if that width falls as Q rises across the resonant truths (Spearman rho <= -0.7).

**R3, can it be seen.** Scored on the same fits, positives being *agreed and wrong*:
(a) the runs test discovery already uses, at its shipped threshold; (b) reduced chi-squared against
`core/noise.py`'s estimate from the spectrum, over 4. A detector is worth proposing if it catches at
least 80% of positives and fires on at most 5% of correct fits. With fewer than 10 positives no
verdict is given.

### 13.1 E6 results [measured, 2026-12-29]: the shipped fitter does not have arm D's problem

380 fits, `benchmarks/speedup/agreement_e6.py`.

**R1. Agreement was wrong 7 times in 380, all on one circuit, and it is not a resonator.** On 18 of
the 19 truths no fit was wrong in 360, including all 80 on the parallel-tank circuits that broke
arm D. The exception is `LARGE2`, `R1-L1-p(CPE1,R2-Wo1)-p(R3,C1)`, already known here as a hard
landscape: 12 of 20 wrong, 7 of them agreed, only 9 of 100 restarts reaching the truth. Its wrong
fits cost about 2.4x to 3.6x the truth's, not orders of magnitude.
The margin is thin on two circuits: a single restart reaches the truth 51 times in 100 on `srf2`
and 41 on `srf2_close`, so five restarts are what protects them, and fewer would not.

**R2. The hypothesis holds**, Spearman rho -0.91 over ten tanks: at Q = 9 to 14 an inductance can be
off by 1.5x or more and the polish still returns; at Q above 120 it must be within 4 to 5% (the
first pass used 6% steps and could not resolve this; a finer scan of those two tanks did). It explains
the low per-restart rates above. It does not explain `LARGE2`.

**R3. No verdict**: 7 positives, 10 required. For the record, the runs test caught 6 of 7 with no
false alarm in 368 correct fits, and chi-squared against the noise estimate caught 7 of 7 with 5.7%
false alarms (over the 5% bar). Both were seen on one circuit only.

**Consequence.** Nothing to fix in the shipped fitter for resonators. Section 12's failure belongs
to arm D: its small first stage gives up exactly the search effort these circuits need.
