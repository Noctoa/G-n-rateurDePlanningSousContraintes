"""Générateur de tournois aléatoires et script de benchmarks (#14)."""

import json
from pathlib import Path

import pytest

from planning.benchmarks import main as bench_main
from planning.benchmarks import read_csv, summarize
from planning.checker import validate
from planning.diagnosis import precheck
from planning.domain import Tournament, generate_matches
from planning.generator import GeneratorParams, generate_tournament, match_count
from planning.generator import main as generator_main
from planning.solver import SolveStatus, to_schedule
from planning.solver.guided import solve_guided


def test_same_seed_same_tournament_and_different_seed_differs() -> None:
    a = generate_tournament(GeneratorParams(teams=16, seed=3))
    b = generate_tournament(GeneratorParams(teams=16, seed=3))
    c = generate_tournament(GeneratorParams(teams=16, seed=4))
    assert a == b
    assert a != c


@pytest.mark.parametrize("teams", [2, 7, 8, 13, 32, 64])
def test_sizes_pools_and_capacity_follow_parameters(teams: int) -> None:
    params = GeneratorParams(teams=teams, capacity=1.5, seed=1)
    tournament = generate_tournament(params)
    matches = generate_matches(tournament)
    assert len(tournament.teams) == teams
    assert len(matches) == match_count(params)
    assert all(len(pool) >= 2 for pool in tournament.pools.values())
    assert len(tournament.slots) * len(tournament.fields) >= 1.5 * len(matches)


def test_density_is_the_share_of_unavailable_slots_per_team() -> None:
    tournament = generate_tournament(GeneratorParams(teams=8, days=5, density=0.3, seed=2))
    slots = len(tournament.slots)
    for team in tournament.teams:
        assert len(team.unavailable_slots) == round(0.3 * slots)
        assert not set(team.unavailable_slots) & set(team.preferred_slots)


def test_explicit_calendar_is_respected_and_double_round_robin() -> None:
    params = GeneratorParams(teams=6, fields=3, days=2, double_round_robin=True, seed=0)
    tournament = generate_tournament(params)
    assert len(tournament.fields) == 3
    assert len({s.day for s in tournament.slots}) == 2
    assert len(generate_matches(tournament)) == 30


@pytest.mark.parametrize("seed", range(3))
def test_default_instances_are_solvable_and_valid(seed: int) -> None:
    tournament = generate_tournament(GeneratorParams(teams=16, seed=seed))
    matches = generate_matches(tournament)
    assert precheck(tournament, matches) == []
    result = solve_guided(tournament, matches, 10)
    assert result.status is SolveStatus.SOLVED and result.assignment is not None
    assert validate(tournament, to_schedule(result.assignment), matches) == []


def test_too_few_days_is_caught_by_precheck() -> None:
    tournament = generate_tournament(GeneratorParams(teams=32, days=3, seed=0))
    assert precheck(tournament, generate_matches(tournament))


def test_generator_cli_writes_a_loadable_tournament(tmp_path: Path) -> None:
    out = tmp_path / "t.json"
    assert generator_main(["--teams", "10", "--seed", "5", "-o", str(out)]) == 0
    Tournament.model_validate(json.loads(out.read_text(encoding="utf-8")))


def test_bench_cli_writes_csv_and_markdown_and_can_replay(tmp_path: Path) -> None:
    args = [
        "--sweep",
        "teams",
        "6",
        "8",
        "--seeds",
        "2",
        "--timeout",
        "5",
        "--variants",
        "guidé",
        "chronologique",
        "--anneal-iterations",
        "500",
        "--out",
        str(tmp_path),
        "--name",
        "t",
    ]
    assert bench_main(args) == 0
    runs = read_csv(tmp_path / "t.csv")
    assert len(runs) == 2 * 2 * 2
    assert all(r.status == "solved" and r.valid for r in runs)
    guided = [r for r in runs if r.variant == "guidé"]
    assert all(r.score_final is not None and r.score_initial is not None for r in guided)
    assert all(
        r.score_final <= r.score_initial
        for r in guided
        if r.score_final is not None and r.score_initial is not None
    )
    assert all(r.score_final is None for r in runs if r.variant == "chronologique")

    summaries = summarize(runs)
    assert {(s.variant, s.x) for s in summaries} == {
        (v, x) for v in ("guidé", "chronologique") for x in (6.0, 8.0)
    }
    assert all(s.solved == s.runs == 2 for s in summaries)
    markdown = (tmp_path / "t.md").read_text(encoding="utf-8")
    assert "| 8 | guidé |" in markdown

    (tmp_path / "t.md").unlink()
    assert bench_main([*args, "--from-csv"]) == 0
    assert (tmp_path / "t.md").read_text(encoding="utf-8") == markdown


def test_bench_cli_rejects_unknown_sweep(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        bench_main(["--sweep", "terrains", "2", "--out", str(tmp_path)])
