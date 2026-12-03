"""Lignes de commande : `planning.solve` (planning ou diagnostic) et `planning.export_schema`."""

import json
from pathlib import Path

import pytest

from planning.export_schema import main as export_schema
from planning.solve import main as solve_cli

DATASETS = Path(__file__).resolve().parents[2] / "datasets"


def test_solve_prints_a_checked_schedule_grid(capsys: pytest.CaptureFixture[str]) -> None:
    assert solve_cli([str(DATASETS / "small.json"), "--optimize", "0.2"]) == 0
    out = capsys.readouterr().out
    assert "[feasible]" in out
    assert "vérification indépendante : 0 violation(s)" in out
    assert "recuit simulé" in out
    assert "–" in out  # au moins une case « domicile–extérieur » dans la grille


def test_solve_without_optimization(capsys: pytest.CaptureFixture[str]) -> None:
    assert solve_cli([str(DATASETS / "small.json"), "--optimize", "0"]) == 0
    out = capsys.readouterr().out
    assert "score des préférences" in out and "recuit simulé" not in out


def test_solve_explains_an_impossible_tournament(capsys: pytest.CaptureFixture[str]) -> None:
    assert solve_cli([str(DATASETS / "unsolvable.json")]) == 1
    out = capsys.readouterr().out
    assert "[infeasible]" in out and "✗ Conflit" in out and "→" in out


def test_solve_reports_a_timeout_as_unknown(capsys: pytest.CaptureFixture[str]) -> None:
    assert solve_cli([str(DATASETS / "large.json"), "--timeout", "0.000001"]) == 1
    assert "[unknown]" in capsys.readouterr().out


def test_export_schema_writes_the_dataset_schema(tmp_path: Path) -> None:
    out = tmp_path / "schema.json"
    export_schema([str(out)])
    written = json.loads(out.read_text(encoding="utf-8"))
    committed = json.loads((DATASETS / "tournament.schema.json").read_text(encoding="utf-8"))
    assert written == committed, "datasets/tournament.schema.json n'est plus à jour"
