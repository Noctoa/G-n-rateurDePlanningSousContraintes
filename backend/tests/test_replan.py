"""Re-planification (#16) : verrous (H10), indisponibilité imprévue, stabilité (S6), diff."""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from planning.checker import validate
from planning.constraints.catalog import HardConstraintId as H
from planning.constraints.catalog import SoftConstraintId as S
from planning.diagnosis import Feasibility, precheck
from planning.domain import (
    LockedMatch,
    Schedule,
    Tournament,
    generate_matches,
    load_tournament,
    locked_matches,
)
from planning.main import create_app
from planning.optimizer import AnnealingOptions, anneal
from planning.optimizer.annealing import MoveKind, _Annealer
from planning.planner import plan
from planning.replan import diff_schedules
from planning.scoring import score
from planning.solver import SolveStatus, to_schedule
from tests.test_diagnosis import _ids, _tournament
from tests.test_persistence import wait_for_result

DATASETS = Path(__file__).resolve().parents[2] / "datasets"


def _solve(tournament: Tournament, reference: Schedule | None = None, **kw: Any) -> Schedule:
    report = plan(tournament, timeout_seconds=20, reference=reference, **kw)
    assert report.diagnosis.feasibility is Feasibility.FEASIBLE, report.diagnosis
    assert report.result is not None and report.result.assignment is not None
    schedule = to_schedule(report.result.assignment)
    assert validate(tournament, schedule, report.matches) == []
    return schedule


def _lock(tournament: Tournament, *locks: dict[str, Any]) -> Tournament:
    return Tournament.model_validate(
        {**tournament.model_dump(by_alias=True), "locked_matches": list(locks)}
    )


def _close_field(tournament: Tournament, field_id: str, slot_id: str) -> Tournament:
    fields = [
        f.model_copy(update={"unavailable_slots": [*f.unavailable_slots, slot_id]})
        if f.id == field_id
        else f
        for f in tournament.fields
    ]
    return tournament.model_copy(update={"fields": fields})


@pytest.fixture(scope="module")
def medium() -> tuple[Tournament, Schedule]:
    tournament = load_tournament(DATASETS / "medium.json")
    return tournament, _solve(tournament)


# --- Verrous : modèle -------------------------------------------------------------------


def test_lock_designates_the_match_by_its_teams_in_any_order() -> None:
    t = _lock(_tournament(), {"teams": ["B", "A"], "slot_id": "D1S2"})
    matches = generate_matches(t)
    [(match_id, lock)] = locked_matches(t, matches).items()
    match = next(m for m in matches if m.id == match_id)
    assert set(match.teams) == {"A", "B"} and lock.field_id is None


@pytest.mark.parametrize(
    ("lock", "message"),
    [
        ({"teams": ["A", "Z"], "slot_id": "D1S0"}, "équipe inconnue 'Z'"),
        ({"teams": ["A", "A"], "slot_id": "D1S0"}, "contre elle-même"),
        ({"teams": ["A", "B"], "slot_id": "D9S9"}, "créneau inconnu"),
        ({"teams": ["A", "B"], "slot_id": "D1S0", "field_id": "F9"}, "terrain inconnu"),
        ({"teams": ["A", "B"], "slot_id": "D1S0", "leg": 2}, "pas de match retour"),
    ],
)
def test_invalid_locks_are_rejected_with_a_clear_message(
    lock: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        _lock(_tournament(), lock)


def test_lock_between_two_pools_is_rejected() -> None:
    teams = [{"id": t, "name": t, "pool": "P1" if t in "AB" else "P2"} for t in "ABCD"]
    with pytest.raises(ValidationError, match="même poule"):
        _lock(_tournament(teams=teams), {"teams": ["A", "C"], "slot_id": "D1S0"})


def test_same_match_or_same_cell_locked_twice_is_rejected() -> None:
    with pytest.raises(ValidationError, match="verrouillé plusieurs fois"):
        _lock(
            _tournament(),
            {"teams": ["A", "B"], "slot_id": "D1S0"},
            {"teams": ["B", "A"], "slot_id": "D1S1"},
        )
    with pytest.raises(ValidationError, match="déjà verrouillé sur cette case"):
        _lock(
            _tournament(),
            {"teams": ["A", "B"], "slot_id": "D1S0", "field_id": "F1"},
            {"teams": ["C", "D"], "slot_id": "D1S0", "field_id": "F1"},
        )


# --- Verrous : résolution et diagnostic -------------------------------------------------


def test_locked_match_is_placed_exactly_where_requested(
    medium: tuple[Tournament, Schedule],
) -> None:
    tournament, before = medium
    matches = generate_matches(tournament)
    target = matches[10]
    # Une case libre du planning actuel, jouable par les deux équipes.
    used = {(a.slot_id, a.field_id) for a in before.assignments}
    busy = {
        s
        for a in before.assignments
        for m in matches
        if m.id == a.match_id and set(m.teams) & set(target.teams)
        for s in [a.slot_id]
    }
    slot, field = next(
        (s.id, f.id)
        for s in tournament.slots
        for f in tournament.fields
        if (s.id, f.id) not in used
        and s.id not in busy
        and all(s.id not in tournament.team(t).unavailable_slots for t in target.teams)
        and s.id not in f.unavailable_slots
    )
    locked = _lock(
        tournament, {"teams": [target.away, target.home], "slot_id": slot, "field_id": field}
    )
    after = _solve(locked)
    placed = next(a for a in after.assignments if a.match_id == target.id)
    assert (placed.slot_id, placed.field_id) == (slot, field)


def test_lock_on_a_slot_only_leaves_the_field_free() -> None:
    t = _lock(_tournament(), {"teams": ["A", "B"], "slot_id": "D1S3"})
    schedule = _solve(t)
    [match_id] = locked_matches(t, generate_matches(t))
    assert next(a for a in schedule.assignments if a.match_id == match_id).slot_id == "D1S3"


def test_lock_on_an_unavailable_team_is_explained_before_search() -> None:
    teams = [
        {"id": t, "name": f"Équipe {t}", "unavailable_slots": ["D1S0"] if t == "A" else []}
        for t in "ABCD"
    ]
    t = _lock(_tournament(teams=teams), {"teams": ["A", "B"], "slot_id": "D1S0"})
    conflicts = precheck(t, generate_matches(t))
    assert {H.LOCKED_MATCH, H.TEAM_UNAVAILABLE} <= _ids(conflicts)
    assert "Équipe A est indisponible au créneau D1S0" in conflicts[0].explanation
    report = plan(t)
    assert report.diagnosis.feasibility is Feasibility.INFEASIBLE and report.result is None


@pytest.mark.parametrize(
    ("locks", "expected"),
    [
        (
            [{"teams": ["A", "B"], "slot_id": "D1S0"}, {"teams": ["A", "C"], "slot_id": "D1S0"}],
            H.TEAM_ONE_MATCH_PER_SLOT,
        ),
        (
            [
                {"teams": ["A", "B"], "slot_id": "D1S0", "field_id": "F1"},
                {"teams": ["C", "D"], "slot_id": "D1S0", "field_id": "F2"},
                {"teams": ["A", "C"], "slot_id": "D1S1", "field_id": "F1"},
            ],
            None,
        ),
    ],
)
def test_conflicting_locks_on_the_same_slot(
    locks: list[dict[str, Any]], expected: H | None
) -> None:
    t = _lock(_tournament(slots=4), *locks)
    conflicts = precheck(t, generate_matches(t))
    if expected is None:
        assert conflicts == []
        assert _solve(t)
    else:
        assert {H.LOCKED_MATCH, expected} <= _ids(conflicts)


def test_too_many_locks_on_a_slot_and_a_closed_field() -> None:
    fields: list[dict[str, Any]] = [
        {"id": "F1", "name": "F1"},
        {"id": "F2", "name": "F2", "unavailable_slots": ["D1S0"]},
    ]
    t = _lock(
        _tournament(fields=fields),
        {"teams": ["A", "B"], "slot_id": "D1S0"},
        {"teams": ["C", "D"], "slot_id": "D1S0"},
    )
    assert {H.LOCKED_MATCH, H.FIELD_CAPACITY} <= _ids(precheck(t, generate_matches(t)))
    closed = _lock(
        _tournament(fields=fields), {"teams": ["A", "B"], "slot_id": "D1S0", "field_id": "F2"}
    )
    assert {H.LOCKED_MATCH, H.FIELD_UNAVAILABLE} <= _ids(precheck(closed, generate_matches(closed)))


def test_lock_conflict_found_by_search_names_the_lock() -> None:
    """Le verrou ne contredit aucune indisponibilité (la pré-vérification passe), mais avec
    le repos (H5) il rend le tournoi impossible : la recherche le prouve et le conflit
    minimal cite le verrou."""
    t = _lock(
        _tournament(teams="ABC", fields=1, slots=3, rules={"min_rest_minutes": 60}),
        {"teams": ["A", "B"], "slot_id": "D1S1"},
    )
    assert precheck(t, generate_matches(t)) == []
    report = plan(t, timeout_seconds=None)
    assert report.result is not None and report.result.status is SolveStatus.INFEASIBLE
    assert report.diagnosis.minimal is True
    assert _ids(report.diagnosis.conflicts) == {H.LOCKED_MATCH, H.MIN_REST}


def test_annealing_never_moves_a_locked_match() -> None:
    tournament = load_tournament(DATASETS / "medium.json")
    matches = generate_matches(tournament)
    free = _solve(tournament)
    keep = next(a for a in free.assignments if a.match_id == matches[0].id)
    m = matches[0]
    locked = _lock(
        tournament,
        {"teams": [m.home, m.away], "slot_id": keep.slot_id, "field_id": keep.field_id},
    )
    assignment = {a.match_id: (a.slot_id, a.field_id) for a in free.assignments}
    result = anneal(locked, matches, assignment, AnnealingOptions(max_iterations=5000, seed=1))
    assert result.assignment[m.id] == (keep.slot_id, keep.field_id)
    assert m.id not in _Annealer(locked, matches, assignment).variables


# --- S6 : stabilité ---------------------------------------------------------------------


def test_stability_penalty_counts_slot_and_field_changes() -> None:
    t = _tournament(teams="ABCD", fields=2, slots=3)
    matches = generate_matches(t)
    before = _solve(t)
    a0, a1, *rest = before.assignments
    free_slot = next(s.id for s in t.slots if s.id not in {a0.slot_id} and s.id != a1.slot_id)
    other_field = "F2" if a1.field_id == "F1" else "F1"
    after = Schedule(
        assignments=[
            a0.model_copy(update={"slot_id": free_slot}),
            a1.model_copy(update={"field_id": other_field}),
            *rest,
        ]
    )
    report = score(t, after, matches, reference=before)
    s6 = next(c for c in report.constraints if c.id is S.STABILITY)
    assert s6.penalty == 2 + 1
    assert s6.cost == 5 * 3
    assert {d.subject for d in s6.details} == {a0.match_id, a1.match_id}
    assert (
        "change de créneau" in s6.details[0].message or "change de créneau" in s6.details[1].message
    )
    without = next(c for c in score(t, after, matches).constraints if c.id is S.STABILITY)
    assert without.penalty == 0


def test_locked_matches_do_not_count_as_changes() -> None:
    t = _tournament(teams="ABCD", fields=2, slots=3)
    matches = generate_matches(t)
    before = _solve(t)
    a0 = before.assignments[0]
    m = next(x for x in matches if x.id == a0.match_id)
    other = next(s.id for s in t.slots if s.id != a0.slot_id)
    locked = _lock(t, {"teams": [m.home, m.away], "slot_id": other})
    moved = Schedule(
        assignments=[a0.model_copy(update={"slot_id": other}), *before.assignments[1:]]
    )
    s6 = next(c for c in score(locked, moved, matches, before).constraints if c.id is S.STABILITY)
    assert s6.penalty == 0


@pytest.mark.parametrize("name", ["small", "medium"])
def test_incremental_cost_with_a_reference_matches_scoring(name: str) -> None:
    tournament = load_tournament(DATASETS / f"{name}.json")
    matches = generate_matches(tournament)
    reference = _solve(tournament)
    assignment = {a.match_id: (a.slot_id, a.field_id) for a in reference.assignments}
    ann = _Annealer(tournament, matches, assignment, reference)
    rng = random.Random(7)
    applied = 0
    for _ in range(2000):
        changes = ann.neighbour(rng.choice(list(MoveKind)), rng)
        if changes is None or not ann.feasible(changes):
            continue
        ann.apply(changes)
        applied += 1
        if applied % 40 == 0:
            expected = score(tournament, to_schedule(ann.assignment), matches, reference).total
            assert ann.cost.total == expected
    assert applied > 50


# --- Re-planification de bout en bout ---------------------------------------------------


@pytest.mark.parametrize("hit_index", [5, 20, 40])
def test_field_breakdown_moves_a_single_match(
    medium: tuple[Tournament, Schedule], hit_index: int
) -> None:
    """Un terrain tombe en panne sur un créneau occupé : avec le planning précédent comme
    référence, seul le match touché bouge ; sans référence, bien d'autres matchs bougent."""
    tournament, before = medium
    hit = before.assignments[hit_index]
    broken = _close_field(tournament, hit.field_id, hit.slot_id)
    matches = generate_matches(broken)

    after = _solve(broken, reference=before)
    changes = diff_schedules(before, after, matches)
    assert [c.match_id for c in changes.moved] == [hit.match_id]
    assert changes.unchanged == len(matches) - 1

    # Le recuit peut déplacer d'autres matchs, mais seulement si les préférences gagnées
    # valent plus que S6 : le score total (S6 compris) ne peut que baisser.
    options = AnnealingOptions(max_iterations=5_000, stagnation_iterations=None, seed=0)
    tuned = _solve(broken, reference=before, optimization_seconds=60, annealing=options)
    assert (
        score(broken, tuned, matches, before).total <= score(broken, after, matches, before).total
    )

    fresh = _solve(broken)
    assert len(diff_schedules(before, fresh, matches).moved) >= 5


def test_unchanged_tournament_regenerates_the_same_schedule(
    medium: tuple[Tournament, Schedule],
) -> None:
    tournament, before = medium
    after = _solve(tournament, reference=before)
    assert diff_schedules(before, after, generate_matches(tournament)).moved == []


def test_unforeseen_team_unavailability(medium: tuple[Tournament, Schedule]) -> None:
    tournament, before = medium
    matches = generate_matches(tournament)
    hit = before.assignments[0]
    match = next(m for m in matches if m.id == hit.match_id)
    teams = [
        t.model_copy(update={"unavailable_slots": [*t.unavailable_slots, hit.slot_id]})
        if t.id == match.home
        else t
        for t in tournament.teams
    ]
    changed = tournament.model_copy(update={"teams": teams})
    after = _solve(changed, reference=before)
    changes = diff_schedules(before, after, matches)
    assert hit.match_id in {c.match_id for c in changes.moved if c.kind == "slot"}
    assert len(changes.moved) <= 4


def test_diff_reports_added_and_removed_matches() -> None:
    t = _tournament(teams="ABC", fields=1, slots=3)
    matches = generate_matches(t)
    before = Schedule.model_validate(
        {"assignments": [{"match_id": "M999", "slot_id": "D1S0", "field_id": "F1"}]}
    )
    after = _solve(t)
    changes = diff_schedules(before, after, matches)
    assert changes.removed == ["M999"]
    assert {c.kind for c in changes.moved} == {"added"} and changes.unchanged == 0


def test_api_replans_from_a_reference_and_returns_the_diff(tmp_path: Path) -> None:
    tournament = load_tournament(DATASETS / "small.json")
    data = tournament.model_dump(mode="json", by_alias=True)
    with TestClient(create_app(database_path=tmp_path / "db.sqlite")) as client:
        first = client.post(
            "/api/schedules", json={"tournament": data, "optimization_seconds": 0}
        ).json()
        before = wait_for_result(client, first["job_id"])
        assert before["changes"] is None and before["reference_schedule"] is None
        hit = before["schedule"]["assignments"][0]
        match = next(m for m in before["matches"] if m["id"] == hit["match_id"])
        locked = {
            **data,
            "locked_matches": [
                {"teams": [match["home"], match["away"]], "slot_id": hit["slot_id"]}
            ],
        }
        broken = _close_field(Tournament.model_validate(locked), "T2", hit["slot_id"])
        second = client.post(
            "/api/schedules",
            json={
                "tournament": broken.model_dump(mode="json", by_alias=True),
                "tournament_id": first["tournament_id"],
                "reference_schedule": before["schedule"],
                "optimization_seconds": 0.3,
            },
        ).json()
        after = wait_for_result(client, second["job_id"])
        assert after["status"] == "solved" and after["violations"] == []
        assert after["reference_schedule"] == before["schedule"]
        changes = after["changes"]
        assert changes["unchanged"] + len(changes["moved"]) == len(after["matches"])
        placed = next(
            a for a in after["schedule"]["assignments"] if a["match_id"] == hit["match_id"]
        )
        assert placed["slot_id"] == hit["slot_id"]
        s6 = next(c for c in after["score"]["constraints"] if c["id"] == "S6")
        assert s6["weight"] == 5

        # L'historique garde la référence et le diff.
        [latest, _] = client.get(f"/api/tournaments/{first['tournament_id']}/schedules").json()
        assert latest["changes"] == changes

        scored = client.post(
            "/api/schedules/score",
            json={
                "tournament": broken.model_dump(mode="json", by_alias=True),
                "schedule": after["schedule"],
                "reference_schedule": before["schedule"],
            },
        ).json()
        assert scored["score"]["total"] == after["score"]["total"]


def test_locked_match_model_describe() -> None:
    lock = LockedMatch(teams=("A", "B"), leg=2, slot_id="S1", field_id="F1")
    assert lock.describe() == "A–B (retour) à S1 sur F1"
