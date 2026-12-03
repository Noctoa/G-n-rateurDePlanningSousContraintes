"""Recuit simulé (#13) : coût incrémental exact, validité préservée, score qui baisse."""

import random
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from planning.checker import validate
from planning.constraints.catalog import SoftConstraintId as S
from planning.domain import Tournament, load_tournament
from planning.main import create_app
from planning.optimize import main as optimize_cli
from planning.optimizer import AnnealingOptions, CostModel, CostState, MoveKind, StopReason, anneal
from planning.optimizer.annealing import _Annealer
from planning.planner import PlanningReport, plan
from planning.scoring import score
from planning.solver import to_schedule
from tests.test_persistence import wait_for_result

DATASETS = Path(__file__).resolve().parents[2] / "datasets"


def _solved(name: str) -> tuple[Tournament, PlanningReport, dict[str, tuple[str, str]]]:
    tournament = load_tournament(DATASETS / f"{name}.json")
    report = plan(tournament)
    assert report.result is not None and report.result.assignment is not None
    return tournament, report, dict(report.result.assignment)


@pytest.mark.parametrize("name", ["small", "medium", "large"])
def test_incremental_cost_matches_scoring_along_random_valid_moves(name: str) -> None:
    tournament, report, assignment = _solved(name)
    ann = _Annealer(tournament, report.matches, assignment)
    rng = random.Random(3)
    applied = 0
    for _ in range(3000):
        changes = ann.neighbour(rng.choice(list(MoveKind)), rng)
        if changes is None or not ann.feasible(changes):
            continue
        ann.apply(changes)
        applied += 1
        if applied % 50 == 0:
            schedule = to_schedule(ann.assignment)
            assert validate(tournament, schedule, report.matches) == []
            assert ann.cost.total == score(tournament, schedule, report.matches).total
            assert ann.owner == {v: m for m, v in ann.assignment.items()}
    assert applied > 100


def test_cost_model_respects_weights() -> None:
    tournament, report, assignment = _solved("small")
    muted = tournament.model_copy(update={"weights": {cid: 0 for cid in S}})
    assert CostState(CostModel(muted, report.matches), assignment).total == 0


def test_medium_reaches_the_proven_optimum() -> None:
    """Sur `medium`, Rennes et Reims ont 7 matchs et 2 créneaux préférés consécutifs : avec
    60 min de repos, une seule des deux places est utilisable, donc au moins 6 matchs hors
    préférences chacune → S1 ≥ 12, score ≥ 3 × 12 = 36. Le recuit l'atteint (47 → 36)."""
    tournament, report, assignment = _solved("medium")
    result = anneal(
        tournament,
        report.matches,
        assignment,
        AnnealingOptions(time_limit_seconds=60, max_iterations=120_000, seed=1),
    )
    assert result.initial_cost == 47
    assert result.best_cost == 36
    final = to_schedule(result.assignment)
    assert validate(tournament, final, report.matches) == []
    assert score(tournament, final, report.matches).total == 36
    assert result.improvements > 0
    assert result.curve[0].best == 47 and result.curve[-1].best == 36
    assert all(a.best >= b.best for a, b in zip(result.curve, result.curve[1:], strict=False))
    assert sum(m.tried for m in result.moves.values()) > 0


def test_stop_reasons() -> None:
    tournament, report, assignment = _solved("small")
    cancelled = anneal(tournament, report.matches, assignment, should_stop=lambda: True)
    assert cancelled.stop_reason is StopReason.CANCELLED
    assert cancelled.assignment == assignment  # rien n'a été accepté : planning initial

    capped = anneal(
        tournament,
        report.matches,
        assignment,
        AnnealingOptions(max_iterations=500, stagnation_iterations=None),
    )
    assert capped.stop_reason is StopReason.ITERATIONS
    assert capped.iterations == 500

    muted = tournament.model_copy(update={"weights": {cid: 0 for cid in S}})
    perfect = anneal(muted, report.matches, assignment)
    assert perfect.stop_reason is StopReason.OPTIMAL
    assert perfect.iterations == 0


def test_planner_optimizes_and_reports() -> None:
    tournament = load_tournament(DATASETS / "large.json")
    # Budget en itérations (pas en secondes) : le résultat ne dépend pas de la vitesse de la
    # machine, ni du ralentissement dû à la mesure de couverture.
    options = AnnealingOptions(max_iterations=50_000, stagnation_iterations=None, seed=0)
    report = plan(tournament, optimization_seconds=120, annealing=options)
    assert report.optimization is not None and report.result is not None
    assert report.result.assignment == report.optimization.assignment
    final = to_schedule(report.result.assignment)
    assert validate(tournament, final, report.matches) == []
    assert score(tournament, final, report.matches).total == report.optimization.best_cost
    assert report.optimization.best_cost < report.optimization.initial_cost / 2

    plain = plan(tournament)
    assert plain.optimization is None


def test_api_runs_the_optimization(tmp_path: Path) -> None:
    tournament = load_tournament(DATASETS / "small.json").model_dump(mode="json", by_alias=True)
    with TestClient(create_app(database_path=tmp_path / "db.sqlite")) as client:
        job = client.post(
            "/api/schedules", json={"tournament": tournament, "optimization_seconds": 1}
        ).json()
        view = wait_for_result(client, job["job_id"])
        opt = view["optimization"]
        assert view["status"] == "solved" and view["violations"] == []
        assert opt["final_score"] == view["score"]["total"] < opt["initial_score"]
        assert opt["curve"][0]["best"] == opt["initial_score"]
        assert set(opt["moves"]) == {"move", "swap", "slot_swap"}
        assert view["optimization_seconds"] == 1

        job = client.post(
            "/api/schedules", json={"tournament": tournament, "optimization_seconds": 0}
        ).json()
        assert wait_for_result(client, job["job_id"])["optimization"] is None


def test_cli_exports_curve(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    csv_path, svg_path = tmp_path / "courbe.csv", tmp_path / "courbe.svg"
    code = optimize_cli(
        [
            str(DATASETS / "small.json"),
            "--seconds",
            "0.5",
            "--csv",
            str(csv_path),
            "--svg",
            str(svg_path),
        ]
    )
    assert code == 0
    assert "recuit simulé : score" in capsys.readouterr().out
    rows = csv_path.read_text().splitlines()
    assert rows[0] == "iteration,temps_ms,temperature,score_courant,meilleur"
    assert len(rows) > 3
    assert svg_path.read_text().startswith("<svg")
