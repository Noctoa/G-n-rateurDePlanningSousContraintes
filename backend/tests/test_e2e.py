"""Test de bout en bout (#15) : le parcours principal, contre un vrai serveur HTTP.

Contrairement à `TestClient`, on lance uvicorn dans un sous-processus, avec une base
SQLite temporaire, et on lui parle en HTTP avec httpx, comme le front. On couvre ainsi le
démarrage, les threads des jobs, la sérialisation JSON réelle et la persistance après
redémarrage.

Parcours : saisie validée → tournoi sauvegardé → génération → suivi jusqu'au résultat →
vérification du planning → retouche à la main et comparaison des scores → historique,
toujours là après un redémarrage du serveur.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

DATASETS = Path(__file__).resolve().parents[2] / "datasets"
FINAL = {"solved", "infeasible", "timeout", "cancelled", "error"}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


@contextmanager
def _server(db: Path) -> Iterator[httpx.Client]:
    port = _free_port()
    env = {**os.environ, "PLANNING_DB_PATH": str(db)}
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "planning.main:app",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}/api", timeout=10) as client:
            deadline = time.monotonic() + 20
            while True:
                try:
                    if client.get("/health").status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                if process.poll() is not None or time.monotonic() > deadline:
                    out = process.stdout.read().decode() if process.stdout else ""
                    raise AssertionError(f"le serveur n'a pas démarré :\n{out}")
                time.sleep(0.05)
            yield client
    finally:
        process.terminate()
        process.wait(timeout=10)


def _wait(client: httpx.Client, job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        body: dict[str, Any] = client.get(f"/schedules/{job_id}").json()
        if body["status"] in FINAL:
            return body
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} toujours en cours")


def test_main_user_journey_over_http(tmp_path: Path) -> None:
    db = tmp_path / "e2e.sqlite3"
    tournament = json.loads((DATASETS / "medium.json").read_text(encoding="utf-8"))

    with _server(db) as api:
        # 1. Saisie : le formulaire valide le tournoi.
        check = api.post("/tournaments/validate", json=tournament).json()
        assert check["valid"] is True, check

        # 2. Sauvegarde dans « Mes tournois ».
        saved = api.post("/tournaments", json=tournament)
        assert saved.status_code == 201
        tournament_id = saved.json()["id"]

        # 3. Génération (avec optimisation des préférences), suivie jusqu'au résultat.
        created = api.post(
            "/schedules",
            json={
                "tournament": tournament,
                "tournament_id": tournament_id,
                "timeout_seconds": 20,
                "optimization_seconds": 0.5,
            },
        )
        assert created.status_code == 202
        result = _wait(api, created.json()["job_id"])
        assert result["status"] == "solved", result
        assert result["diagnosis"]["feasibility"] == "feasible"
        schedule = result["schedule"]
        assert len(schedule["assignments"]) == len(result["matches"]) == 56

        # 4. Le planning rendu est valide selon le checker, côté serveur.
        scored = api.post(
            "/schedules/score", json={"tournament": tournament, "schedule": schedule}
        ).json()
        assert scored["violations"] == []
        total = scored["score"]["total"]

        # 5. Retouche à la main : échanger deux matchs. Le score est recalculé, et les
        #    éventuelles règles enfreintes sont signalées au lieu d'être ignorées.
        a, b, *rest = schedule["assignments"]
        swapped = {
            "assignments": [
                {**a, "slot_id": b["slot_id"], "field_id": b["field_id"]},
                {**b, "slot_id": a["slot_id"], "field_id": a["field_id"]},
                *rest,
            ]
        }
        rescored = api.post(
            "/schedules/score", json={"tournament": tournament, "schedule": swapped}
        ).json()
        assert isinstance(rescored["score"]["total"], int)
        assert all(v["constraint"] for v in rescored["violations"])

        # 6. Un tournoi impossible est expliqué, pas « timeout ».
        unsolvable = json.loads((DATASETS / "unsolvable.json").read_text(encoding="utf-8"))
        job = api.post("/schedules", json={"tournament": unsolvable}).json()
        failed = _wait(api, job["job_id"])
        assert failed["status"] == "infeasible"
        assert failed["diagnosis"]["conflicts"]

        history = api.get(f"/tournaments/{tournament_id}/schedules").json()
        assert [h["job_id"] for h in history] == [result["job_id"]]

    # 7. Redémarrage : le tournoi et son historique sont toujours là.
    with _server(db) as api:
        saved_list = {t["id"]: t for t in api.get("/tournaments").json()}
        assert saved_list[tournament_id]["tournament"]["name"] == tournament["name"]
        assert saved_list[tournament_id]["schedules_count"] == 1
        [entry] = api.get(f"/tournaments/{tournament_id}/schedules").json()
        assert entry["status"] == "solved"
        assert entry["schedule"] == schedule
        reloaded = api.get(f"/schedules/{result['job_id']}").json()
        assert reloaded["schedule"] == schedule
        again = api.post(
            "/schedules/score", json={"tournament": tournament, "schedule": entry["schedule"]}
        ).json()
        assert again["score"]["total"] == total
