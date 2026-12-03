"""Explicabilité (#17) : chaque case alternative d'un match, autorisée ou interdite, et pourquoi."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from planning.checker import validate
from planning.constraints.catalog import HardConstraintId as H
from planning.domain import Assignment, Schedule, Tournament, generate_matches, load_tournament
from planning.explain import CellOption, MatchExplanation, explain_match
from planning.main import create_app
from planning.scoring import score
from tests.test_diagnosis import _tournament
from tests.test_persistence import wait_for_result
from tests.test_replan import DATASETS, _lock, _solve

# Matchs de `_tournament("ABC")` : M001 = C–B, M002 = A–C, M003 = B–A.
AB, AC, BC = "M003", "M002", "M001"


def _schedule(*placements: tuple[str, str, str]) -> Schedule:
    return Schedule(
        assignments=[Assignment(match_id=m, slot_id=s, field_id=f) for m, s, f in placements]
    )


BASE = _schedule((AB, "D1S0", "F1"), (AC, "D1S1", "F1"), (BC, "D1S2", "F1"))


def _cell(e: MatchExplanation, slot: str, field: str) -> CellOption:
    return next(o for o in e.options if (o.slot_id, o.field_id) == (slot, field))


def _moved(schedule: Schedule, match_id: str, option: CellOption) -> Schedule:
    """Le planning obtenu en appliquant l'option (déplacement ou échange)."""
    current = next(a for a in schedule.assignments if a.match_id == match_id)
    out = []
    for a in schedule.assignments:
        if a.match_id == match_id:
            a = Assignment(match_id=match_id, slot_id=option.slot_id, field_id=option.field_id)
        elif a.match_id == option.swap_with:
            a = Assignment(match_id=a.match_id, slot_id=current.slot_id, field_id=current.field_id)
        out.append(a)
    return Schedule(assignments=out)


def _assert_agrees_with_checker_and_score(
    tournament: Tournament, schedule: Schedule, match_id: str
) -> MatchExplanation:
    """L'explication ne doit jamais contredire le vérificateur indépendant ni le score."""
    matches = generate_matches(tournament)
    e = explain_match(tournament, schedule, match_id, matches)
    base = score(tournament, schedule, matches).total
    assert len(e.options) == len(tournament.slots) * len(tournament.fields)
    assert [o.status for o in e.options].count("current") == 1
    for o in e.options:
        if o.status == "current":
            continue
        candidate = _moved(schedule, match_id, o)
        violations = validate(tournament, candidate, matches)
        assert (o.status == "allowed") == (violations == []), (o, violations)
        if o.status == "allowed":
            assert o.score_delta == score(tournament, candidate, matches).total - base
            assert sum(d.delta for d in o.score_details) == o.score_delta
        else:
            assert o.reasons and o.score_delta is None
            # Une ligne lisible : des noms, pas d'identifiants de matchs.
            assert all(not re.search(r"\bM\d{3}\b", r.message) for r in o.reasons)
    assert e.allowed + e.forbidden + 1 == len(e.options)
    assert sum(e.forbidden_by.values()) == e.forbidden
    return e


# --- Raisons, une par contrainte ---------------------------------------------------------


def test_each_alternative_is_explained_in_one_line() -> None:
    t = _tournament(
        teams=[
            {"id": "A", "name": "Lions"},
            {"id": "B", "name": "Aigles", "unavailable_slots": ["D1S3"]},
            {"id": "C", "name": "Loups"},
        ],
        fields=[
            {"id": "F1", "name": "Terrain 1"},
            {"id": "F2", "name": "Terrain 2", "unavailable_slots": ["D1S0"]},
        ],
    )
    e = _assert_agrees_with_checker_and_score(t, BASE, AB)
    assert e.current == BASE.assignments[0]
    assert _cell(e, "D1S0", "F1").status == "current"

    closed = _cell(e, "D1S0", "F2")
    assert closed.status == "forbidden" and closed.reasons[0].constraint is H.FIELD_UNAVAILABLE
    assert closed.reasons[0].message == "Terrain 2 est fermé le mar. 09:00"

    busy = _cell(e, "D1S1", "F2")
    assert busy.reasons[0].constraint is H.TEAM_ONE_MATCH_PER_SLOT
    assert busy.reasons[0].message == "Lions joue déjà Lions – Loups à cet horaire"

    unavailable = _cell(e, "D1S3", "F1")
    assert unavailable.reasons[0].constraint is H.TEAM_UNAVAILABLE
    assert unavailable.reasons[0].message == "Aigles est indisponible le mar. 12:00"

    # Case occupée : les deux matchs échangent leurs places, ce qui est permis ici.
    swap = _cell(e, "D1S1", "F1")
    assert swap.status == "allowed" and swap.swap_with == AC
    assert e.forbidden_by == {
        H.TEAM_ONE_MATCH_PER_SLOT: 2,
        H.TEAM_UNAVAILABLE: 2,
        H.FIELD_UNAVAILABLE: 1,
    }


def test_rest_reasons_name_the_other_match_without_repeating_themselves() -> None:
    t = _tournament("ABCD", slots=6, rules={"min_rest_minutes": 60})
    matches = generate_matches(t)
    ids = {frozenset(m.teams): m.id for m in matches}
    label = {frozenset(m.teams): f"Équipe {m.home} – Équipe {m.away}" for m in matches}
    s = _schedule(
        (ids[frozenset("AB")], "D1S0", "F1"),
        (ids[frozenset("CD")], "D1S0", "F2"),
        (ids[frozenset("AC")], "D1S2", "F1"),
        (ids[frozenset("BD")], "D1S2", "F2"),
        (ids[frozenset("AD")], "D1S4", "F1"),
        (ids[frozenset("BC")], "D1S4", "F2"),
    )
    assert validate(t, s, matches) == []
    e = _assert_agrees_with_checker_and_score(t, s, ids[frozenset("AB")])
    rest = [r.message for r in _cell(e, "D1S1", "F1").reasons]
    assert (
        f"Équipe A n'aurait que 0 min de repos avec {label[frozenset('AC')]} (mar. 11:00), "
        "minimum 60 min" in rest
    ), rest
    # Échange avec B–D : A joue déjà A–C à 11:00. Cette ligne rend inutile
    # « 0 min de repos avec A–C » : une seule raison par paire.
    swap = _cell(e, "D1S2", "F2")
    assert swap.status == "forbidden" and swap.swap_with == ids[frozenset("BD")]
    lines = [r.message for r in swap.reasons]
    assert f"Équipe A joue déjà {label[frozenset('AC')]} à cet horaire" in lines
    assert not any(f"repos avec {label[frozenset('AC')]}" in m for m in lines), lines


def test_a_locked_match_explains_that_it_cannot_move() -> None:
    t = _lock(_tournament("ABC"), {"teams": ["A", "B"], "slot_id": "D1S0", "field_id": "F1"})
    e = _assert_agrees_with_checker_and_score(t, BASE, AB)
    assert e.allowed == 0 and "verrouillé" in e.summary
    assert all(
        o.reasons[0].constraint is H.LOCKED_MATCH for o in e.options if o.status == "forbidden"
    )


def test_summary_says_why_the_current_place_was_chosen() -> None:
    t = _tournament("ABC", weights={"S3": 10})  # S3 : éviter le dernier créneau
    worse = _schedule((AB, "D1S3", "F1"), (AC, "D1S1", "F1"), (BC, "D1S2", "F1"))
    e = explain_match(t, worse, AB)
    assert e.summary.startswith("Une meilleure place existe")
    best = min((o for o in e.options if o.status == "allowed"), key=lambda o: o.score_delta or 0)
    assert best.score_delta is not None and best.score_delta < 0
    assert any(d.id.value == "S3" and d.delta == -10 for d in best.score_details)

    # Suivre la suggestion fait baisser le score, jusqu'à une place sans meilleure option.
    schedule = worse
    for _ in range(10):
        e = explain_match(t, schedule, AB)
        if not e.summary.startswith("Une meilleure place existe"):
            break
        best = min(
            (o for o in e.options if o.status == "allowed"), key=lambda o: o.score_delta or 0
        )
        schedule = _moved(schedule, AB, best)
        assert score(t, schedule).total == e.score + (best.score_delta or 0) < e.score
    assert e.summary.startswith(("Meilleure place possible", "Place optimale")), e.summary


def test_unplaced_match_raises() -> None:
    with pytest.raises(KeyError):
        explain_match(_tournament("ABC"), BASE, "M999")


# --- Jeux de données : l'explication ne contredit jamais le checker ----------------------


@pytest.mark.parametrize("name", ["small", "medium"])
def test_explanations_agree_with_the_checker_on_datasets(name: str) -> None:
    t = load_tournament(DATASETS / f"{name}.json")
    s = _solve(t)
    for a in s.assignments[:: max(1, len(s.assignments) // 6)]:
        _assert_agrees_with_checker_and_score(t, s, a.match_id)


def test_explaining_a_large_match_is_fast() -> None:
    import time

    t = load_tournament(DATASETS / "large.json")
    s = _solve(t)
    started = time.perf_counter()
    e = explain_match(t, s, s.assignments[0].match_id)
    assert time.perf_counter() - started < 2
    assert e.allowed + e.forbidden + 1 == len(t.slots) * len(t.fields)


# --- API --------------------------------------------------------------------------------


def _solved(client: TestClient, tournament: Tournament) -> dict[str, Any]:
    created = client.post(
        "/api/schedules",
        json={"tournament": tournament.model_dump(mode="json", by_alias=True)},
    ).json()
    return wait_for_result(client, created["job_id"])


def test_api_explains_then_saves_a_manual_move(tmp_path: Path) -> None:
    t = load_tournament(DATASETS / "small.json")
    with TestClient(create_app(database_path=tmp_path / "db.sqlite")) as client:
        job = _solved(client, t)
        match_id = job["schedule"]["assignments"][0]["match_id"]
        body = {
            "tournament": t.model_dump(mode="json", by_alias=True),
            "schedule": job["schedule"],
            "match_id": match_id,
        }
        e = MatchExplanation.model_validate(client.post("/api/schedules/explain", json=body).json())
        assert e.match_id == match_id and e.score == job["score"]["total"]

        unknown = client.post("/api/schedules/explain", json={**body, "match_id": "M999"})
        assert unknown.status_code == 422

        schedule = Schedule.model_validate(job["schedule"])
        allowed = next(o for o in e.options if o.status == "allowed")
        moved = _moved(schedule, match_id, allowed)
        saved = client.put(
            f"/api/schedules/{job['job_id']}/schedule",
            json={"schedule": moved.model_dump(mode="json")},
        )
        assert saved.status_code == 200, saved.json()
        view = saved.json()
        assert view["manual_edits"] == 1 and view["violations"] == []
        assert view["score"]["total"] == e.score + (allowed.score_delta or 0)
        assert client.get(f"/api/schedules/{job['job_id']}").json()["schedule"] == view["schedule"]
        [history] = client.get(f"/api/tournaments/{job['tournament_id']}/schedules").json()
        assert history["manual_edits"] == 1 and history["score"] == view["score"]

        # Une case interdite est refusée, sans rien modifier.
        forbidden = next(o for o in e.options if o.status == "forbidden")
        rejected = client.put(
            f"/api/schedules/{job['job_id']}/schedule",
            json={"schedule": _moved(schedule, match_id, forbidden).model_dump(mode="json")},
        )
        assert rejected.status_code == 422 and rejected.json()["violations"]
        assert client.get(f"/api/schedules/{job['job_id']}").json()["manual_edits"] == 1

        missing = client.put("/api/schedules/nope/schedule", json={"schedule": job["schedule"]})
        assert missing.status_code == 404


def test_api_refuses_to_edit_a_job_without_schedule(tmp_path: Path) -> None:
    t = load_tournament(DATASETS / "unsolvable.json")
    with TestClient(create_app(database_path=tmp_path / "db.sqlite")) as client:
        job = _solved(client, t)
        assert job["schedule"] is None
        response = client.put(
            f"/api/schedules/{job['job_id']}/schedule", json={"schedule": {"assignments": []}}
        )
        assert response.status_code == 409
