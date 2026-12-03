"""Point d'entrée de l'API FastAPI.

uv run uvicorn planning.main:app --reload     # doc interactive : /docs
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from planning import __version__
from planning.api.jobs import JobManager
from planning.api.routes import router
from planning.persistence import Store

DESCRIPTION = """
Génère le planning d'un tournoi (qui joue contre qui, sur quel terrain, à quel créneau)
en respectant des contraintes dures, et explique pourquoi quand c'est impossible.

Flux typique côté front :

1. `POST /api/tournaments/validate` pour afficher les erreurs de saisie ;
2. `POST /api/schedules` → `job_id` ;
3. `GET /api/schedules/{job_id}` toutes les ~300 ms jusqu'à un statut final ;
4. `DELETE /api/schedules/{job_id}` si l'utilisateur annule.

Explicabilité : `POST /api/schedules/explain` détaille, pour un match, chaque case
alternative (contrainte qui l'interdit, ou delta de score). `PUT /api/schedules/{job_id}/schedule`
enregistre un planning retouché à la main après l'avoir revérifié.

Re-planification : renvoyer `POST /api/schedules` avec le tournoi modifié (`locked_matches`,
indisponibilités) et `reference_schedule` (le planning précédent). Le résultat déplace le
moins de matchs possible et détaille les changements dans `changes`.

Identifiants des contraintes (`H1`…`H10`, `S1`…`S6`) : voir `docs/constraints.md`.
"""


def create_app(max_workers: int = 2, database_path: str | Path | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        store = Store(database_path or os.environ.get("PLANNING_DB_PATH", "planning.sqlite3"))
        app.state.store = store
        app.state.jobs = JobManager(store, max_workers=max_workers)
        try:
            yield
        finally:
            app.state.jobs.shutdown()
            store.close()

    app = FastAPI(
        title="Planning sous contraintes",
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
        openapi_tags=[
            {"name": "tournois", "description": "Saisie et validation des tournois."},
            {"name": "plannings", "description": "Génération asynchrone des plannings."},
            {"name": "système"},
        ],
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router)
    return app


app = create_app()
