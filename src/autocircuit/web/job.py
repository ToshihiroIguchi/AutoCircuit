"""One in-progress topology search, driven a batch at a time from JavaScript.

:mod:`autocircuit.web.bridge` is stateless because a spectrum should not have to live in a
worker under a handle. A *search* is the exception, and it has to be: it is a generator that
holds the enumeration, the abandon thresholds and the shortlist quota between batches, and it
runs for minutes. So the state lives here, in the orchestrator worker, and the pool workers
that do the actual fitting stay stateless -- they are handed a topology and a spectrum and
answer with a number.

What this module deliberately does **not** contain is any decision. Which topologies exist,
where a level stops being affordable, what may then be claimed, which candidates earn a
full-budget refit, what each screen's early-abandon threshold is, and whether the search should
fall back to a genetic search at all, all come from :mod:`autocircuit.core.discover` -- from
:func:`~autocircuit.core.discover.enumerate_candidates`,
:func:`~autocircuit.core.discover.screen_plan`, :func:`~autocircuit.core.discover.refit_plan`,
:func:`~autocircuit.core.discover.evolve_plan` and
:func:`~autocircuit.core.discover.evolve_refit_plan`, the same generators the command line
drives. This is a fourth driver of them, not a second search -- and, since
:func:`~autocircuit.core.discover._is_underfitted` is the same function
:func:`~autocircuit.core.discover.discover`'s own ``mode="auto"`` calls, this search always runs
that same escalation (exhaustive, then a possible pool widening, then a possible genetic
fallback) rather than exhaustive search alone.

Two consequences are worth stating because they are what a stopped run reports from:

* **A screen that stopped part-way still covers whole element counts.** That is
  :meth:`~autocircuit.core.discover.Enumeration.coverage`, and it is the same arithmetic the
  CLI does when a ``time_limit`` cuts a run short.
* **A refit that stopped part-way does not.** The shortlist is not ordered by size, so what
  came back is a partial ranking, and :attr:`DiscoveryResult.refit_progress` is what makes the
  report say so instead of looking finished.
"""

from __future__ import annotations

import itertools
import math
import time
from collections.abc import Generator, Sequence
from typing import Any, cast

from autocircuit.core.circuit import Circuit, count_elements
from autocircuit.core.descriptors import PoolChoice, choose_pool
from autocircuit.core.discover import (
    DEFAULT_MAX_ELEMENTS,
    GROWTH_DEFAULT,
    GROWTH_REACH,
    REFINE_DEFAULT,
    WARM_ACCEPT_FACTOR,
    WORKER_CHUNK,
    Candidate,
    DiscoveryResult,
    Enumeration,
    EvolveBatch,
    EvolvePlanResult,
    ExcludedBatch,
    ExcludedEquivalents,
    RefitBatch,
    RefitOutcome,
    ScreenTask,
    _best_runs_z,
    _EvolveTask,
    _is_underfitted,
    _unique_best,
    enumerate_candidates,
    evolve_plan,
    evolve_refit_plan,
    excluded_plan,
    excluded_target,
    exhaustive_limit_for,
    growth_plan,
    pareto_front,
    refit_plan,
    screen_plan,
)
from autocircuit.core.elements import DEFAULT_POOL, REGISTRY
from autocircuit.core.enumerate import DEFAULT_DEGENERACY_BUDGET
from autocircuit.core.fit import Weighting
from autocircuit.core.spectrum import Spectrum
from autocircuit.core.stats import (
    CRITERIA,
    CRITERION_LABELS,
    DEFAULT_CRITERION,
    SCORE_CRITERIA,
    Criterion,
)
from autocircuit.core.wire import encode_float

#: Screens handed out per round trip. The same figure the desktop pool uses, because the batch
#: size is the one thing a driver chooses that touches the search at all: within a batch the
#: abandon threshold is one batch stale, which can waste time but cannot change a result. The
#: browser's progress bar does not need this smaller -- the driver fans a batch across its
#: workers task by task, so it counts finished tasks without asking Python anything.
SCREEN_CHUNK = WORKER_CHUNK

#: Excluded-equivalent screens handed out per round trip. Same reasoning as the refit chunk --
#: nothing here depends on an earlier batch either -- except that the pass is thousands of cheap
#: screens rather than dozens of expensive fits, so the batch is the screen's size.
EXCLUDED_CHUNK = WORKER_CHUNK

#: Refits handed out per round trip. Nothing here depends on an earlier batch, so this only
#: trades scheduling granularity against round trips -- and it is how often the partial Pareto
#: front can be redrawn. One batch would also leave workers idle at the tail, since refit times
#: vary by an order of magnitude across topologies.
REFIT_CHUNK = 8

_COUNTER = itertools.count(1)

#: The two plans as this module holds them: yielded work out, results in, the report's raw
#: material at the end.
type ScreenGenerator = Generator[list[ScreenTask], Sequence[float], list[tuple[float, str]]]
type RefitGenerator = Generator[RefitBatch, Sequence[RefitOutcome], list[Candidate]]
type ExcludedGenerator = Generator[ExcludedBatch, Sequence[float], ExcludedEquivalents]
#: One offspring's outcome: its polish, its search, either as a wire dict or None.
type EvolveOutcome = tuple[dict[str, Any] | None, dict[str, Any] | None]
#: A slot's outcome, or ``None`` if that slot's task has not completed yet (leave it assigned)
#: or was already empty (nothing to report). ``evolve_plan``'s own sliding-window protocol --
#: see its docstring -- treats both cases identically: do nothing, the slot stays as it is.
type EvolveGenerator = Generator[EvolveBatch, Sequence[EvolveOutcome | None], EvolvePlanResult]


class DiscoveryJob:
    """An exhaustive search, in the middle of being run by someone else.

    The caller alternates ``next_*`` and the matching ``submit_*`` until the stage is done.
    Nothing is fitted here; every task goes out to a worker and comes back as a number or a
    wire-format :class:`~autocircuit.core.fit.FitResult`.
    """

    def __init__(
        self,
        spectrum: Spectrum,
        *,
        pool: Sequence[str] | None = None,
        skeleton: str | None = None,
        exhaustive_limit: int | None = None,
        exhaustive_min: int = 1,
        max_candidates: int = 20_000,
        feasibility_filter: bool = True,
        feasibility_budget: int = DEFAULT_DEGENERACY_BUDGET,
        weighting: Weighting = "modulus",
        seed: int = 0,
        criterion: Criterion = DEFAULT_CRITERION,
        final_restarts: int = 5,
        n_refine: int | None = None,
        max_elements: int = DEFAULT_MAX_ELEMENTS,
        growth_width: int = GROWTH_DEFAULT,
        screen_chunk: int = SCREEN_CHUNK,
        refit_chunk: int = REFIT_CHUNK,
        # How many of the genetic fallback's own offspring may be genuinely in flight at once
        # -- `evolve_plan`'s sliding-window width (`docs/EVOLVE_COMPUTE_SKIP_PLAN.md` section
        # 3.1). Defaults to `REFIT_CHUNK`, the same worker-pool-width concept `refit_chunk`
        # already uses for this job's other per-topology parallel stage. Before this, the
        # fallback always dispatched exactly one offspring at a time regardless of how many
        # Web Workers the browser had -- every worker past the first sat idle for the whole
        # stage.
        evolve_chunk: int = REFIT_CHUNK,
        # The genetic fallback's own knobs, defaults matching `discover()`'s own signature
        # exactly -- this is that same default becoming reachable here, not a second one.
        generations: int = 30,
        population: int = 40,
        min_elements: int = 2,
        search_restarts: int = 1,
        search_popsize: int = 12,
        search_maxiter: int = 60,
        search_tol: float = 1e-5,
        warm_accept: float = WARM_ACCEPT_FACTOR,
    ) -> None:
        unknown = [code for code in pool or () if code not in REGISTRY]
        if unknown:
            raise ValueError(f"unknown element codes in pool: {', '.join(unknown)}")
        self.id = f"job-{next(_COUNTER)}"
        self.spectrum = spectrum
        # ``None`` means the spectrum chooses, and it has to travel this far as None rather
        # than being resolved by the caller: the moment a driver names a pool on the user's
        # behalf, the report can no longer say whether a pool was asserted or derived. This is
        # the browser's half of docs/POOL_FROM_SPECTRUM_PLAN.md; the CLI's ``--pool auto`` does
        # exactly the same thing by passing None down to ``discover``.
        self.derive_pool = pool is None
        self.pool = tuple(DEFAULT_POOL if pool is None else pool)
        self.pool_choice: PoolChoice | None = None
        self.base_complete_up_to: int | None = None
        self.weighting: Weighting = weighting
        self.seed = seed
        if criterion not in CRITERIA:
            known = ", ".join(CRITERIA)
            raise ValueError(f"unknown model-selection criterion {criterion!r}; known: {known}")
        self.criterion: Criterion = criterion
        self.final_restarts = final_restarts
        self.n_refine = REFINE_DEFAULT["exhaustive"] if n_refine is None else n_refine
        self.max_elements = max_elements
        self.frame = None if skeleton is None else Circuit.parse(skeleton)
        self.floor = max(1, exhaustive_min)
        # Kept because a widening re-enumerates, and it must re-enumerate under exactly the
        # constraints the first pass ran under -- only the pool may differ between the two.
        self.max_candidates = max_candidates
        self.feasibility_filter = feasibility_filter
        self.feasibility_budget = feasibility_budget
        self.limit = exhaustive_limit_for(
            None if self.frame is None else len(self.frame.leaves), exhaustive_limit
        )
        self.enumeration: Enumeration = enumerate_candidates(
            spectrum,
            pool=self.pool,
            skeleton=None if self.frame is None else self.frame.root,
            limit=self.limit,
            floor=self.floor,
            max_candidates=max_candidates,
            feasibility_filter=feasibility_filter,
            feasibility_budget=feasibility_budget,
        )
        self.started = time.perf_counter()
        self.stopped = False
        self.screen_chunk = max(1, screen_chunk)
        self.refit_chunk = max(1, refit_chunk)
        self.evolve_chunk = max(1, evolve_chunk)

        self._screen: ScreenGenerator = screen_plan(
            self.enumeration.texts, chunk=self.screen_chunk
        )
        self._screen_open = True
        # "Open" is about whether the generator can still be driven, which cancelling also
        # ends; "done" is about whether it ran out of work, which is what the report's claims
        # rest on. Collapsing the two is how a cancelled run comes to look finished.
        self._screen_done = False
        self._refit_done = False
        self._issued: list[str] | None = None
        self._costs: list[float] | None = None
        self._scored: list[tuple[float, str]] = []
        self._best: tuple[float, str] | None = None
        self._refit: RefitGenerator | None = None
        self._refit_open = False
        self._batch: RefitBatch | None = None
        self._issued_refits = 0
        self._outcomes: list[RefitOutcome] | None = None
        self._candidates: list[Candidate] = []
        self._shortlisted = 0
        # Set once the widening question has been *asked*, which is not the same as answered
        # yes: a run that asked and was told the base pool suffices is finished, and one that
        # has not asked yet is not.
        self._considered_widening = False
        self._base_candidates: list[Candidate] = []
        self._base_screened = 0
        # The growth stage, which follows the screen and reuses its plumbing because
        # `growth_plan` yields the same `ScreenTask` batches `screen_plan` does. Kept as a
        # separate generator rather than chained into `_screen`, so that `screened` and
        # `complete_up_to` keep describing the *enumeration* -- growth is not a completeness
        # claim (`DiscoveryResult.grown_to`).
        self.growth_width = max(0, growth_width)
        self._growth: ScreenGenerator | None = None
        self._growth_open = False
        self._grown: list[tuple[float, str]] = []
        self.grown_to: int | None = None
        # Growth's own counter, kept apart from `_scored` for the reporting reason `job.py`'s
        # docs already give `screened`/`coverage_level`: growth has no enumeration to size a
        # denominator against, so its progress can only ever be a bare, ever-rising count --
        # never a fraction of something growth does not know in advance.
        self._growth_screened = 0
        # How many topologies the *enumeration* screened, kept apart from `_scored` because
        # growth appends to that list and `complete_up_to` is derived from a count. Letting the
        # grown rows into that count would raise the completeness claim by exactly the amount
        # the growth stage is not allowed to claim -- the one-line version of the failure
        # `DiscoveryResult.grown_to` exists to prevent.
        self._enumerated: int | None = None

        # The genetic fallback -- the same escalation `discover(mode="auto")` makes past the
        # exhaustive stage, reachable here for the first time (`docs/WEB_UI_PLAN.md` section 7
        # is what this replaces: "there is no generator behind the genetic stage"). Skipped
        # under a skeleton for the same reason growth is: its mutation operator can delete an
        # asserted element, and a report mixing constrained and unconstrained candidates could
        # not state which space it had covered.
        self.generations = generations
        self.population = population
        self.min_elements = min_elements
        self.search_restarts = search_restarts
        self.search_popsize = search_popsize
        self.search_maxiter = search_maxiter
        self.search_tol = search_tol
        self.warm_accept = warm_accept
        # Asked once tier 2 has genuinely finished, in the same order `discover(mode="auto")`
        # asks it: after the widening question, never before, since a wider pool's own refit is
        # what the trigger has to read.
        self._evolve_checked = False
        self._evolve_finished = False
        self._evolve: EvolveGenerator | None = None
        self._evolve_open = False
        self._evolve_batch: EvolveBatch | None = None
        self._evolve_issued = 0
        self._evolve_outcomes: list[EvolveOutcome | None] | None = None
        self._evolve_generation = 0
        self._evolve_generations_run = 0
        self._evolve_cache_size = 0
        # What `self._candidates` held from the exhaustive (and possibly widened) stage, kept
        # apart because the genetic fallback's own tier 2 then replaces `self._refit`/
        # `self._candidates` for its own shortlist -- mirrors `_base_candidates` for the same
        # reason: `discover()` merges every stage's candidates rather than replacing them.
        self._pre_evolve_candidates: list[Candidate] = []
        # True once `self._refit` holds the genetic fallback's own tier 2 rather than the
        # exhaustive stage's, so a finished `self._refit` is read as the right kind of "done".
        self._refit_is_evolve = False

    # -- Tier 1 ------------------------------------------------------------------------------

    def next_screen(self) -> list[tuple[str, float]] | None:
        """The next batch of ``(circuit, abandon above)``, or None when the screen is done.

        Once the enumeration is exhausted this hands out the *growth* stage's batches instead,
        rather than making JavaScript learn a second phase: both stages are the same kind of
        work -- one cheap fit per topology, an early-abandon threshold, a cost back -- and the
        driver on the other side of the worker boundary should not have to know which one it is
        feeding. What differs between them is what may then be claimed, and that is decided
        here (:attr:`coverage_level`, :attr:`grown_to`), not there.
        """
        if self.stopped:
            return None
        if self._growth_open:
            return self.next_growth()
        if not self._screen_open:
            return None
        try:
            if self._issued is None:
                tasks = next(self._screen)
            elif self._costs is None:
                raise ValueError("the previous screening batch has not been submitted")
            else:
                costs, self._costs = self._costs, None
                tasks = self._screen.send(costs)
        except StopIteration as done:
            self._screen_open = False
            self._screen_done = True
            self._scored = list(done.value)
            self._enumerated = len(self._scored)
            return self._open_growth()
        self._issued = [task.text for task in tasks]
        return [(task.text, task.abandon_above) for task in tasks]

    def _open_growth(self) -> list[tuple[str, float]] | None:
        """Start the growth stage, or say the screen is over.

        Growth runs *between* the tiers, as it does in
        :func:`~autocircuit.core.discover._exhaustive`, because it needs the tier-1 ranking of a
        completed level -- and both stages then feed one shortlist under one per-size quota. It
        is skipped under a skeleton for the reason the genetic fallback is: a report that mixed
        "complete up to N containing the skeleton" with "grown from the best W of level N"
        could not state which space it had covered.
        """
        if self._growth is not None or self._growth_open:
            return None
        complete_up_to = self.coverage_level
        if (
            self.growth_width <= 0
            or self.frame is not None
            or complete_up_to is None
            or self.max_elements <= complete_up_to
            or GROWTH_REACH <= 0
        ):
            return None
        self._growth = growth_plan(
            self._scored,
            pool=self.pool,
            start_size=complete_up_to,
            # A reach past the completed level, never a walk to the absolute cap
            # (`discover.GROWTH_REACH`), so both front ends grow the same distance.
            max_elements=min(self.max_elements, complete_up_to + GROWTH_REACH),
            n_data=2 * self.spectrum.n,
            width=self.growth_width,
            criterion=self.criterion,
        )
        self._growth_open = True
        self._screen_open = True
        self._screen_done = False
        self._issued = None
        self._costs = None
        return self.next_growth()

    def next_growth(self) -> list[tuple[str, float]] | None:
        """The growth stage's next batch, issued through the screen's own plumbing."""
        if self.stopped or self._growth is None or not self._growth_open:
            return None
        try:
            if self._issued is None:
                tasks = next(self._growth)
            elif self._costs is None:
                raise ValueError("the previous screening batch has not been submitted")
            else:
                costs, self._costs = self._costs, None
                tasks = self._growth.send(costs)
        except StopIteration as done:
            self._growth_open = False
            self._screen_open = False
            self._screen_done = True
            self._grown = list(done.value)
            if self._grown:
                self._scored = list(self._scored) + self._grown
                self.grown_to = max(
                    count_elements(Circuit.parse(text).root) for _cost, text in self._grown
                )
            return None
        self._issued = [task.text for task in tasks]
        return [(task.text, task.abandon_above) for task in tasks]

    def submit_screen(self, costs: list[float]) -> None:
        """Hand back one cost per task in the batch just issued."""
        if self._issued is None:
            raise ValueError("no screening batch is outstanding")
        if self._costs is not None:
            raise ValueError("this screening batch has already been submitted")
        if len(costs) != len(self._issued):
            raise ValueError(f"{len(costs)} costs for {len(self._issued)} screening tasks")
        self._costs = [float(cost) for cost in costs]
        if self._growth_open:
            self._growth_screened += len(self._costs)
        for cost, text in zip(self._costs, self._issued, strict=True):
            # During growth the generator's own return value is what lands in `_scored`, so
            # appending here as well would double-count. `screened` stays the enumeration's
            # number for the same reason `complete_up_to` does.
            if not self._growth_open:
                self._scored.append((cost, text))
            if self._best is None or cost < self._best[0]:
                self._best = (cost, text)

    @property
    def screened(self) -> int:
        """Topologies screened so far, both stages included -- a progress number, not a claim."""
        return len(self._scored)

    @property
    def screened_enumerated(self) -> int:
        """Topologies screened *of the enumeration*, growth excluded -- the numerator that
        belongs with ``len(self.enumeration.texts)``, the "Screening candidates" denominator.

        The same count :attr:`coverage_level` reads, for the same reason: growth's own rows
        must not be counted against a total that never included them, or the numerator can
        exceed the denominator (`docs/DISCOVER_UX_PLAN.md`, third review round).
        """
        return len(self._scored) if self._enumerated is None else self._enumerated

    @property
    def grown_screened(self) -> int:
        """Topologies the growth stage has screened so far. No denominator exists for this --
        see :attr:`growing` and :meth:`_grow_all`'s ``on_progress`` call."""
        return self._growth_screened

    @property
    def growing(self) -> bool:
        """True while the growth stage is the one being driven through :meth:`next_screen`."""
        return self._growth_open

    @property
    def evolve_generation(self) -> int:
        """The genetic fallback's current generation, 0 before it starts."""
        return self._evolve_generation

    @property
    def coverage_level(self) -> int | None:
        """Largest element count the *enumeration* completed. Growth may not raise it.

        Derived from :attr:`screened_enumerated` rather than from ``len(self._scored)``,
        because the growth stage appends to that list: using the running total would raise the
        completeness claim by exactly the amount growth is not entitled to claim.
        """
        return self.enumeration.coverage(self.screened_enumerated)

    @property
    def best_screened(self) -> str | None:
        """Best-scoring topology so far, for the progress line and nothing else.

        A screening cost is not a publishable number -- only the tier-2 refit produces those --
        so this is the circuit text without its score, which is what ``--progress`` shows on
        the command line.
        """
        return None if self._best is None else self._best[1]

    # -- Tier 2 ------------------------------------------------------------------------------

    def next_refit(self) -> list[tuple[str, int, int]] | None:
        """The next batch of ``(circuit, restarts, seed)``, or None when the tier is done.

        Opening the plan is free -- it computes the shortlist and yields, without fitting
        anything -- which is why :meth:`report` can open it purely to learn how long the
        shortlist was for a run that never got to fit any of it.
        """
        if self.stopped:
            return None
        if self._refit is None:
            self._open_refit()
        if not self._refit_open or self._refit is None:
            # A tier that had nothing to do is a tier that ran out of work, so the next
            # question is due here too -- otherwise a search whose shortlist was empty would
            # report a pool (or a fallback) it never asked the data about.
            if self._refit_done:
                self._refit_stage_finished()
            return None
        if self._batch is None:
            if self._outcomes is None:
                raise ValueError("the previous refit batch has not been submitted")
            try:
                self._batch = self._refit.send(self._outcomes)
            except StopIteration as done:
                self._refit_open = False
                self._refit_done = True
                self._candidates = list(done.value)
                self._refit_stage_finished()
                return None
            self._outcomes = None
            self._absorb(self._batch)
        batch, self._batch = self._batch, None
        self._issued_refits = len(batch.tasks)
        return [(task.text, task.restarts, task.seed) for task in batch.tasks]

    def submit_refit(self, outcomes: list[RefitOutcome]) -> None:
        """Hand back one wire-format fit, or None, per task in the batch just issued."""
        if self._outcomes is not None:
            raise ValueError("this refit batch has already been submitted")
        if len(outcomes) != self._issued_refits:
            raise ValueError(f"{len(outcomes)} outcomes for {self._issued_refits} refit tasks")
        self._outcomes = list(outcomes)

    def _open_refit(self) -> None:
        """Start the tier-2 plan on whatever the screen produced, cut short or not.

        A screen that was stopped part-way leaves a shortlist of the topologies it reached,
        which is exactly what a time-limited run on the command line refits.
        """
        self._refit = refit_plan(
            self._scored,
            n_refine=self.n_refine,
            n_data=2 * self.spectrum.n,
            restarts=self.final_restarts,
            seed=self.seed,
            chunk=self.refit_chunk,
            criterion=self.criterion,
        )
        try:
            self._batch = next(self._refit)
        except StopIteration as done:
            self._refit_open = False
            self._refit_done = True
            self._candidates = list(done.value)
            return
        self._refit_open = True
        self._absorb(self._batch)

    def _absorb(self, batch: RefitBatch) -> None:
        """Take the candidates a batch reports as finished, and the shortlist's size."""
        self._candidates = list(batch.done)
        self._shortlisted = batch.total

    @property
    def refitted(self) -> int:
        return len(self._candidates)

    @property
    def shortlisted(self) -> int:
        return self._shortlisted

    @property
    def front(self) -> list[Candidate]:
        """The Pareto front of what has been refitted so far."""
        return pareto_front(self._candidates, self.criterion)

    # -- The genetic fallback ------------------------------------------------------------------

    @property
    def evolve_pending(self) -> bool:
        """True while the genetic fallback's own tier 1 is open, waiting to be driven through
        :meth:`next_evolve`/:meth:`submit_evolve` before its tier 2 can start.

        A driver reads this off :meth:`next_refit`'s response to tell "loop back to screening a
        wider pool" apart from "drive the fallback next" -- the two things ``more`` alone
        cannot distinguish, since both mean tier 2 is not the last word yet.
        """
        return self._evolve_open

    def next_evolve(self) -> list[_EvolveTask | None] | None:
        """The genetic fallback's current dispatch window, or None once its own tier 1 has
        finished -- successfully, or because :meth:`_consider_evolve` decided not to run it.

        The window is a fixed-length **sliding** one (:func:`~autocircuit.core.discover.
        evolve_plan`'s own protocol, see its docstring): a slot is ``None`` once there is
        nothing left to propose for it, otherwise it holds whatever task is currently assigned
        there -- unchanged since the last call if :meth:`submit_evolve` reported nothing new for
        it. ``self.evolve_chunk`` Web Workers can therefore genuinely run at once instead of the
        one this used to dispatch regardless of how many were available.

        Each task is already wire-safe as a plain tuple: :func:`~autocircuit.core.discover.
        evolve_plan` builds it from JSON scalars, a ``dict[str, float] | None`` and nothing
        else, the same as :class:`~autocircuit.core.discover.ScreenTask` is for the screen.
        """
        if self.stopped or not self._evolve_open or self._evolve is None:
            return None
        if self._evolve_batch is None:
            if self._evolve_outcomes is None:
                raise ValueError("the previous evolve batch has not been submitted")
            outcomes, self._evolve_outcomes = self._evolve_outcomes, None
            try:
                self._evolve_batch = self._evolve.send(outcomes)
            except StopIteration as done:
                self._finish_evolve_tier1(done.value)
                return None
            self._evolve_generation = self._evolve_batch.generation
        batch, self._evolve_batch = self._evolve_batch, None
        self._evolve_issued = len(batch.tasks)
        return list(batch.tasks)

    def submit_evolve(self, outcomes: list[EvolveOutcome | None]) -> None:
        """Hand back this window's outcomes, one slot per task :meth:`next_evolve` issued.

        A slot is ``None`` if it had no task to begin with (nothing to report) -- there is no
        "still pending" case here, since the browser dispatches and awaits every non-empty slot
        of a window together before calling this (``docs/EVOLVE_COMPUTE_SKIP_PLAN.md`` section
        3.1's own scope decision: functional correctness and full worker-pool use, not the
        CLI driver's finer-grained per-completion resubmission).
        """
        if len(outcomes) != self._evolve_issued:
            raise ValueError(f"{len(outcomes)} outcomes for {self._evolve_issued} evolve tasks")
        self._evolve_outcomes = list(outcomes)

    def _finish_evolve_tier1(self, result: EvolvePlanResult) -> None:
        """Tier 1 of the fallback is done; open tier 2 on its own shortlist.

        ``result.scored`` is deduplicated the same way :func:`_evolve` deduplicates it before
        building a shortlist -- :func:`~autocircuit.core.discover.evolve_refit_plan` expects
        that already done, not a second copy of the rule inside it.
        """
        self._evolve_open = False
        self._evolve_generations_run = result.generations_run
        self._evolve_cache_size = result.cache_size
        self._open_evolve_refit(_unique_best(result.scored, self.criterion))

    def _open_evolve_refit(self, alive: list[Candidate]) -> None:
        """Reopen tier 2 on the genetic fallback's own shortlist.

        Exactly as :meth:`_consider_widening` reopens tier 2 on a wider pool's enumeration:
        :meth:`next_refit`/:meth:`submit_refit` do not care which generator ``self._refit``
        holds, so this reuses them rather than duplicating a second tier-2 driving loop.
        ``self._candidates`` held the exhaustive (and possibly widened) stage's own refit until
        now; :meth:`_merged_candidates` is what keeps it rather than discarding it, the same
        way :attr:`_base_candidates` keeps the pre-widening pass.
        """
        self._refit_is_evolve = True
        self._pre_evolve_candidates = list(self._candidates)
        self._refit = evolve_refit_plan(
            alive,
            n_refine=self.n_refine,
            restarts=self.final_restarts,
            seed=self.seed,
            chunk=self.refit_chunk,
            criterion=self.criterion,
        )
        self._refit_done = False
        self._batch = None
        self._issued_refits = 0
        self._outcomes = None
        self._candidates = []
        self._shortlisted = 0
        try:
            self._batch = next(self._refit)
        except StopIteration as done:
            self._refit_open = False
            self._refit_done = True
            self._candidates = list(done.value)
            return
        self._refit_open = True
        self._absorb(self._batch)

    def _merged_candidates(self) -> list[Candidate]:
        """Every candidate fitted so far, in the same union ``discover(mode="auto")`` builds
        at its own two merge points: a wider pool's own refit (if one ran), the genetic
        fallback's own refit (if it ran), and whichever tier-2 pass ``self._candidates`` holds
        right now -- each contributing the better fit where their spaces overlap.
        """
        if not self._base_candidates and not self._pre_evolve_candidates:
            return self._candidates
        return _unique_best(
            self._base_candidates + self._pre_evolve_candidates + self._candidates,
            self.criterion,
        )

    def _consider_evolve(self) -> None:
        """Ask whether the genetic fallback should run.

        Literally ``discover(mode="auto")``'s own trigger at its own escalation point
        (:func:`~autocircuit.core.discover._is_underfitted`, no skeleton, room left under
        ``max_elements``) -- not a re-implementation of it, so this is that same default
        becoming reachable here rather than a second opinion about when to use it. The seeds
        are the current best five candidates, exactly as ``discover()`` warm-starts the
        fallback's initial population from what the exhaustive stage already found.
        """
        if self._evolve_checked:
            return
        self._evolve_checked = True
        complete_up_to = self.coverage_level
        candidates = self._merged_candidates()
        if (
            self.frame is not None
            or not _is_underfitted(candidates)
            or self.max_elements <= (complete_up_to or 0)
        ):
            self._evolve_finished = True
            return
        self._evolve = evolve_plan(
            pool=self.pool,
            generations=self.generations,
            population=self.population,
            max_elements=self.max_elements,
            min_elements=max((complete_up_to or 0) + 1, self.min_elements),
            seed=self.seed,
            search_restarts=self.search_restarts,
            search_popsize=self.search_popsize,
            search_maxiter=self.search_maxiter,
            search_tol=self.search_tol,
            seeds=[c.circuit.to_string() for c in candidates[:5]],
            warm_accept=self.warm_accept,
            criterion=self.criterion,
            # `evolve_chunk` offspring genuinely in flight at once, refilled as each completes
            # -- the same sliding-window protocol `_evolve`'s own parallel driver uses
            # (`docs/EVOLVE_COMPUTE_SKIP_PLAN.md` section 3.1), sized to this job's worker pool
            # rather than to one at a time regardless of how many workers the browser has.
            item_chunk=self.evolve_chunk,
        )
        try:
            self._evolve_batch = next(self._evolve)
        except StopIteration as done:
            self._finish_evolve_tier1(done.value)
            return
        self._evolve_open = True
        self._evolve_generation = self._evolve_batch.generation

    def _refit_stage_finished(self) -> None:
        """Called whenever ``self._refit`` has just run out of work, whichever generator it
        holds.

        The exhaustive stage's tier 2 finishing raises the widen-then-evolve question
        (:meth:`_consider_next_stage`); the genetic fallback's own tier 2 finishing needs no
        further question -- it *is* the answer to that question, the same way
        ``discover(mode="auto")`` returns straight from ``_evolve``'s own result once it
        completes.
        """
        if self._refit_is_evolve:
            self._evolve_finished = True
        else:
            self._consider_next_stage()

    def _consider_next_stage(self) -> None:
        """After the exhaustive stage's tier 2 finishes, ask in order: does the pool need
        widening, then does the fit need the genetic fallback -- the same two questions
        ``discover(mode="auto")`` asks at its own two escalation points, in the same order and
        for the same reason :meth:`_consider_widening` gives: the pool axis is cheap and
        reliable, so it is tried first, and the fallback only runs once the data has been
        given every element it might be missing.
        """
        self._consider_widening()
        if self._refit_done and (self._considered_widening or not self.derive_pool):
            self._consider_evolve()

    # -- Finishing ---------------------------------------------------------------------------

    def cancel(self) -> None:
        """Stop the search here and release the generators holding its state.

        The tasks already dispatched are the caller's problem -- a Web Worker in the middle of
        a differential evolution stops when it is terminated and not before -- but nothing
        further is handed out, and :meth:`report` describes what was actually reached.
        """
        self.stopped = True
        if self._screen_open:
            self._screen.close()
            self._screen_open = False
        if self._evolve_open and self._evolve is not None:
            self._evolve.close()
            self._evolve_open = False
        if self._refit_open and self._refit is not None:
            self._refit.close()
            self._refit_open = False

    # -- The pool the spectrum chose ---------------------------------------------------------

    def _consider_widening(self) -> None:
        """Ask the completed search whether its own vocabulary was too small, and re-run if so.

        The browser's half of docs/POOL_FROM_SPECTRUM_PLAN.md §5, and the same two-stage shape
        :func:`~autocircuit.core.discover.discover` runs: screen and refit the default pool,
        then ask :func:`~autocircuit.core.descriptors.choose_pool` whether *that pool's own
        completed fit* still leaves a systematic residual, and only then widen. The evidence has
        to come from a finished fit, which is why this cannot be asked before the search and why
        the browser could not simply pass a wider pool: widening costs a completeness level, and
        a level is not spent on a suspicion.

        What it must not do is decide anything the core does not. `choose_pool` chooses; this
        re-opens both tiers on the answer and keeps the first pass's candidates, exactly as
        `discover` merges them -- they were fitted against the same data at the same budget and
        every one of them is in the wider pool's space too, so dropping them would lose the
        sizes the wider enumeration can no longer afford. That is what `base_complete_up_to`
        records and what the coverage sentence then says out loud.
        """
        if self._considered_widening or not self.derive_pool:
            return
        self._considered_widening = True
        self.pool_choice = choose_pool(
            self.spectrum, residual_runs_z=_best_runs_z(self._candidates), base=self.pool
        )
        if not self.pool_choice.added:
            return

        self.base_complete_up_to = self.coverage_level
        self._base_candidates = list(self._candidates)
        self._base_screened = len(self._scored)
        self.pool = self.pool_choice.pool
        self.enumeration = enumerate_candidates(
            self.spectrum,
            pool=self.pool,
            skeleton=None if self.frame is None else self.frame.root,
            limit=self.limit,
            floor=self.floor,
            max_candidates=self.max_candidates,
            feasibility_filter=self.feasibility_filter,
            feasibility_budget=self.feasibility_budget,
        )
        self._screen = screen_plan(self.enumeration.texts, chunk=self.screen_chunk)
        self._screen_open = True
        self._screen_done = False
        self._issued = None
        self._costs = None
        self._scored = []
        # The widened pass re-enumerates, so its growth stage has to start again from the level
        # *that* pass completes; carrying the first pass's growth over would grow from a
        # ranking of a different space.
        self._growth = None
        self._growth_open = False
        self._grown = []
        self.grown_to = None
        self._growth_screened = 0
        self._enumerated = None
        self._best = None
        self._refit = None
        self._refit_open = False
        self._refit_done = False
        self._batch = None
        self._issued_refits = 0
        self._outcomes = None
        self._candidates = []
        self._shortlisted = 0

    @property
    def widened(self) -> bool:
        """True once a second pass over a wider pool is under way or done."""
        return bool(self._base_candidates)

    @property
    def finished(self) -> bool:
        """True once every stage ran out of work of its own accord -- the exhaustive screen,
        its tier 2, a possible pool widening, and a possible genetic fallback and its own
        tier 2.

        Not the same as "no longer running": cancelling also closes every open generator, and
        a report that could not tell the difference would present a stopped search as a
        finished one.
        """
        return (
            self._screen_done
            and self._refit_done
            and (self._considered_widening or not self.derive_pool)
            and self._evolve_finished
        )

    def candidate(self, text: str | None = None) -> Candidate:
        """One of this search's refitted topologies, by circuit text; the recommended one by
        default.

        The candidate rather than its wire form, because what the report screen asks of it --
        an export of its fitted values, or which excluded topologies reproduce its response --
        needs the fit itself. It stays in this worker for that reason.
        """
        result = self.report()
        if text is None:
            chosen = result.recommended
            if chosen is None:
                raise ValueError("this search fitted nothing, so it has no candidate to report")
            return chosen
        for found in result.candidates:
            if found.circuit.to_string() == text:
                return found
        raise ValueError(f"{text} is not one of the topologies this search fitted")

    def report(self) -> DiscoveryResult:
        """What the run is entitled to claim, whether it finished or was stopped.

        A stopped run is not a failed one: the coverage it reached is a real result, and the
        candidates it refitted are real fits. What it may not do is look complete, which is
        what :attr:`DiscoveryResult.refit_progress` prevents.
        """
        if self._refit is None:
            # Nothing was refitted, not even opened -- but the shortlist size is knowable
            # without fitting, and "0 of 37" is a far more useful thing to report than "0".
            self._open_refit()
        # After a widening, and after the genetic fallback, there are more than one pass's
        # worth of candidates and they are merged, not replaced -- see `_merged_candidates`.
        candidates = sorted(self._merged_candidates(), key=lambda c: c.score(self.criterion))
        return DiscoveryResult(
            candidates=candidates,
            pareto=pareto_front(candidates, self.criterion),
            n_evaluated=self._base_screened + len(self._scored) + self._evolve_cache_size,
            generations=self._evolve_generations_run,
            elapsed_s=time.perf_counter() - self.started,
            pool=self.pool,
            # This search always runs the same escalation `discover(mode="auto")` does --
            # widen the pool, then fall back to the genetic search -- whether or not either
            # one actually fires, so "auto" is the honest description regardless (mirrors
            # `discover()`'s own return, which reports the mode it was *asked* to run under,
            # not merely the stages that happened to trigger).
            mode="auto",
            complete_up_to=self.coverage_level,
            grown_to=self.grown_to,
            growth_width_used=self.growth_width if self.grown_to is not None else None,
            base_complete_up_to=self.base_complete_up_to,
            pool_choice=self.pool_choice,
            skeleton=None if self.frame is None else self.frame.to_string(),
            refit_progress=(
                None if self.finished else (len(candidates), self._shortlisted)
            ),
            criterion=self.criterion,
        )


class ExcludedJob:
    """The opt-in pass that says what the user's skeleton removed from consideration.

    Same arrangement as :class:`DiscoveryJob` and for the same reason: it is a generator that
    holds an enumeration and runs for minutes, so it lives in the orchestrator while the pool
    workers screen one topology at a time and hold nothing. Every decision is
    :func:`~autocircuit.core.discover.excluded_plan`'s.

    Two properties are what this class is for. The counts are known *before* any screening --
    the enumeration happens when the plan opens -- so the user can see that they are about to
    ask for 1,132 fits and decline. And a pass that is stopped part-way reports as one: the
    plan's own partial :class:`~autocircuit.core.discover.ExcludedEquivalents` is what
    :meth:`report` returns, so "none of them reproduces this model" is never claimed for
    topologies nobody looked at.
    """

    def __init__(
        self,
        search: DiscoveryJob,
        candidate: Candidate,
        *,
        chunk: int = EXCLUDED_CHUNK,
    ) -> None:
        if search.frame is None:
            raise ValueError(
                "this search had no skeleton, so nothing was excluded from it: an "
                "unconstrained exhaustive run already considered the topologies this pass "
                "would look for"
            )
        self.id = f"excluded-{next(_COUNTER)}"
        self.search = search.id
        self.spectrum = search.spectrum
        self.skeleton = search.frame.to_string()
        self.circuit = candidate.circuit.to_string()
        # The workers screen against the candidate's fitted response, not the measured data,
        # and that choice is the plan's (see excluded_target). This is the same object the
        # in-process driver passes its workers.
        self.target = excluded_target(candidate, search.spectrum)
        self.chunk = max(1, chunk)
        self.started = time.perf_counter()
        self.stopped = False
        self._plan: ExcludedGenerator = excluded_plan(
            candidate, self.skeleton, search.spectrum, pool=search.pool, chunk=self.chunk
        )
        self._batch: ExcludedBatch | None = None
        self._issued = 0
        self._costs: list[float] | None = None
        self._open = True
        self._final: ExcludedEquivalents | None = None
        self._so_far: ExcludedEquivalents | None = None
        self._advance()

    def _advance(self) -> None:
        """Pull the next batch out of the plan, or close it when there is none."""
        try:
            self._batch = (
                next(self._plan) if self._costs is None else self._plan.send(self._costs)
            )
        except StopIteration as done:
            self._batch = None
            self._open = False
            # A generator that was *closed* also stops here, with no value: that is a cancelled
            # pass, and it must keep the partial report rather than overwrite it with nothing.
            if done.value is not None:
                self._final = cast(ExcludedEquivalents, done.value)
                self._so_far = self._final
            return
        self._costs = None
        self._so_far = self._batch.so_far

    def next_batch(self) -> list[tuple[str, float]] | None:
        """The next batch of ``(circuit, abandon above)``, or None when the pass is done.

        The threshold is in the pair even though this pass never abandons, because the shape is
        the screen's shape: a driver hands these to the same worker operation the search does,
        and a driver that knew this pass was special would be a driver making a decision.
        """
        if self.stopped or not self._open or self._batch is None:
            return None
        if self._costs is not None:
            self._advance()
            if self._batch is None:
                return None
        self._issued = len(self._batch.tasks)
        return [(task.text, task.abandon_above) for task in self._batch.tasks]

    def submit(self, costs: list[float]) -> None:
        """Hand back one cost per task in the batch just issued."""
        if self._issued == 0:
            raise ValueError("no screening batch is outstanding")
        if len(costs) != self._issued:
            raise ValueError(f"{len(costs)} costs for {self._issued} screening tasks")
        self._costs = [float(cost) for cost in costs]
        self._issued = 0

    @property
    def screened(self) -> int:
        return 0 if self._so_far is None else self._so_far.screened

    @property
    def total(self) -> int:
        return 0 if self._so_far is None else self._so_far.excluded

    @property
    def finished(self) -> bool:
        """True once the plan ran out of work of its own accord -- not merely stopped."""
        return self._final is not None

    def cancel(self) -> None:
        self.stopped = True
        if self._open:
            self._plan.close()
            self._open = False

    def report(self) -> ExcludedEquivalents:
        """What the pass may claim: the finished answer, or the plan's own partial one.

        A stopped pass has absorbed the costs of every batch it submitted, so the partial
        report includes them -- what it excludes is the batch that was in flight when the pool
        was terminated, exactly as a cancelled search discards its in-flight refits.
        """
        if self._final is not None:
            return self._final
        if self._open and self._costs is not None:
            # Costs came back after the last batch was issued; folding them in is what makes
            # the report describe everything actually screened rather than everything the plan
            # has been asked about.
            self._advance()
        if self._so_far is None:  # pragma: no cover - the plan always yields or returns
            raise ValueError("the pass has not started")
        return self._so_far


_CURRENT: DiscoveryJob | None = None
_EXCLUDED: ExcludedJob | None = None


def install_excluded(job: ExcludedJob) -> ExcludedJob:
    """Make ``job`` the worker's excluded-equivalents pass, stopping any earlier one.

    A slot of its own rather than replacing the search: this pass is *about* a search that has
    already finished, and the report screen still needs that search alive to export from.
    """
    global _EXCLUDED
    if _EXCLUDED is not None and _EXCLUDED is not job:
        _EXCLUDED.cancel()
    _EXCLUDED = job
    return job


def current_excluded(job_id: str) -> ExcludedJob:
    """The running pass, if it is the one the caller thinks it is."""
    if _EXCLUDED is None:
        raise ValueError("no excluded-equivalents pass is running")
    if _EXCLUDED.id != job_id:
        raise ValueError(f"pass {job_id} is no longer running; {_EXCLUDED.id} is")
    return _EXCLUDED


def install(job: DiscoveryJob) -> DiscoveryJob:
    """Make ``job`` the worker's search, cancelling whatever it was running before.

    One at a time, because there is one screening pool and a second search would be competing
    with the first for it. Starting a new search is therefore how a user abandons the old one,
    and the old one is stopped rather than left holding its generators.
    """
    global _CURRENT
    if _CURRENT is not None and _CURRENT is not job:
        _CURRENT.cancel()
    _CURRENT = job
    return job


def current(job_id: str) -> DiscoveryJob:
    """The running search, if it is the one the caller thinks it is.

    A request naming a job that has been replaced is answered with an error rather than
    silently applied to the new one -- costs from a search the user abandoned would otherwise
    be fed into the plan of the search they started instead.
    """
    if _CURRENT is None:
        raise ValueError("no discovery job is running")
    if _CURRENT.id != job_id:
        raise ValueError(f"job {job_id} is no longer running; {_CURRENT.id} is")
    return _CURRENT


def candidate_row(
    candidate: Candidate, criterion: Criterion = DEFAULT_CRITERION
) -> dict[str, Any]:
    """One line of a results table: what it is, how well it fits, and what it cannot pin down.

    ``n_unresolved`` travels beside the scores rather than behind a details view because a
    lower score bought with a parameter the data cannot resolve is the trap this whole project
    is built to avoid presenting as a win.

    Every criterion is on the row, not only the chosen one: they cost nothing to carry, the
    front table can then re-label its column without another round trip, and ``score`` names
    which of them the ordering came from.
    """
    circuit = candidate.circuit
    statistics = candidate.result.statistics
    return {
        "circuit": circuit.to_string(),
        "canonical": circuit.canonical_form(),
        "n_elements": len(circuit.leaves),
        "n_params": circuit.n_params,
        "complexity": encode_float(candidate.complexity),
        "criterion": criterion,
        "score": encode_float(candidate.score(criterion)),
        **{name: encode_float(statistics.criterion_value(name)) for name in SCORE_CRITERIA},
        "p_waic": encode_float(statistics.p_waic),
        "chi2_reduced": encode_float(candidate.result.chi2_reduced),
        # The weighting-free companion to chi2_reduced, and the only number on this row a
        # reader can compare against a fit made on the Fit screen.
        "relative_error": encode_float(candidate.relative_error),
        "n_unresolved": candidate.n_unresolved,
        "unresolved": [
            name
            for name, bad in zip(circuit.param_names, candidate.unresolved, strict=True)
            if bad
        ],
    }


def levels_of(job: DiscoveryJob) -> list[dict[str, int]]:
    """How many topologies of each element count the *current* enumeration holds.

    Current rather than initial: a widened search enumerates a second, larger space, and a
    breakdown left over from the first one would describe work nobody is doing.
    """
    levels: list[dict[str, int]] = []
    previous = 0
    for n, end in job.enumeration.boundaries:
        levels.append({"n_elements": n, "candidates": end - previous})
        previous = end
    return levels


def plan_summary(job: DiscoveryJob) -> dict[str, Any]:
    """What the search is about to do, before a single topology is fitted.

    The per-level counts are here so the user can see the size of what they asked for -- a
    limit one higher can be forty times the work -- and lower the limit before waiting rather
    than after.
    """
    return {
        "job": job.id,
        "candidates": len(job.enumeration.texts),
        "levels": levels_of(job),
        "limit": job.limit,
        "floor": job.floor,
        "pool": list(job.pool),
        # Whether that pool is an assertion or a starting point. Under ``derive_pool`` the
        # search may widen it once its own fit says the data asks for an element it lacks, so
        # the plan the user is looking at is the *first* of up to two.
        "derive_pool": job.derive_pool,
        "skeleton": None if job.frame is None else job.frame.to_string(),
        # This search always runs `discover(mode="auto")`'s own escalation -- widen the pool,
        # then fall back to the genetic search -- whether or not either stage ends up firing.
        "mode": "auto",
        "screen_chunk": job.screen_chunk,
        "refit_chunk": job.refit_chunk,
        "evolve_chunk": job.evolve_chunk,
    }


def report_payload(job: DiscoveryJob) -> dict[str, Any]:
    """The finished (or stopped) search as JSON.

    ``completeness`` and ``summary`` are rendered verbatim by the browser rather than
    paraphrased, for the same reason the Lin-KK verdict is: the sentence that says what the
    search is allowed to claim is the part a second implementation would get subtly wrong.

    Three of these keys exist so that the report screen can show a class as a class rather than
    a ranking with a winner, and so that a constrained search says what its constraint cost.
    ``equivalence_classes`` carries **every** class, singletons included, because the grouping
    is the report's structure and not an annotation on it; the CLI's ``--json`` file keeps its
    own convention of listing only the ambiguous ones (:meth:`DiscoveryResult.to_dict`).
    """
    result = job.report()
    recommended = result.recommended
    return {
        # The report screen outlives the run that produced it and asks this worker for more
        # afterwards -- an export, or what the skeleton excluded -- so the report says which
        # search it is the report of.
        "job": job.id,
        "equivalence_classes": [
            [c.circuit.to_string() for c in group] for group in result.equivalence_classes()
        ],
        # What the user asserted and the data did not test, and where a skeleton sits in more
        # than one place. Both are null without a skeleton, which is not the same as empty:
        # empty means "asked, and nothing to report".
        "unsupported_assertion": (
            None
            if result.skeleton is None or recommended is None
            else list(result.unsupported_assertion(recommended))
        ),
        "skeleton_placements": (
            None
            if result.skeleton is None
            else {c.circuit.to_string(): result.placements_of(c) for c in result.pareto}
        ),
        "n_evaluated": result.n_evaluated,
        # Zero unless the genetic fallback ran, in which case it is how many of its generations
        # actually completed -- the browser's equivalent of the CLI's own `--json` field, absent
        # here until the fallback became reachable.
        "generations": result.generations,
        "complete_up_to": result.complete_up_to,
        # Sent beside `complete_up_to` and never merged into it: this is the largest size the
        # *growth* stage reached, and it licenses a much weaker sentence than completeness does.
        # `completeness` above already says which is which in prose; this is the structured form
        # so a caller can tell the two apart without parsing English.
        "grown_to": result.grown_to,
        # The pool the spectrum chose, or null when the caller named one. ``completeness``
        # above already carries its sentence -- this is the structured form, the same one the
        # CLI's --json file has, so the browser can show the widening as a fact rather than
        # only inside prose.
        "pool_choice": None if result.pool_choice is None else result.pool_choice.to_dict(),
        "base_complete_up_to": result.base_complete_up_to,
        "elapsed_s": encode_float(result.elapsed_s),
        "pool": list(result.pool),
        "mode": result.mode,
        "skeleton": result.skeleton,
        # What every reported row was refitted under. The Fit screen adopts these when a row is
        # handed to it, because the hand-off's promise -- that refitting there re-runs the same
        # global search and lands in the same place -- is only true while the settings match
        # (`docs/STARTUP_AND_EDITING_PLAN.md` section 1). They come from the job rather than
        # from the browser's copy of what it asked for, and `refit_restarts` has no copy there
        # at all: it is this module's own default.
        "weighting": job.weighting,
        "seed": job.seed,
        "refit_restarts": job.final_restarts,
        "refit_progress": (
            None if result.refit_progress is None else list(result.refit_progress)
        ),
        "stopped": job.stopped,
        "completeness": result.completeness(),
        "summary": result.summary(),
        "criterion": result.criterion,
        "criterion_label": CRITERION_LABELS[result.criterion],
        "score_label": result.score_label,
        # What the criterion picks, which is not what the report recommends -- the front table
        # marks both, because a reader shown only one of them will read it as the other.
        "by_criterion": (
            None if result.by_criterion is None else result.by_criterion.circuit.to_string()
        ),
        "candidates": [candidate_row(c, result.criterion) for c in result.candidates],
        "pareto": [candidate_row(c, result.criterion) for c in result.pareto],
        "recommended": (
            None if result.recommended is None else result.recommended.circuit.to_string()
        ),
        "unresolved_everywhere": result.unresolved_everywhere,
    }


def excluded_payload(job: ExcludedJob) -> dict[str, Any]:
    """The excluded-equivalents pass as JSON, finished or stopped.

    ``summary`` is the sentence the CLI prints, verbatim, and it is the whole point of the
    pass: which forms the data cannot distinguish were removed by a choice the *user* made.
    Whether it was stopped part-way is inside that sentence rather than beside it, so a reader
    cannot take the claim without the qualification.
    """
    report = job.report()
    return {
        "job": job.id,
        "search": job.search,
        "circuit": report.circuit,
        "skeleton": report.skeleton,
        "size": report.size,
        "kept": report.kept,
        "excluded": report.excluded,
        "screened": report.screened,
        "partial": report.partial,
        "equivalents": list(report.equivalents),
        "elapsed_s": encode_float(report.elapsed_s),
        "finished": job.finished,
        "stopped": job.stopped,
        "summary": report.summary(),
    }


def to_wire_cost(cost: float) -> float | None:
    """Infinity travels as null: JSON has no infinity and JavaScript rejects the Python token.

    A screening cost is one-sided -- there is no such thing as a negatively infinite one -- so
    null is unambiguous here, unlike in a fit's standard errors where both an infinity and a
    NaN are meaningful and travel as string sentinels instead (``core/wire.py``).
    """
    return None if math.isinf(cost) else float(cost)


def from_wire_cost(cost: float | None) -> float:
    """The other half of :func:`to_wire_cost`. Both directions are routine, not defensive:
    an abandon threshold of infinity means "nothing to compare against yet", and a cost of
    infinity means "this topology cannot be fitted at all", which is an answer."""
    return math.inf if cost is None else float(cost)


def cast_weighting(value: Any) -> Weighting:
    """A weighting from the wire, checked before it reaches the fitter."""
    if value not in ("modulus", "unit", "proportional"):
        raise ValueError(f"unknown weighting {value!r}")
    return cast(Weighting, value)


def cast_criterion(value: Any) -> Criterion:
    """A model-selection criterion from the wire, checked before it reaches the search."""
    if value not in CRITERIA:
        raise ValueError(f"unknown model-selection criterion {value!r}")
    return cast(Criterion, value)
