"""Traduction d'un tournoi en CSP, et d'une solution du CSP en planning."""

from __future__ import annotations

from planning.constraints.catalog import HardConstraintId as H
from planning.constraints.hard import (
    FieldCapacity,
    IncompatibleTeams,
    LockedPlacement,
    MaxMatchesPerDay,
    MinRest,
    Precedence,
    SlotQuotaMax,
    SlotQuotaMin,
    SlotsUnavailable,
    TeamOneMatchPerSlot,
)
from planning.domain.fixtures import generate_matches, locked_matches
from planning.domain.models import Assignment, Match, MatchStage, Schedule, Tournament
from planning.solver.backtracking import SolveResult, solve
from planning.solver.csp import Constraint, Problem, Value, Variable
from planning.standings import round_loads


def build_problem(
    tournament: Tournament, matches: list[Match], reference: Schedule | None = None
) -> Problem:
    """Variables = matchs, domaine = tous les (créneau, terrain), contraintes = H1…H11.

    `reference` (re-planification) : les matchs qui ont déjà un score restent à leur place
    dans ce planning (H10) : on ne déplace pas un match déjà joué.
    """
    slots = {s.id: s for s in tournament.slots}
    chronological = sorted(tournament.slots, key=lambda s: s.starts_at)
    all_values: list[Value] = [(s.id, f.id) for s in chronological for f in tournament.fields]

    variables: list[Variable] = [m.id for m in matches]
    by_team: dict[str, list[Variable]] = {t.id: [] for t in tournament.teams}
    for m in matches:
        # Phase finale : seules les équipes déjà connues portent des contraintes d'équipe.
        for team_id in m.known_teams:
            by_team[team_id].append(m.id)

    constraints: list[Constraint] = [FieldCapacity(variables, "un match par terrain et créneau")]
    knockout = {m.id for m in matches if m.stage is MatchStage.KNOCKOUT}
    loads = round_loads(matches)

    for team in tournament.teams:
        own = by_team[team.id]
        if len(own) > 1:
            constraints.append(TeamOneMatchPerSlot(own, f"équipe {team.id} : un match à la fois"))
        possible = [m.id for m in matches if team.id in m.possible_teams]
        if team.unavailable_slots and possible:
            constraints.append(
                SlotsUnavailable(
                    H.TEAM_UNAVAILABLE,
                    possible,
                    team.unavailable_slots,
                    f"équipe {team.id} indisponible",
                )
            )
        if tournament.rules.min_rest_minutes > 0 and len(own) > 1:
            constraints.append(
                MinRest(
                    own,
                    slots,
                    tournament.rules.min_rest_minutes,
                    f"équipe {team.id} : repos de {tournament.rules.min_rest_minutes} min",
                )
            )
        limit = tournament.rules.max_matches_per_team_per_day
        rounds = loads.get(team.id, [])
        pool_own = [v for v in own if v not in knockout]  # la phase finale compte par tour
        if limit is not None and len(pool_own) + len(rounds) > limit:
            constraints.append(
                MaxMatchesPerDay(
                    pool_own, slots, limit, f"équipe {team.id} : {limit} matchs/jour max", rounds
                )
            )

    for venue in tournament.fields:
        if venue.unavailable_slots:
            constraints.append(
                SlotsUnavailable(
                    H.FIELD_UNAVAILABLE,
                    variables,
                    venue.unavailable_slots,
                    f"terrain {venue.id} indisponible",
                    field_id=venue.id,
                )
            )

    for inc in tournament.incompatibilities:
        a, b = inc.teams
        # Phase finale : tout match où l'équipe peut encore jouer (H7 robuste).
        side_a = [m.id for m in matches if a in m.possible_teams]
        side_b = [m.id for m in matches if b in m.possible_teams]
        if side_a and side_b:
            constraints.append(
                IncompatibleTeams(side_a, side_b, f"{a} et {b} jamais en même temps")
            )

    for slot in tournament.slots:
        if slot.max_matches is not None and slot.max_matches < len(tournament.fields):
            constraints.append(
                SlotQuotaMax(
                    variables,
                    slot.id,
                    slot.max_matches,
                    f"{slot.id} : {slot.max_matches} matchs au plus",
                )
            )
        if slot.min_matches > 0:
            constraints.append(
                SlotQuotaMin(
                    variables,
                    slot.id,
                    slot.min_matches,
                    f"{slot.id} : au moins {slot.min_matches} matchs",
                )
            )

    by_id = {m.id: m for m in matches}
    locked = locked_matches(tournament, matches)
    for match_id, lock in locked.items():
        m = by_id[match_id]
        where = lock.slot_id + (f" / {lock.field_id}" if lock.field_id else "")
        constraints.append(
            LockedPlacement(
                match_id, lock.slot_id, lock.field_id, f"{m.home}–{m.away} verrouillé sur {where}"
            )
        )

    played = {r.match_id for r in tournament.results}
    for done in reference.assignments if reference else []:
        if done.match_id in played and done.match_id in by_id and done.match_id not in locked:
            constraints.append(
                LockedPlacement(
                    done.match_id,
                    done.slot_id,
                    done.field_id,
                    f"{done.match_id} déjà joué à {done.slot_id}",
                )
            )

    rest = tournament.rules.min_rest_minutes
    for m in matches:
        before = [by_id[b] for b in m.after if b in by_id]
        # Un même libellé pour tous les matchs de poule qui précèdent : le diagnostic parle
        # alors de « la fin des poules A, B », pas de chacun des matchs.
        pools = sorted({p.pool for p in before if p.stage is MatchStage.POOL and p.pool})
        end_of_pools = (
            f"la fin des poules {', '.join(pools)}"
            if len(pools) > 1
            else f"la fin de la poule {pools[0]}"
            if pools
            else "la fin des poules"
        )
        for prev in before:
            after_what = end_of_pools if prev.stage is MatchStage.POOL else prev.label or prev.id
            label = f"{m.label or m.id} après {after_what}"
            constraints.append(Precedence(prev.id, m.id, slots, rest, label))

    return Problem(
        variables=variables,
        domains={v: list(all_values) for v in variables},
        constraints=constraints,
    )


def to_schedule(assignment: dict[Variable, Value]) -> Schedule:
    return Schedule(
        assignments=[
            Assignment(match_id=m, slot_id=s, field_id=f)
            for m, (s, f) in sorted(assignment.items())
        ]
    )


def solve_tournament(
    tournament: Tournament, timeout_seconds: float | None = 10.0
) -> tuple[list[Match], SolveResult]:
    matches = generate_matches(tournament)
    return matches, solve(build_problem(tournament, matches), timeout_seconds)
