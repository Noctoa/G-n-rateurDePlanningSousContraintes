"""Amorçage d'un tournoi avec phase finale (#19) : la fin d'abord, les poules ensuite.

1. Les matchs de phase finale sont placés au plus tard, en remontant depuis la finale :
   chacun prend le dernier créneau libre qui laisse le repos minimum avant ses successeurs.
2. Les poules sont résolues seules (amorçage par journées compris) dans les créneaux qui
   finissent assez tôt avant le premier tour final.
3. Le planning assemblé est validé par le checker indépendant.

Comme `seed_rounds`, cette décomposition n'explore qu'une partie des plannings : son échec
ne prouve rien, la recherche générale prend alors le relais.
"""

from __future__ import annotations

from collections import Counter
from time import perf_counter

from planning.checker import validate
from planning.domain.models import Match, MatchStage, Slot, Tournament
from planning.solver.backtracking import SolveResult, SolveStats, SolveStatus, StopCallback
from planning.solver.csp import Value
from planning.solver.tournament import to_schedule


def _gap(first: Slot, then: Slot) -> float:
    return (then.starts_at - first.ends_at).total_seconds() / 60


def _place_knockout(tournament: Tournament, knockout: list[Match]) -> dict[str, Value] | None:
    rest = tournament.rules.min_rest_minutes
    slots = {s.id: s for s in tournament.slots}
    latest_first = sorted(tournament.slots, key=lambda s: s.starts_at, reverse=True)
    teams = {t.id: t for t in tournament.teams}
    placed: dict[str, Value] = {}
    used: Counter[str] = Counter()
    cells: set[Value] = set()
    for m in reversed(knockout):  # la finale (et la petite finale) d'abord
        successors = [slots[placed[k.id][0]] for k in knockout if m.id in k.after]
        busy = {  # équipes déjà connues : pas deux matchs en même temps ni sans repos
            placed[k.id][0]
            for k in knockout
            if k.id in placed and set(k.known_teams) & set(m.known_teams)
        }
        for s in latest_first:
            if any(_gap(s, nxt) < rest for nxt in successors):
                continue
            if any(s.id in teams[t].unavailable_slots for t in m.possible_teams):
                continue
            if any(
                s.id == b or not (_gap(s, slots[b]) >= rest or _gap(slots[b], s) >= rest)
                for b in busy
            ):
                continue
            if s.max_matches is not None and used[s.id] >= s.max_matches:
                continue
            field = next(
                (
                    f.id
                    for f in tournament.fields
                    if (s.id, f.id) not in cells and s.id not in f.unavailable_slots
                ),
                None,
            )
            if field is not None:
                placed[m.id] = (s.id, field)
                cells.add((s.id, field))
                used[s.id] += 1
                break
        else:
            return None
    return placed


def seed_knockout(
    tournament: Tournament,
    matches: list[Match],
    timeout_seconds: float,
    should_stop: StopCallback | None = None,
) -> SolveResult | None:
    from planning.solver.guided import solve_guided  # import circulaire sinon

    started = perf_counter()
    knockout = [m for m in matches if m.stage is MatchStage.KNOCKOUT]
    pool = [m for m in matches if m.stage is MatchStage.POOL]
    if not knockout:
        return None
    final_stage = _place_knockout(tournament, knockout)
    if final_stage is None:
        return None
    slots = {s.id: s for s in tournament.slots}
    pool_ids = {m.id for m in pool}
    first_round = [
        slots[final_stage[k.id][0]] for k in knockout if any(p in pool_ids for p in k.after)
    ]
    rest = tournament.rules.min_rest_minutes
    # Ces créneaux finissent avant le premier tour final : aucune case n'y est déjà prise.
    early = [s for s in tournament.slots if all(_gap(s, k) >= rest for k in first_round)]
    if not early:
        return None
    sub = tournament.model_copy(update={"slots": early, "knockout": None})
    budget = max(0.0, timeout_seconds - (perf_counter() - started))
    result = solve_guided(sub, pool, budget, should_stop)
    if result.status is not SolveStatus.SOLVED or result.assignment is None:
        return None
    assignment = {**result.assignment, **final_stage}
    if validate(tournament, to_schedule(assignment), matches):
        return None
    stats = SolveStats(nodes=result.stats.nodes + len(knockout), backtracks=result.stats.backtracks)
    stats.elapsed_seconds = perf_counter() - started
    return SolveResult(SolveStatus.SOLVED, assignment, stats)
