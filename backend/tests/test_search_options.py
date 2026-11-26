"""Heuristiques (MRV, degree, LCV) et propagation (forward checking, AC-3) du solveur générique.

Toute combinaison d'options doit rester **exacte** : mêmes conclusions (soluble / prouvé
insoluble) que le backtracking chronologique, et plannings validés par le checker.
"""

import random
from itertools import product
from pathlib import Path

import pytest

from planning.bench import bench
from planning.checker import validate
from planning.domain import Incompatibility, Rules, Slot, Team, Tournament, Venue, load_tournament
from planning.domain.fixtures import generate_matches
from planning.solver import Problem, SearchOptions, SolveStatus, build_problem, solve, to_schedule
from planning.solver.backtracking import SolveStats, ac3
from planning.solver.csp import Assignment, Constraint

DATASETS = Path(__file__).resolve().parents[2] / "datasets"

ALL_COMBINATIONS = [SearchOptions(*flags) for flags in product([False, True], repeat=5)]
SOME = [
    SearchOptions(),
    SearchOptions(forward_checking=True),
    SearchOptions(mrv=True, degree=True, forward_checking=True),
    SearchOptions.full(),
]


def _ids(options: SearchOptions) -> str:
    return options.label()


@pytest.mark.parametrize("options", ALL_COMBINATIONS, ids=_ids)
def test_every_combination_solves_small_and_is_valid(options: SearchOptions) -> None:
    tournament = load_tournament(DATASETS / "small.json")
    matches = generate_matches(tournament)
    result = solve(build_problem(tournament, matches), 10, options=options)
    assert result.status is SolveStatus.SOLVED
    assert result.assignment is not None
    assert validate(tournament, to_schedule(result.assignment), matches) == []


@pytest.mark.parametrize("options", SOME, ids=_ids)
def test_medium_is_solved_and_valid(options: SearchOptions) -> None:
    tournament = load_tournament(DATASETS / "medium.json")
    matches = generate_matches(tournament)
    result = solve(build_problem(tournament, matches), 20, options=options)
    assert result.status is SolveStatus.SOLVED
    assert result.assignment is not None
    assert validate(tournament, to_schedule(result.assignment), matches) == []


def test_large_dataset_needs_heuristics() -> None:
    """Le « gros » jeu : hors de portée du chronologique, immédiat avec MRV + degree + FC."""
    tournament = load_tournament(DATASETS / "large.json")
    matches = generate_matches(tournament)
    problem = build_problem(tournament, matches)
    assert solve(problem, 1).status is SolveStatus.TIMEOUT
    result = solve(problem, 20, options=SearchOptions(mrv=True, degree=True, forward_checking=True))
    assert result.status is SolveStatus.SOLVED
    assert result.assignment is not None
    assert validate(tournament, to_schedule(result.assignment), matches) == []


def _random_tournament(rng: random.Random) -> Tournament:
    n_teams = rng.randint(3, 5)
    n_slots = rng.randint(3, 7)
    slots = [
        Slot(
            id=f"S{i}",
            day="2026-12-05" if i < (n_slots + 1) // 2 else "2026-12-06",  # type: ignore[arg-type]
            start=f"{9 + i % 4:02d}:00",  # type: ignore[arg-type]
            duration_minutes=60,
            min_matches=1 if rng.random() < 0.15 else 0,
            max_matches=1 if rng.random() < 0.2 else None,
        )
        for i in range(n_slots)
    ]
    ids = [f"T{i}" for i in range(n_teams)]
    teams = [
        Team(
            id=t,
            name=t,
            unavailable_slots=[s.id for s in slots if rng.random() < 0.2],
        )
        for t in ids
    ]
    incompatibilities = (
        [Incompatibility(teams=tuple(rng.sample(ids, 2)))]  # type: ignore[arg-type]
        if rng.random() < 0.3
        else []
    )
    return Tournament(
        name="aléatoire",
        teams=teams,
        fields=[Venue(id=f"F{i}", name=f"F{i}") for i in range(rng.randint(1, 2))],
        slots=slots,
        incompatibilities=incompatibilities,
        rules=Rules(
            min_rest_minutes=rng.choice([0, 60]),
            max_matches_per_team_per_day=rng.choice([None, 1, 2]),
        ),
    )


def test_all_options_agree_with_chronological_search() -> None:
    """Propriété : sur des petits tournois aléatoires, solubles ou non, toutes les
    combinaisons concluent comme la recherche de base, et leurs plannings sont valides."""
    rng = random.Random(2026)
    seen = set()
    for _ in range(60):
        tournament = _random_tournament(rng)
        matches = generate_matches(tournament)
        problem = build_problem(tournament, matches)
        reference = solve(problem, 10)
        if reference.stats.nodes > 20_000:
            continue  # trop long à épuiser pour les options lentes par nœud (LCV)
        expected = reference.status
        assert expected in (SolveStatus.SOLVED, SolveStatus.INFEASIBLE)
        seen.add(expected)
        for options in ALL_COMBINATIONS:
            result = solve(problem, 10, options=options)
            assert result.status is expected, (options.label(), tournament)
            if result.assignment is not None:
                assert validate(tournament, to_schedule(result.assignment), matches) == []
    assert seen == {SolveStatus.SOLVED, SolveStatus.INFEASIBLE}


def test_supports_is_the_exact_binary_projection() -> None:
    tournament = load_tournament(DATASETS / "medium.json")
    problem = build_problem(tournament, generate_matches(tournament))
    rng = random.Random(1)
    values = next(iter(problem.domains.values()))
    for c in problem.constraints:
        if len(c.variables) < 2:
            continue
        for _ in range(50):
            x, y = rng.sample(c.variables, 2)
            a, b = rng.choice(values), rng.choice(values)
            assert c.supports(x, a, y, b) == c.is_satisfied({x: a, y: b}), c
            if not c.may_prune_pairs():
                assert c.supports(x, a, y, b), c


def test_specialised_pruning_matches_the_definition() -> None:
    """`prune` (rapide) == valeurs rendues incohérentes par `var`, sous l'invariant du FC."""
    tournament = load_tournament(DATASETS / "medium.json")
    problem = build_problem(tournament, generate_matches(tournament))
    values = next(iter(problem.domains.values()))
    rng = random.Random(7)
    checked = 0
    for _ in range(200):
        # Affectation partielle cohérente construite au hasard.
        assignment: dict[str, tuple[str, str]] = {}
        for v in rng.sample(problem.variables, rng.randint(1, 30)):
            options = [b for b in values if problem.is_consistent(v, b, assignment)]
            if options:
                assignment[v] = rng.choice(options)
        var = rng.choice(list(assignment))
        before = {k: val for k, val in assignment.items() if k != var}
        unassigned = set(problem.variables) - set(assignment)
        domains = {
            u: [b for b in values if problem.is_consistent(u, b, before)] for u in unassigned
        }
        for c in problem.nary_of[var]:
            got = {u: set(r) for u, r in c.prune(var, assignment, domains, unassigned)}
            for u in c.variables:
                if u not in unassigned:
                    continue
                expected = {b for b in domains[u] if not c.is_consistent(u, b, assignment)}
                assert got.get(u, set()) == expected, (c, u)
                checked += 1
    assert checked > 1000


def test_ac3_removes_values_without_support() -> None:
    tournament = load_tournament(DATASETS / "small.json")
    matches = generate_matches(tournament)
    problem = build_problem(tournament, matches)
    domains = problem.node_consistent_domains()
    # On fige un match de l'équipe d'un autre : AC-3 doit libérer ce créneau pour celui-ci.
    first = matches[0]
    sibling = next(m for m in matches[1:] if set(m.teams) & set(first.teams))
    fixed = domains[first.id][0]
    domains[first.id] = [fixed]
    stats = SolveStats()
    assert ac3(problem, domains, stats) is None
    assert stats.pruned > 0
    assert all(b[0] != fixed[0] for b in domains[sibling.id])


class _AllDifferent(Constraint):
    def is_satisfied(self, assignment: Assignment) -> bool:
        values = [assignment[v] for v in self.variables if v in assignment]
        return len(values) == len(set(values))


def _coloring(n: int, k: int) -> Problem:
    variables = [f"x{i}" for i in range(n)]
    domain = [(f"c{j}", "-") for j in range(k)]
    return Problem(variables, {v: list(domain) for v in variables}, [_AllDifferent(variables, "≠")])


def test_generic_constraint_works_with_every_option() -> None:
    """Une contrainte sans spécialisation passe par les implémentations par défaut."""
    for options in ALL_COMBINATIONS:
        assert solve(_coloring(4, 4), options=options).status is SolveStatus.SOLVED
        assert solve(_coloring(5, 4), options=options).status is SolveStatus.INFEASIBLE


def test_forward_checking_explores_fewer_nodes() -> None:
    base = solve(_coloring(7, 6))
    fc = solve(_coloring(7, 6), options=SearchOptions(forward_checking=True))
    assert base.status is fc.status is SolveStatus.INFEASIBLE
    assert fc.stats.nodes < base.stats.nodes
    assert fc.stats.pruned > 0


@pytest.mark.parametrize("options", SOME, ids=_ids)
def test_timeout_and_cancel_still_work(options: SearchOptions) -> None:
    assert solve(_coloring(12, 11), 0.05, options=options).status is SolveStatus.TIMEOUT
    result = solve(_coloring(12, 11), None, should_stop=lambda: True, options=options)
    assert result.status is SolveStatus.CANCELLED
    assert result.assignment is None


def test_bench_rows_are_all_valid() -> None:
    rows = bench(load_tournament(DATASETS / "small.json"), timeout=5)
    assert len(rows) >= 9
    assert all(row.valid for row in rows)
