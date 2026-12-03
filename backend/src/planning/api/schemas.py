"""Schémas d'entrée/sortie de l'API. Ils forment le contrat OpenAPI utilisé par le front."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from planning.checker import Violation
from planning.diagnosis import Conflict, Diagnosis
from planning.domain.models import Match, Schedule, Tournament
from planning.replan import ScheduleChanges
from planning.scoring import ScoreReport

MAX_TIMEOUT_SECONDS = 60.0
"""Plafond côté serveur : aucun job ne peut monopoliser un worker plus longtemps."""

EXAMPLE_TOURNAMENT: dict[str, Any] = {
    "name": "Mini tournoi",
    "format": "round_robin",
    "teams": [
        {"id": "LIO", "name": "Lions", "unavailable_slots": ["J1-09h"]},
        {"id": "AIG", "name": "Aigles"},
        {"id": "REQ", "name": "Requins"},
        {"id": "LOU", "name": "Loups", "preferred_slots": ["J1-11h"]},
    ],
    "fields": [{"id": "T1", "name": "Terrain 1"}, {"id": "T2", "name": "Terrain 2"}],
    "slots": [
        {"id": "J1-09h", "day": "2026-12-05", "start": "09:00", "duration_minutes": 60},
        {"id": "J1-10h", "day": "2026-12-05", "start": "10:00", "duration_minutes": 60},
        {"id": "J1-11h", "day": "2026-12-05", "start": "11:00", "duration_minutes": 60},
        {"id": "J1-14h", "day": "2026-12-05", "start": "14:00", "duration_minutes": 60},
        {"id": "J1-15h", "day": "2026-12-05", "start": "15:00", "duration_minutes": 60},
        {"id": "J1-16h", "day": "2026-12-05", "start": "16:00", "duration_minutes": 60},
    ],
    "incompatibilities": [{"teams": ["LIO", "AIG"], "reason": "même entraîneur"}],
    "rules": {"min_rest_minutes": 0, "max_matches_per_team_per_day": 3},
}


# --- POST /tournaments/validate --------------------------------------------------------


class InputError(BaseModel):
    location: str = Field(description="Chemin du champ fautif, ex. `teams.2.id` (vide = global).")
    message: str


class TournamentSummary(BaseModel):
    teams: int
    fields: int
    slots: int
    matches: int
    places: int = Field(description="Couples (créneau, terrain) : capacité brute.")


class ValidationReport(BaseModel):
    valid: bool = Field(description="Le JSON respecte le format et est cohérent.")
    errors: list[InputError] = []
    summary: TournamentSummary | None = None
    warnings: list[Conflict] = Field(
        default=[],
        description="Pré-vérifications en échec : le tournoi est valide mais **prouvé "
        "insoluble**, inutile de lancer la résolution sans le modifier.",
    )


# --- /schedules --------------------------------------------------------------------------


class ScoreRequest(BaseModel):
    tournament: Tournament
    schedule: Schedule
    reference_schedule: Schedule | None = Field(
        default=None, description="Planning précédent, pour S6 (matchs déplacés)."
    )


class ScoreResponse(BaseModel):
    violations: list[Violation] = Field(
        description="Contraintes dures non respectées (vide = planning valide)."
    )
    score: ScoreReport


class ExplainRequest(BaseModel):
    tournament: Tournament
    schedule: Schedule
    match_id: str = Field(description="Match à expliquer (doit être placé dans `schedule`).")
    reference_schedule: Schedule | None = Field(
        default=None, description="Planning précédent, pour que les deltas incluent S6."
    )


class ScheduleEdit(BaseModel):
    schedule: Schedule = Field(description="Planning complet après le déplacement manuel.")


class ScheduleEditRejected(BaseModel):
    detail: str
    violations: list[Violation]


class ScheduleRequest(BaseModel):
    tournament: Tournament
    tournament_id: str | None = Field(
        default=None, description="Tournoi sauvegardé ; créé automatiquement si absent."
    )
    timeout_seconds: float = Field(
        default=10.0,
        gt=0,
        le=MAX_TIMEOUT_SECONDS,
        description=f"Temps maximum de recherche (plafonné à {MAX_TIMEOUT_SECONDS:.0f} s).",
    )
    reference_schedule: Schedule | None = Field(
        default=None,
        description="Re-planification : planning précédent à modifier le moins possible. Le "
        "solveur part de l'ancienne place de chaque match et S6 pénalise chaque match déplacé. "
        "La réponse contient alors `changes` (diff ancien / nouveau).",
    )
    optimization_seconds: float = Field(
        default=3.0,
        ge=0,
        le=MAX_TIMEOUT_SECONDS,
        description="Durée maximale du recuit simulé qui améliore ensuite les préférences "
        "(0 = garder le premier planning trouvé). S'arrête plus tôt si le score ne bouge plus.",
    )

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "tournament": EXAMPLE_TOURNAMENT,
                    "timeout_seconds": 10,
                    "optimization_seconds": 3,
                }
            ]
        }
    }


class JobStatus(StrEnum):
    PENDING = "pending"
    """En file d'attente."""
    RUNNING = "running"
    SOLVED = "solved"
    """Planning trouvé, toutes les contraintes dures respectées."""
    INFEASIBLE = "infeasible"
    """Impossibilité **prouvée** ; voir `diagnosis.conflicts`."""
    TIMEOUT = "timeout"
    """Rien trouvé dans le temps imparti ; ne prouve pas l'impossibilité."""
    CANCELLED = "cancelled"
    ERROR = "error"
    """Erreur interne inattendue ; voir `error`."""

    @property
    def finished(self) -> bool:
        return self not in (JobStatus.PENDING, JobStatus.RUNNING)


class SearchStats(BaseModel):
    nodes: int = Field(description="Nœuds explorés : placements de matchs ou de journées de poule.")
    backtracks: int = Field(description="Retours arrière.")
    max_depth: int = Field(description="Plus grand nombre de matchs placés simultanément.")
    elapsed_ms: float


class CurvePointView(BaseModel):
    iteration: int
    elapsed_ms: float
    temperature: float
    current: int = Field(description="Score du planning courant du recuit.")
    best: int = Field(description="Meilleur score rencontré jusque-là.")


class MoveStatsView(BaseModel):
    tried: int = Field(description="Voisins valides proposés.")
    accepted: int


class OptimizationView(BaseModel):
    """Recuit simulé appliqué au planning du backtracking (#13)."""

    initial_score: int = Field(description="Score du planning trouvé par le backtracking.")
    final_score: int = Field(description="Score du planning renvoyé (le meilleur rencontré).")
    iterations: int
    accepted: int
    improvements: int = Field(description="Nombre de fois où le meilleur score a baissé.")
    invalid: int = Field(description="Voisins rejetés car ils violaient une contrainte dure.")
    elapsed_ms: float
    stop_reason: str = Field(
        description="`optimal` (score nul), `time`, `iterations`, `stagnation` ou `cancelled`."
    )
    initial_temperature: float
    moves: dict[str, MoveStatsView] = Field(
        description="Par voisinage : `move`, `swap`, `slot_swap`."
    )
    curve: list[CurvePointView] = Field(description="Score en fonction des itérations.")


class JobView(BaseModel):
    job_id: str
    tournament_id: str
    status: JobStatus
    tournament_name: str
    timeout_seconds: float
    optimization_seconds: float = 0.0
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    matches: list[Match] = Field(description="Matchs à placer (générés depuis le tournoi).")
    schedule: Schedule | None = Field(default=None, description="Présent si `solved`.")
    stats: SearchStats | None = Field(
        default=None, description="Absent si une pré-vérification a conclu sans recherche."
    )
    diagnosis: Diagnosis | None = None
    violations: list[Violation] = Field(
        default=[],
        description="Résultat du vérificateur indépendant sur le planning (vide = valide).",
    )
    score: ScoreReport | None = Field(
        default=None,
        description="Contraintes souples : score pondéré (plus bas = meilleur) et détail des "
        "pénalités. Présent si `solved`.",
    )
    reference_schedule: Schedule | None = Field(
        default=None, description="Planning précédent, en re-planification."
    )
    changes: ScheduleChanges | None = Field(
        default=None,
        description="Diff avec `reference_schedule`. Présent si `solved` en re-planification.",
    )
    optimization: OptimizationView | None = Field(
        default=None, description="Présent si le recuit simulé a tourné."
    )
    manual_edits: int = Field(
        default=0, description="Déplacements faits à la main depuis la génération."
    )
    error: str | None = None


class JobCreated(BaseModel):
    job_id: str
    tournament_id: str
    status: JobStatus


class SavedTournament(BaseModel):
    id: str
    tournament: Tournament
    created_at: datetime
    updated_at: datetime
    schedules_count: int


class SavedSchedule(JobView):
    tournament: Tournament = Field(description="Instantané du tournoi lors de la génération.")
    solver_parameters: dict[str, str | float]
