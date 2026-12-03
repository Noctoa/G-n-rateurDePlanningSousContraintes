"""Phase finale (#19) : tableau généré depuis les poules, contrainte d'ordre H11, saisie des
scores et propagation dans le tableau."""

from __future__ import annotations

import random
from typing import Any

import pytest
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

from planning.checker import validate
from planning.constraints.catalog import HardConstraintId as H
from planning.domain import (
    MatchResult,
    MatchStage,
    Schedule,
    Tournament,
    generate_matches,
    load_tournament,
)
from planning.domain.models import Match
from planning.explain import explain_match
from planning.planner import plan
from planning.solver import SolveStatus, to_schedule
from planning.solver.guided import solve_guided
from planning.solver.knockout_seed import seed_knockout
from planning.standings import bracket_order, pool_standings, results_view
from tests.test_api import client  # noqa: F401  (fixture)
from tests.test_diagnosis import _tournament
from tests.test_replan import DATASETS

EIGHT = [{"id": c, "name": f"Équipe {c}", "pool": "A" if c in "ABCD" else "B"} for c in "ABCDEFGH"]


def _two_pools(**extra: Any) -> Tournament:
    """2 poules de 4, demi-finales croisées et finale ; 6 créneaux d'1 h sur 2 jours."""
    knockout = extra.pop("knockout", {"qualifiers_per_pool": 2})
    return _tournament(teams=EIGHT, fields=3, slots=6, days=2, knockout=knockout, **extra)


def _with_results(t: Tournament, scores: dict[str, tuple[int, int]]) -> Tournament:
    results = [{"match_id": m, "home_score": h, "away_score": a} for m, (h, a) in scores.items()]
    return Tournament.model_validate({**t.model_dump(by_alias=True), "results": results})


def _pool_scores(t: Tournament, seed: int = 0) -> dict[str, tuple[int, int]]:
    rng = random.Random(seed)
    return {
        m.id: (rng.randint(0, 3), rng.randint(0, 3))
        for m in generate_matches(t)
        if m.stage is MatchStage.POOL
    }


def _ko(matches: list[Match]) -> dict[str, Match]:
    return {m.id: m for m in matches if m.stage is MatchStage.KNOCKOUT}


# --- Validation du tournoi ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("knockout", "message"),
    [
        ({"qualifiers_per_pool": 3}, "il en faut 2, 4, 8, 16"),
        ({"qualifiers_per_pool": 5}, "n'a pas assez d'équipes"),
        ({"qualifiers_per_pool": 1, "third_place": True}, "pas de petite finale"),
    ],
)
def test_impossible_bracket_is_rejected(knockout: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _two_pools(knockout=knockout)


def test_results_are_checked() -> None:
    t = _two_pools()
    with pytest.raises(ValueError, match="match inconnu 'M999'"):
        _with_results(t, {"M999": (1, 0)})
    with pytest.raises(ValueError, match="plusieurs scores"):
        Tournament.model_validate(
            {
                **t.model_dump(by_alias=True),
                "results": [{"match_id": "M001", "home_score": 1, "away_score": 0}] * 2,
            }
        )
    with pytest.raises(ValueError, match="n'a pas encore ses deux équipes"):
        _with_results(t, {"KO-SF1": (1, 0)})
    complete = _pool_scores(t)
    with pytest.raises(ValueError, match="ne peut pas finir sur un nul"):
        _with_results(t, {**complete, "KO-SF1": (2, 2)})


# --- Génération du tableau ---------------------------------------------------------------


def test_bracket_order_keeps_top_seeds_apart() -> None:
    assert bracket_order(2) == [1, 2]
    assert bracket_order(4) == [1, 4, 2, 3]
    assert bracket_order(8) == [1, 8, 4, 5, 2, 7, 3, 6]
    assert sorted(bracket_order(16)) == list(range(1, 17))


def test_semi_finals_cross_the_pools_and_depend_on_them() -> None:
    t = _two_pools(knockout={"qualifiers_per_pool": 2, "third_place": True})
    matches = generate_matches(t)
    ko = _ko(matches)
    assert list(ko) == ["KO-SF1", "KO-SF2", "KO-F", "KO-3P"]
    assert ko["KO-SF1"].sources == ("1er poule A", "2e poule B")
    assert ko["KO-SF2"].sources == ("1er poule B", "2e poule A")
    assert ko["KO-F"].sources == ("Vainqueur Demi-finale 1", "Vainqueur Demi-finale 2")
    assert ko["KO-3P"].sources == ("Perdant Demi-finale 1", "Perdant Demi-finale 2")
    pool_ids = sorted(m.id for m in matches if m.stage is MatchStage.POOL)
    assert ko["KO-SF1"].after == pool_ids  # une poule de chaque côté : toutes les poules
    assert ko["KO-F"].after == ["KO-SF1", "KO-SF2"]
    assert all(not m.resolved and m.known_teams == () for m in ko.values())
    assert ko["KO-F"].round == ko["KO-3P"].round == 2


def test_quarter_finals_only_wait_for_their_own_pools() -> None:
    teams = [{"id": f"T{i}", "name": f"T{i}", "pool": "ABCD"[i % 4]} for i in range(16)]
    t = _tournament(teams=teams, fields=4, slots=8, days=3, knockout={"qualifiers_per_pool": 2})
    matches = generate_matches(t)
    ko = _ko(matches)
    assert [k for k in ko if k.startswith("KO-QF")] == ["KO-QF1", "KO-QF2", "KO-QF3", "KO-QF4"]
    # Têtes de série 1A 1B 1C 1D 2A 2B 2C 2D : 1–8 = 1A–2D, 4–5 = 1D–2A…
    assert ko["KO-QF1"].sources == ("1er poule A", "2e poule D")
    assert ko["KO-QF2"].sources == ("1er poule D", "2e poule A")
    pools_of = {m.id: m.pool for m in matches}
    assert {pools_of[p] for p in ko["KO-QF1"].after} == {"A", "D"}
    assert ko["KO-SF1"].after == ["KO-QF1", "KO-QF2"]


def test_single_pool_final_between_first_and_second() -> None:
    t = _tournament("ABCD", knockout={"qualifiers_per_pool": 2})
    ko = _ko(generate_matches(t))
    assert list(ko) == ["KO-F"]
    assert ko["KO-F"].sources == ("1er", "2e") and ko["KO-F"].label == "Finale"


# --- Classements et propagation ----------------------------------------------------------


def test_standings_points_and_tie_breaks() -> None:
    t = _tournament("ABCD")
    matches = generate_matches(t)
    by_pair = {frozenset(m.teams): m for m in matches}

    def score(a: str, b: str, goals_a: int, goals_b: int) -> MatchResult:
        m = by_pair[frozenset((a, b))]
        home, away = (goals_a, goals_b) if m.home == a else (goals_b, goals_a)
        return MatchResult(match_id=m.id, home_score=home, away_score=away)

    results = {
        r.match_id: r
        for r in [
            score("A", "B", 1, 0),
            score("C", "D", 3, 0),
            score("A", "C", 0, 0),
            score("B", "D", 2, 2),
        ]
    }
    (standing,) = pool_standings(t, matches, results)
    assert not standing.complete and standing.played == 4 and standing.total == 6
    # A et C : 4 points ; C passe devant à la différence de buts (+3 contre +1).
    assert [r.team_id for r in standing.rows] == ["C", "A", "B", "D"]
    c = standing.rows[0]
    assert (c.points, c.won, c.drawn, c.goals_for, c.goal_difference) == (4, 1, 1, 3, 3)
    dumped = standing.model_dump()
    assert dumped["complete"] is False and dumped["rows"][0]["goal_difference"] == 3


def test_results_fill_the_bracket_round_by_round() -> None:
    t = _two_pools(knockout={"qualifiers_per_pool": 2, "third_place": True})
    scores = _pool_scores(t, seed=3)
    view = results_view(_with_results(t, scores))
    standings = {s.pool: [r.team_id for r in s.rows] for s in view.standings}
    ko = _ko(view.matches)
    assert all(s.complete for s in view.standings)
    assert ko["KO-SF1"].teams == (standings["A"][0], standings["B"][1])
    assert ko["KO-SF2"].teams == (standings["B"][0], standings["A"][1])
    assert not ko["KO-F"].resolved and view.champion is None

    view = results_view(_with_results(t, {**scores, "KO-SF1": (2, 1), "KO-SF2": (0, 3)}))
    ko = _ko(view.matches)
    sf1, sf2 = ko["KO-SF1"], ko["KO-SF2"]
    assert ko["KO-F"].teams == (sf1.home, sf2.away)
    assert ko["KO-3P"].teams == (sf1.away, sf2.home)

    final = _with_results(t, {**scores, "KO-SF1": (2, 1), "KO-SF2": (0, 3), "KO-F": (1, 4)})
    assert results_view(final).champion == sf2.away


def test_incomplete_pool_keeps_its_qualifiers_unknown() -> None:
    t = _two_pools()
    scores = _pool_scores(t)
    pool_a = {m.id for m in generate_matches(t) if m.pool == "A"}
    view = results_view(_with_results(t, {k: v for k, v in scores.items() if k in pool_a}))
    sf1 = _ko(view.matches)["KO-SF1"]
    assert sf1.known_teams == (view.standings[0].rows[0].team_id,)  # 1er A connu, 2e B non
    assert sf1.away.startswith("?")


def test_single_pool_without_knockout_has_a_champion_when_complete() -> None:
    t = _tournament("ABC")
    scores = {m.id: (1, 0) for m in generate_matches(t)}
    view = results_view(_with_results(t, scores))
    assert view.champion == view.standings[0].rows[0].team_id
    assert results_view(t).champion is None


# --- Contrainte H11 dans les solveurs ----------------------------------------------------


def _check_order(t: Tournament, assignment: dict[str, tuple[str, str]]) -> None:
    slots = {s.id: s for s in t.slots}
    rest = t.rules.min_rest_minutes
    for m in generate_matches(t):
        for before in m.after:
            first, then = slots[assignment[before][0]], slots[assignment[m.id][0]]
            assert (then.starts_at - first.ends_at).total_seconds() >= rest * 60


def test_dataset_with_finals_is_planned_in_order() -> None:
    t = load_tournament(DATASETS / "finals.json")
    report = plan(t, timeout_seconds=10, optimization_seconds=0.5)
    assert report.result is not None and report.result.assignment is not None
    schedule = to_schedule(report.result.assignment)
    assert validate(t, schedule, report.matches) == []
    _check_order(t, report.result.assignment)


def test_search_without_seed_respects_the_order() -> None:
    """La recherche générale (sans l'amorçage) place aussi la phase finale correctement."""
    t = _two_pools(rules={"min_rest_minutes": 60})
    matches = generate_matches(t)
    r = solve_guided(t, matches, 10, preferred={"inconnu": ("x", "y")})
    assert r.status is SolveStatus.SOLVED and r.assignment is not None
    assert validate(t, to_schedule(r.assignment), matches) == []
    _check_order(t, r.assignment)


def test_seed_gives_up_when_the_finals_cannot_fit() -> None:
    # 1 seul créneau : impossible d'y placer une demi-finale après les poules.
    t = _two_pools()
    tight = t.model_copy(update={"slots": t.slots[:1]})
    assert seed_knockout(tight, generate_matches(tight), 1) is None


def test_no_room_after_the_pools_is_proven_infeasible_with_a_suggestion() -> None:
    # 2 créneaux par jour : les poules (3 journées) ne laissent pas la place aux finales.
    t = _tournament(teams=EIGHT, fields=4, slots=2, days=2, knockout={"qualifiers_per_pool": 2})
    report = plan(t, timeout_seconds=10, conflict_budget_seconds=5)
    assert report.result is not None and report.result.status is SolveStatus.INFEASIBLE
    refs = {ref.id for c in report.diagnosis.conflicts for ref in c.constraints}
    assert H.PRECEDENCE in refs
    suggestions = [s for c in report.diagnosis.conflicts for s in c.suggestions]
    assert any("après les poules" in s for s in suggestions)
    labels = [r.label for c in report.diagnosis.conflicts for r in c.constraints]
    assert any("après la fin des poules A, B" in label for label in labels)


def test_replanning_keeps_played_matches_where_they_were() -> None:
    t = load_tournament(DATASETS / "finals.json")
    first = plan(t, timeout_seconds=10)
    assert first.result is not None and first.result.assignment is not None
    reference = to_schedule(first.result.assignment)
    played = _with_results(t, _pool_scores(t, seed=7))
    # Le terrain de la demi-finale 1 devient impraticable juste avant le match.
    old = first.result.assignment["KO-SF1"]
    changed = played.model_copy(
        update={
            "fields": [
                f.model_copy(update={"unavailable_slots": [old[0]]}) if f.id == old[1] else f
                for f in played.fields
            ]
        }
    )
    matches = generate_matches(changed)
    assert any(v.constraint is H.FIELD_UNAVAILABLE for v in validate(changed, reference, matches))
    again = plan(changed, timeout_seconds=10, reference=reference)
    assert again.result is not None and again.result.assignment is not None
    assert validate(changed, to_schedule(again.result.assignment), matches) == []
    before = {a.match_id: (a.slot_id, a.field_id) for a in reference.assignments}
    for r in changed.results:  # les matchs joués n'ont pas bougé
        assert again.result.assignment[r.match_id] == before[r.match_id]
    assert again.result.assignment["KO-SF1"] != old


def test_explain_gives_the_order_as_reason() -> None:
    t = load_tournament(DATASETS / "finals.json")
    report = plan(t, timeout_seconds=10)
    assert report.result is not None and report.result.assignment is not None
    schedule = to_schedule(report.result.assignment)
    e = explain_match(t, schedule, "KO-F", report.matches)
    assert e.forbidden_by.get(H.PRECEDENCE, 0) > 0
    reasons = [r.message for o in e.options for r in o.reasons if r.constraint is H.PRECEDENCE]
    assert any("doit attendre la fin de Demi-finale" in m for m in reasons)


def test_locks_designate_pool_matches_only() -> None:
    t = _two_pools(locked_matches=[{"teams": ["A", "B"], "slot_id": "D1S0"}])
    r = solve_guided(t, generate_matches(t), 10)
    assert r.assignment is not None
    ab = next(m for m in generate_matches(t) if set(m.teams) == {"A", "B"})
    assert r.assignment[ab.id][0] == "D1S0"


def test_cpsat_agrees_on_the_order() -> None:
    pytest.importorskip("ortools")
    from planning.cpsat import solve_cpsat

    t = _two_pools(rules={"min_rest_minutes": 60}, knockout={"qualifiers_per_pool": 2})
    matches = generate_matches(t)
    r = solve_cpsat(t, matches, 10, workers=2)
    assert r.status is SolveStatus.SOLVED and r.assignment is not None
    assert validate(t, to_schedule(r.assignment), matches) == []
    _check_order(t, r.assignment)
    played = _with_results(t, _pool_scores(t))
    reference = to_schedule(r.assignment)
    again = solve_cpsat(played, generate_matches(played), 10, reference=reference, workers=2)
    assert again.assignment is not None
    for res in played.results:
        assert again.assignment[res.match_id] == r.assignment[res.match_id]


@given(st.integers(0, 10_000), st.booleans())
@settings(max_examples=40, deadline=None)
def test_bracket_only_contains_qualified_teams(seed: int, third_place: bool) -> None:
    """Pour des scores quelconques, chaque équipe du tableau est bien qualifiée de sa poule,
    aucune n'y figure deux fois au même tour, et le champion a gagné la finale."""
    t = _two_pools(knockout={"qualifiers_per_pool": 2, "third_place": third_place})
    rng = random.Random(seed)
    scores = _pool_scores(t, seed)
    for round_ids in (["KO-SF1", "KO-SF2"], ["KO-F", *(["KO-3P"] if third_place else [])]):
        for match_id in round_ids:
            a, b = rng.randint(0, 3), rng.randint(0, 3)
            scores[match_id] = (a, b if a != b else b + 1)
    view = results_view(_with_results(t, scores))
    qualified = {r.team_id for s in view.standings for r in s.rows[:2]}
    ko = _ko(view.matches)
    assert all(m.resolved for m in ko.values())
    assert {t for k in ("KO-SF1", "KO-SF2") for t in ko[k].teams} == qualified
    final_teams = set(ko["KO-F"].teams)
    if third_place:
        assert final_teams.isdisjoint(ko["KO-3P"].teams)
    h, a = scores["KO-F"]
    assert view.champion == (ko["KO-F"].home if h > a else ko["KO-F"].away)


# --- API ---------------------------------------------------------------------------------


def test_api_results_endpoint(client: TestClient) -> None:  # noqa: F811
    t = _two_pools()
    body = _with_results(t, _pool_scores(t)).model_dump(mode="json", by_alias=True)
    r = client.post("/api/tournaments/results", json=body)
    assert r.status_code == 200
    data = r.json()
    assert [s["pool"] for s in data["standings"]] == ["A", "B"]
    assert all(s["complete"] for s in data["standings"])
    sf1 = next(m for m in data["matches"] if m["id"] == "KO-SF1")
    assert sf1["stage"] == "knockout" and not sf1["home"].startswith("?")
    assert sf1["sources"] == ["1er poule A", "2e poule B"] and sf1["after"]

    body["results"].append({"match_id": "KO-F", "home_score": 1, "away_score": 0})
    assert client.post("/api/tournaments/results", json=body).status_code == 422


def test_api_plans_a_tournament_with_finals(client: TestClient) -> None:  # noqa: F811
    from tests.test_api import _wait

    body = load_tournament(DATASETS / "finals.json").model_dump(mode="json", by_alias=True)
    job = client.post("/api/schedules", json={"tournament": body, "timeout_seconds": 10})
    done = _wait(client, job.json()["job_id"], 30)
    assert done["status"] == "solved"
    ko = [m for m in done["matches"] if m["stage"] == "knockout"]
    assert [m["label"] for m in ko] == ["Demi-finale 1", "Demi-finale 2", "Finale", "Petite finale"]
    placed = {a["match_id"] for a in done["schedule"]["assignments"]}
    assert {m["id"] for m in ko} <= placed


def test_empty_schedule_reference_is_harmless() -> None:
    t = _two_pools()
    r = solve_guided(t, generate_matches(t), 5, reference=Schedule())
    assert r.status is SolveStatus.SOLVED


def test_schedule_stays_valid_whatever_the_pool_results() -> None:
    """Régression : un qualifié ne doit pas dépasser 3 matchs par jour une fois connu. H6
    compte chaque tour final pour toutes ses candidates : le planning initial reste valide
    pour tous les résultats, et la re-planification avec tous les scores reste possible."""
    t = load_tournament(DATASETS / "finals.json")
    report = plan(t, timeout_seconds=10)
    assert report.result is not None and report.result.assignment is not None
    schedule = to_schedule(report.result.assignment)
    for seed in range(5):
        scores = _pool_scores(t, seed)
        played = _with_results(t, scores)
        assert validate(played, schedule, generate_matches(played)) == []
        ko = _ko(generate_matches(played))
        sf1, sf2 = ko["KO-SF1"], ko["KO-SF2"]
        final = _with_results(t, {**scores, sf1.id: (2, 0), sf2.id: (1, 3)})
        f_ko = _ko(generate_matches(final))
        everything = _with_results(
            final, {**scores, sf1.id: (2, 0), sf2.id: (1, 3), "KO-F": (1, 0), "KO-3P": (0, 1)}
        )
        assert f_ko["KO-F"].resolved
        assert validate(everything, schedule, generate_matches(everything)) == []
    again = plan(everything, timeout_seconds=10, reference=schedule)
    assert again.result is not None and again.result.status is SolveStatus.SOLVED


def test_h6_counts_one_match_per_round_for_each_candidate() -> None:
    """Pool A–D (4 équipes, 1 jour, 3 matchs max) + finale le même jour : chaque équipe
    peut jouer 3 matchs de poule + la finale, soit 4 > 3. Le checker le signale."""
    t = _tournament(
        "ABCD",
        fields=2,
        slots=6,
        knockout={"qualifiers_per_pool": 2},
        rules={"max_matches_per_team_per_day": 3},
    )
    matches = generate_matches(t)
    assert _ko(matches)["KO-F"].candidates == ["A", "B", "C", "D"]
    placement = {m.id: (f"D1S{i // 2}", f"F{i % 2 + 1}") for i, m in enumerate(matches)}
    placement["KO-F"] = ("D1S5", "F1")
    violations = validate(t, to_schedule(placement), matches)
    h6 = [v for v in violations if v.constraint is H.MAX_MATCHES_PER_DAY]
    assert h6 and "peut jouer 4 matchs" in h6[0].message and "s'il se qualifie" in h6[0].message
    # Insoluble sur un seul jour ; possible avec un 2e jour pour la finale.
    assert plan(t, timeout_seconds=5).result.status is SolveStatus.INFEASIBLE  # type: ignore[union-attr]
    two_days = _tournament(
        "ABCD",
        fields=2,
        slots=3,
        days=2,
        knockout={"qualifiers_per_pool": 2},
        rules={"max_matches_per_team_per_day": 3},
    )
    r = plan(two_days, timeout_seconds=5)
    assert r.result is not None and r.result.status is SolveStatus.SOLVED
