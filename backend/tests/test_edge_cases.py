"""Cas limites du solveur (#15) : 0 match, 1 terrain, tout indisponible, places = matchs.

Chaque cas passe par tous les points d'entrée : planner (production), solveur guidé,
moteur générique (chaque réglage), et l'oracle exhaustif quand la taille le permet.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest
from fastapi.testclient import TestClient

from planning.checker import validate
from planning.constraints.catalog import HardConstraintId as H
from planning.diagnosis import Feasibility, precheck
from planning.domain import Schedule, Tournament, generate_matches
from planning.main import create_app
from planning.planner import plan
from planning.solver import SolveStatus, build_problem, solve, to_schedule
from planning.solver.guided import solve_guided
from tests.strategies import brute_force
from tests.test_diagnosis import _ids, _tournament
from tests.test_properties import ENGINES


def _all_engines(tournament: Tournament) -> set[SolveStatus]:
    """Statuts rendus par le solveur guidé et chaque réglage du moteur générique."""
    matches = generate_matches(tournament)
    statuses = {solve_guided(tournament, matches, None).status}
    for options in ENGINES:
        result = solve(build_problem(tournament, matches), None, options=options)
        if result.assignment is not None:
            assert validate(tournament, to_schedule(result.assignment), matches) == []
        statuses.add(result.status)
    return statuses


def _solved(tournament: Tournament) -> Schedule:
    report = plan(tournament, timeout_seconds=None)
    assert report.diagnosis.feasibility is Feasibility.FEASIBLE
    assert report.result is not None and report.result.assignment is not None
    schedule = to_schedule(report.result.assignment)
    assert validate(tournament, schedule, report.matches) == []
    assert _all_engines(tournament) == {SolveStatus.SOLVED}
    return schedule


def _infeasible(tournament: Tournament) -> set[H]:
    report = plan(tournament, timeout_seconds=None)
    assert report.diagnosis.feasibility is Feasibility.INFEASIBLE
    assert report.diagnosis.conflicts
    return _ids(report.diagnosis.conflicts)


# --- 0 match --------------------------------------------------------------------------------


def test_no_match_to_place_is_trivially_solved_everywhere() -> None:
    """Un tournoi a au moins 2 équipes, donc au moins un match. « 0 match » arrive quand on
    replanifie un sous-ensemble vide : chaque moteur doit rendre un planning vide valide."""
    tournament = _tournament(teams="AB", fields=1, slots=1)
    assert solve_guided(tournament, [], None).status is SolveStatus.SOLVED
    for options in ENGINES:
        result = solve(build_problem(tournament, []), None, options=options)
        assert result.status is SolveStatus.SOLVED and result.assignment == {}
    assert validate(tournament, Schedule(), []) == []
    assert precheck(tournament, []) == []


def test_tournament_without_enough_teams_is_rejected_by_the_api() -> None:
    with TestClient(create_app(max_workers=1, database_path=":memory:")) as client:
        body = {
            "name": "seul",
            "teams": [{"id": "A", "name": "A"}],
            "fields": [{"id": "F", "name": "F"}],
            "slots": [{"id": "S", "day": "2026-12-01", "start": "09:00", "duration_minutes": 60}],
        }
        assert client.post("/api/schedules", json={"tournament": body}).status_code == 422


def test_single_match_tournament() -> None:
    schedule = _solved(_tournament(teams="AB", fields=1, slots=1))
    assert len(schedule.assignments) == 1


# --- 1 terrain ------------------------------------------------------------------------------


def test_single_field_holds_one_match_per_slot() -> None:
    schedule = _solved(_tournament(teams="ABCD", fields=1, slots=6))
    per_slot = Counter(a.slot_id for a in schedule.assignments)
    assert len(schedule.assignments) == 6 and set(per_slot.values()) == {1}


def test_single_field_with_one_slot_too_few_is_proven_impossible() -> None:
    assert H.FIELD_CAPACITY in _infeasible(_tournament(teams="ABCD", fields=1, slots=5))


def test_single_field_with_rest_needs_spaced_slots() -> None:
    """4 équipes sur 1 terrain, 1 h de repos : 6 créneaux horaires consécutifs suffisent-ils ?
    La réponse du planner doit coïncider avec l'oracle exhaustif."""
    tournament = _tournament(teams="ABCD", fields=1, slots=6, rules={"min_rest_minutes": 60})
    exists = brute_force(tournament, generate_matches(tournament)) is not None
    report = plan(tournament, timeout_seconds=None)
    assert (report.diagnosis.feasibility is Feasibility.FEASIBLE) is exists


# --- Tout indisponible ----------------------------------------------------------------------


def test_all_teams_unavailable_everywhere() -> None:
    slots = [f"D1S{i}" for i in range(4)]
    teams = [{"id": t, "name": t, "unavailable_slots": slots} for t in "ABCD"]
    assert H.TEAM_UNAVAILABLE in _infeasible(_tournament(teams=teams))


def test_all_fields_unavailable_everywhere() -> None:
    slots = [f"D1S{i}" for i in range(4)]
    fields = [{"id": f"F{i}", "name": f"F{i}", "unavailable_slots": slots} for i in range(2)]
    assert H.FIELD_UNAVAILABLE in _infeasible(_tournament(fields=fields))


def test_one_team_unavailable_everywhere_blocks_the_whole_tournament() -> None:
    slots = [f"D1S{i}" for i in range(4)]
    teams = [{"id": t, "name": t, "unavailable_slots": slots if t == "C" else []} for t in "ABCD"]
    assert H.TEAM_UNAVAILABLE in _infeasible(_tournament(teams=teams))


def test_every_slot_capped_at_zero() -> None:
    tournament = _tournament()
    capped = tournament.model_copy(
        update={"slots": [s.model_copy(update={"max_matches": 0}) for s in tournament.slots]}
    )
    assert H.SLOT_QUOTA_MAX in _infeasible(capped)


def test_all_but_one_place_unavailable_still_finds_the_only_schedule() -> None:
    """2 équipes, 3 créneaux × 2 terrains, une seule case libre : le match y est placé."""
    slots = [f"D1S{i}" for i in range(3)]
    fields = [
        {"id": "F1", "name": "F1", "unavailable_slots": slots},
        {"id": "F2", "name": "F2", "unavailable_slots": ["D1S0", "D1S2"]},
    ]
    [assignment] = _solved(_tournament(teams="AB", fields=fields, slots=3)).assignments
    assert (assignment.slot_id, assignment.field_id) == ("D1S1", "F2")


# --- Exactement autant de matchs que de places ---------------------------------------------


@pytest.mark.parametrize(
    ("teams", "fields", "slots"),
    [("ABCD", 2, 3), ("ABCDEF", 3, 5), ("ABCDEFGH", 4, 7), ("ABCDE", 1, 10)],
)
def test_exactly_as_many_places_as_matches_uses_every_place(
    teams: str, fields: int, slots: int
) -> None:
    tournament = _tournament(teams=teams, fields=fields, slots=slots)
    assert len(generate_matches(tournament)) == fields * slots
    schedule = _solved(tournament)
    used = {(a.slot_id, a.field_id) for a in schedule.assignments}
    assert len(used) == fields * slots


def test_exact_fit_with_an_odd_number_of_teams() -> None:
    """5 équipes : 10 matchs sur 5 créneaux × 2 terrains. Une équipe est exemptée à chaque
    créneau, et les 5 journées de la méthode du cercle remplissent exactement la grille."""
    schedule = _solved(_tournament(teams="ABCDE", fields=2, slots=5))
    assert len({(a.slot_id, a.field_id) for a in schedule.assignments}) == 10


def test_exact_fit_broken_by_a_single_unavailability() -> None:
    """Places = matchs et chaque créneau est complet : une seule case indisponible suffit à
    rendre le tournoi insoluble, et il faut le prouver (pas un timeout)."""
    fields: list[dict[str, Any]] = [
        {"id": "F1", "name": "F1", "unavailable_slots": ["D1S0"]},
        {"id": "F2", "name": "F2"},
    ]
    assert H.FIELD_CAPACITY in _infeasible(_tournament(teams="ABCD", fields=fields, slots=3))


def test_exact_fit_with_rest_on_consecutive_slots_is_proven_by_search() -> None:
    """Le « triangle » : 3 matchs, 3 créneaux consécutifs, 1 h de repos. La pré-vérification
    ne voit rien ; la recherche doit prouver l'impossibilité et le conflit minimal."""
    tournament = _tournament(teams="ABC", fields=1, slots=3, rules={"min_rest_minutes": 60})
    assert precheck(tournament, generate_matches(tournament)) == []
    assert _infeasible(tournament) == {H.MIN_REST}
    assert SolveStatus.SOLVED not in _all_engines(tournament)
