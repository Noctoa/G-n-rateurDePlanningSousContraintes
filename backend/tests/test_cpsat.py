"""Référence CP-SAT (#18) : même problème, mêmes contraintes, même score que notre solveur."""

from __future__ import annotations

import random
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

pytest.importorskip("ortools", reason="groupe optionnel : uv sync --group cpsat")

from planning.benchmarks import Task, main, run_task
from planning.checker import validate
from planning.cpsat import available, solve_cpsat
from planning.cpsat import main as cli
from planning.domain import (
    Assignment,
    Schedule,
    Tournament,
    generate_matches,
    load_tournament,
)
from planning.generator import GeneratorParams
from planning.scoring import score
from planning.solver import SolveStatus, to_schedule
from tests.strategies import brute_force, tiny_tournaments
from tests.test_diagnosis import _tournament
from tests.test_replan import DATASETS, _lock

ALL_WEIGHTS = {"S1": 3, "S2": 2, "S3": 2, "S4": 4, "S5": 1, "S6": 5}


def _with_weights(t: Tournament, **weights: int) -> Tournament:
    return t.model_copy(update={"weights": {**t.weights, **weights}})


def test_ortools_is_available() -> None:
    assert available()


@pytest.mark.parametrize("name", ["small", "medium"])
def test_objective_is_exactly_our_score_and_proven_optimal(name: str) -> None:
    t = load_tournament(DATASETS / f"{name}.json")
    matches = generate_matches(t)
    r = solve_cpsat(t, matches, 30)
    assert r.status is SolveStatus.SOLVED and r.assignment is not None
    schedule = to_schedule(r.assignment)
    assert validate(t, schedule, matches) == []
    assert r.optimal and r.objective == r.bound == score(t, schedule, matches).total
    assert r.first_solution_seconds is not None and r.first_solution_seconds <= r.seconds


def test_every_soft_constraint_including_stability_matches_the_scoring() -> None:
    """S1 à S6 tous actifs, avec un planning de référence : le modèle et `score` coïncident."""
    t = load_tournament(DATASETS / "small.json").model_copy(update={"weights": ALL_WEIGHTS})
    matches = generate_matches(t)
    first = solve_cpsat(t, matches, 10, optimize=False)
    assert first.assignment is not None
    # Référence décalée : quelques matchs « déplacés » rendent S6 non nul.
    rng = random.Random(0)
    moved = list(to_schedule(first.assignment).assignments)
    for i in rng.sample(range(len(moved)), 4):
        slot = rng.choice(t.slots).id
        moved[i] = Assignment(match_id=moved[i].match_id, slot_id=slot, field_id=moved[i].field_id)
    reference = Schedule(assignments=moved)
    r = solve_cpsat(t, matches, 30, reference=reference)
    assert r.assignment is not None
    report = score(t, to_schedule(r.assignment), matches, reference)
    assert r.objective == report.total
    assert r.bound is not None and r.bound <= report.total
    assert next(c for c in report.constraints if c.id.value == "S6").penalty > 0


def test_forced_long_wait_is_counted_like_the_scoring() -> None:
    """A ne peut jouer qu'à 9 h et 17 h : 7 h d'attente, soit 4 h au-delà des 3 h (S5)."""
    middle = [f"D1S{i}" for i in range(1, 8)]
    t = _tournament(
        teams=[
            {"id": "A", "name": "A", "unavailable_slots": middle},
            {"id": "B", "name": "B"},
            {"id": "C", "name": "C"},
        ],
        fields=1,
        slots=9,
        weights=ALL_WEIGHTS,
    )
    matches = generate_matches(t)
    r = solve_cpsat(t, matches, 10)
    assert r.optimal and r.assignment is not None
    report = score(t, to_schedule(r.assignment), matches)
    assert next(c for c in report.constraints if c.id.value == "S5").penalty == 4
    assert r.objective == report.total


def test_locks_and_infeasibility_are_respected() -> None:
    t = _lock(_tournament("ABCD"), {"teams": ["A", "B"], "slot_id": "D1S3", "field_id": "F2"})
    r = solve_cpsat(t, timeout_seconds=10)
    assert r.assignment is not None
    ab = next(m for m in generate_matches(t) if set(m.teams) == {"A", "B"})
    assert r.assignment[ab.id] == ("D1S3", "F2")

    impossible = solve_cpsat(load_tournament(DATASETS / "unsolvable.json"), timeout_seconds=10)
    assert impossible.status is SolveStatus.INFEASIBLE and impossible.assignment is None
    assert impossible.as_solve_result().status is SolveStatus.INFEASIBLE


@given(tiny_tournaments() | tiny_tournaments(tight=True), st.sampled_from([True, False]))
@settings(max_examples=60, deadline=None)
def test_cpsat_agrees_with_the_exhaustive_oracle(tournament: Tournament, optimize: bool) -> None:
    """Soluble ⇔ CP-SAT trouve un planning valide ; insoluble ⇔ CP-SAT prouve l'impossibilité.
    En optimisation, l'objectif est le score réel et n'est jamais pire que celui de l'oracle."""
    tournament = _with_weights(tournament, **ALL_WEIGHTS)
    matches = generate_matches(tournament)
    oracle = brute_force(tournament, matches)
    r = solve_cpsat(tournament, matches, 20, optimize=optimize, workers=1)
    if oracle is None:
        assert r.status is SolveStatus.INFEASIBLE
        return
    assert r.status is SolveStatus.SOLVED and r.assignment is not None
    schedule = to_schedule(r.assignment)
    assert validate(tournament, schedule, matches) == []
    if optimize:
        total = score(tournament, schedule, matches).total
        assert r.objective == total
        assert r.optimal and total <= score(tournament, oracle, matches).total


# --- Benchmarks et CLI ------------------------------------------------------------------


@pytest.mark.parametrize("variant", ["CP-SAT", "CP-SAT optimisé"])
def test_benchmark_runs_cpsat_variants(variant: str) -> None:
    run = run_task(Task(variant, GeneratorParams(teams=6, seed=1), 6, 10, 0, cpsat_workers=2))
    assert run.status == "solved" and run.valid
    assert run.first_seconds is not None and run.score_initial is not None
    if variant == "CP-SAT optimisé":
        assert run.bound is not None and run.bound <= run.score_initial


def test_benchmark_cli_with_cpsat_and_timed_annealing(tmp_path: Path) -> None:
    code = main(
        [
            "--sweep", "teams", "6",
            "--seeds", "1",
            "--timeout", "5",
            "--anneal-seconds", "0.2",
            "--variants", "guidé", "CP-SAT optimisé",
            "--cpsat-workers", "2",
            "--out", str(tmp_path),
            "--name", "t",
        ]
    )  # fmt: skip
    assert code == 0
    table = (tmp_path / "t.md").read_text(encoding="utf-8")
    assert "CP-SAT optimisé" in table and "borne" in table and "1re solution" in table


def test_cli_compares_both_solvers(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli([str(DATASETS / "small.json"), "--seconds", "1", "--workers", "2"]) == 0
    out = capsys.readouterr().out
    assert "CP-SAT (optimisation)" in out and "notre solveur" in out and "NON" not in out
