"""Tests de propriété (#15) : le solveur ne ment jamais.

- « Planning trouvé » ⇒ le checker indépendant ne relève aucune violation.
- « Impossible » ⇒ l'oracle exhaustif (tests/strategies.py) confirme qu'il n'existe aucun
  planning valide.
- Sans limite de temps, le solveur ne répond jamais « je ne sais pas » : il trouve un
  planning dès qu'il en existe un.

Profils Hypothesis : voir tests/conftest.py (`HYPOTHESIS_PROFILE=ci` ou `thorough`).
"""

from __future__ import annotations

import random

from hypothesis import event, example, given, note, settings
from hypothesis import strategies as st

from planning.checker import validate
from planning.constraints.catalog import HardConstraintId as H
from planning.diagnosis import Feasibility, find_conflict, precheck
from planning.domain import Assignment, Schedule, Tournament, generate_matches
from planning.generator import GeneratorParams, generate_tournament
from planning.optimizer import AnnealingOptions, anneal
from planning.planner import plan
from planning.scoring import score
from planning.solver import Problem, SearchOptions, SolveStatus, build_problem, solve, to_schedule
from planning.solver.guided import solve_guided
from tests.conftest import MEDIUM_EXAMPLES
from tests.strategies import brute_force, generator_params, tiny_tournaments
from tests.test_diagnosis import _triangle
from tests.test_explain import _assert_agrees_with_checker_and_score

ENGINES = [
    SearchOptions(),
    SearchOptions(forward_checking=True),
    SearchOptions(mrv=True, degree=True, forward_checking=True),
    SearchOptions.full(),
]


def _describe(tournament: Tournament) -> None:
    note(tournament.model_dump_json(by_alias=True, exclude_none=True, indent=1))


# --- Petits tournois : comparaison avec l'oracle exhaustif --------------------------------


@given(tiny_tournaments() | tiny_tournaments(tight=True))
@example(_triangle())  # insoluble, invisible pour la pré-vérification : prouvé par la recherche
def test_planner_answer_matches_exhaustive_oracle(tournament: Tournament) -> None:
    _describe(tournament)
    matches = generate_matches(tournament)
    expected = brute_force(tournament, matches)

    report = plan(
        tournament,
        timeout_seconds=None,
        optimization_seconds=5,
        annealing=AnnealingOptions(max_iterations=300, seed=0),
    )
    if expected is not None:
        event("soluble")
    else:
        event("insoluble, " + ("pré-vérification" if report.result is None else "recherche"))
    if expected is None:
        assert report.diagnosis.feasibility is Feasibility.INFEASIBLE
        assert report.diagnosis.conflicts, "une impossibilité doit être expliquée"
        return
    assert report.diagnosis.feasibility is Feasibility.FEASIBLE
    assert report.result is not None and report.result.assignment is not None
    schedule = to_schedule(report.result.assignment)
    assert validate(tournament, schedule, matches) == []
    if report.optimization is not None:
        assert report.optimization.best_cost == score(tournament, schedule, matches).total
        assert report.optimization.best_cost <= report.optimization.initial_cost


@given(tiny_tournaments() | tiny_tournaments(tight=True), st.sampled_from(ENGINES))
def test_every_engine_configuration_matches_the_oracle(
    tournament: Tournament, options: SearchOptions
) -> None:
    _describe(tournament)
    matches = generate_matches(tournament)
    result = solve(build_problem(tournament, matches), None, options=options)
    exists = brute_force(tournament, matches) is not None
    assert result.status is (SolveStatus.SOLVED if exists else SolveStatus.INFEASIBLE)
    if result.assignment is not None:
        assert validate(tournament, to_schedule(result.assignment), matches) == []


@given(tiny_tournaments())
def test_precheck_only_rejects_truly_unsolvable_tournaments(tournament: Tournament) -> None:
    _describe(tournament)
    matches = generate_matches(tournament)
    if precheck(tournament, matches):
        assert brute_force(tournament, matches) is None


@given(tiny_tournaments(tight=True))
def test_minimal_conflict_is_really_minimal(tournament: Tournament) -> None:
    """Conflit annoncé minimal ⇒ insoluble tel quel, soluble dès qu'on retire une contrainte."""
    _describe(tournament)
    problem = build_problem(tournament, generate_matches(tournament))
    if solve(problem, None).status is not SolveStatus.INFEASIBLE or not problem.constraints:
        return
    core, minimal = find_conflict(problem, timeout_per_solve=5)
    assert core
    sub = Problem(problem.variables, problem.domains, core)
    assert solve(sub, None).status is SolveStatus.INFEASIBLE
    if minimal:
        for dropped in core:
            rest = [c for c in core if c is not dropped]
            relaxed = Problem(problem.variables, problem.domains, rest)
            assert solve(relaxed, None).status is SolveStatus.SOLVED


@given(tiny_tournaments(), st.randoms(use_true_random=False))
def test_replanning_from_a_still_valid_schedule_changes_nothing(
    tournament: Tournament, rng: random.Random
) -> None:
    """Re-planifier sans rien changer au tournoi rend exactement le planning de référence :
    le solveur essaie d'abord l'ancienne place de chaque match et ne doit pas en dévier."""
    _describe(tournament)
    matches = generate_matches(tournament)
    reference = brute_force(tournament, matches)
    if reference is None:
        return
    # Planning de référence quelconque (pas forcément celui que le solveur trouverait seul).
    shuffled = list(reference.assignments)
    rng.shuffle(shuffled)
    report = plan(tournament, timeout_seconds=None, reference=Schedule(assignments=shuffled))
    assert report.result is not None and report.result.assignment is not None
    assert to_schedule(report.result.assignment) == to_schedule(
        {a.match_id: (a.slot_id, a.field_id) for a in reference.assignments}
    )


@given(tiny_tournaments(), st.randoms(use_true_random=False))
def test_explanation_never_contradicts_the_checker(
    tournament: Tournament, rng: random.Random
) -> None:
    """« Pourquoi ce match est ici » : chaque case dite autorisée donne un planning valide au
    sens du checker, chaque case dite interdite un planning invalide, et le delta annoncé est
    exactement l'écart de score."""
    _describe(tournament)
    matches = generate_matches(tournament)
    schedule = brute_force(tournament, matches)
    if schedule is None or not schedule.assignments:
        return
    match_id = rng.choice(schedule.assignments).match_id
    _assert_agrees_with_checker_and_score(tournament, schedule, match_id)


# --- Tournois moyens (générateur des benchmarks) : pas d'oracle, mais le checker ----------


@given(generator_params())
@settings(max_examples=MEDIUM_EXAMPLES)
def test_guided_solver_never_returns_an_invalid_schedule(params: GeneratorParams) -> None:
    note(repr(params))
    tournament = generate_tournament(params)
    matches = generate_matches(tournament)
    result = solve_guided(tournament, matches, timeout_seconds=0.5)
    if result.status is SolveStatus.SOLVED:
        assert result.assignment is not None and len(result.assignment) == len(matches)
        assert validate(tournament, to_schedule(result.assignment), matches) == []
    else:
        assert result.assignment is None


@given(generator_params(), st.integers(0, 1000))
@settings(max_examples=MEDIUM_EXAMPLES)
def test_annealing_keeps_schedules_valid_and_never_worsens(
    params: GeneratorParams, seed: int
) -> None:
    note(repr(params))
    tournament = generate_tournament(params)
    matches = generate_matches(tournament)
    result = solve_guided(tournament, matches, timeout_seconds=0.5)
    if result.assignment is None:
        return
    initial = score(tournament, to_schedule(result.assignment), matches).total
    out = anneal(
        tournament, matches, result.assignment, AnnealingOptions(max_iterations=500, seed=seed)
    )
    schedule = to_schedule(out.assignment)
    assert validate(tournament, schedule, matches) == []
    assert out.initial_cost == initial
    assert out.best_cost == score(tournament, schedule, matches).total <= initial


# --- Le checker n'est pas complaisant ------------------------------------------------------


@given(tiny_tournaments(), st.randoms(use_true_random=False))
def test_checker_catches_a_corrupted_schedule(tournament: Tournament, rng: random.Random) -> None:
    """Sans cela, « le checker ne trouve rien » ne prouverait rien."""
    matches = generate_matches(tournament)
    found = brute_force(tournament, matches)
    if found is None:
        return
    assignments = list(found.assignments)
    corruption = rng.choice(["drop", "duplicate", "collide", "unavailable"])
    victim = rng.randrange(len(assignments))
    if corruption == "drop":
        del assignments[victim]
        expected: H | None = None
    elif corruption == "duplicate":
        assignments.append(assignments[victim])
        expected = None
    elif corruption == "collide" and len(assignments) > 1:
        other = assignments[(victim + 1) % len(assignments)]
        assignments[victim] = assignments[victim].model_copy(
            update={"slot_id": other.slot_id, "field_id": other.field_id}
        )
        expected = H.FIELD_CAPACITY
    else:
        match = next(m for m in matches if m.id == assignments[victim].match_id)
        team = tournament.team(match.home)
        if not team.unavailable_slots:
            return
        assignments[victim] = Assignment(
            match_id=match.id,
            slot_id=team.unavailable_slots[0],
            field_id=assignments[victim].field_id,
        )
        expected = H.TEAM_UNAVAILABLE
    violations = validate(tournament, Schedule(assignments=assignments), matches)
    assert any(v.constraint is expected for v in violations), violations
