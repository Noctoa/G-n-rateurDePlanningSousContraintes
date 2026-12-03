"""Routes HTTP de l'API (préfixe `/api`)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response, status
from pydantic import ValidationError

from planning import __version__
from planning.api.jobs import JobManager
from planning.api.schemas import (
    EXAMPLE_TOURNAMENT,
    ExplainRequest,
    InputError,
    JobCreated,
    JobView,
    SavedSchedule,
    SavedTournament,
    ScheduleEdit,
    ScheduleEditRejected,
    ScheduleRequest,
    ScoreRequest,
    ScoreResponse,
    TournamentSummary,
    ValidationReport,
)
from planning.checker import validate
from planning.diagnosis import precheck
from planning.domain.fixtures import generate_matches
from planning.domain.models import Tournament
from planning.explain import MatchExplanation, explain_match
from planning.persistence import Store, TournamentBusyError
from planning.scoring import score
from planning.standings import ResultsView, results_view

router = APIRouter(prefix="/api")


def get_jobs(request: Request) -> JobManager:
    jobs: JobManager = request.app.state.jobs
    return jobs


Jobs = Annotated[JobManager, Depends(get_jobs)]


def get_store(request: Request) -> Store:
    store: Store = request.app.state.store
    return store


Database = Annotated[Store, Depends(get_store)]

_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"description": "Aucun job avec cet identifiant (ou tournoi supprimé)."}
}


@router.get("/health", tags=["système"], summary="État du service")
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


# --- Tournois ----------------------------------------------------------------------------


# Messages Pydantic les plus fréquents, traduits pour l'utilisateur final.
_MESSAGES_FR: dict[str, str] = {
    "missing": "champ obligatoire manquant",
    "extra_forbidden": "champ inconnu",
    "string_too_short": "ne doit pas être vide",
    "string_type": "doit être une chaîne de caractères",
    "string_pattern_mismatch": "caractères autorisés : lettres, chiffres, '-' et '_'",
    "int_parsing": "doit être un nombre entier",
    "int_type": "doit être un nombre entier",
    "greater_than": "doit être supérieur à {gt}",
    "greater_than_equal": "doit être supérieur ou égal à {ge}",
    "less_than_equal": "doit être inférieur ou égal à {le}",
    "too_short": "au moins {min_length} élément(s) attendu(s)",
    "date_from_datetime_parsing": "date invalide (format AAAA-MM-JJ)",
    "time_parsing": "heure invalide (format HH:MM)",
    "enum": "valeur non autorisée",
}


def _input_errors(exc: ValidationError) -> list[InputError]:
    errors: list[InputError] = []
    for err in exc.errors(include_url=False):
        location = ".".join(str(part) for part in err["loc"])
        template = _MESSAGES_FR.get(err["type"])
        if template is not None:
            message = template.format(**err.get("ctx", {}))
        else:
            message = str(err["msg"]).removeprefix("Value error, ")
        # Les erreurs de cohérence globales arrivent groupées en une liste à puces.
        if message.startswith("tournoi invalide :\n- "):
            errors += [
                InputError(location=location, message=line)
                for line in message.removeprefix("tournoi invalide :\n- ").split("\n- ")
            ]
        else:
            errors.append(InputError(location=location, message=message))
    return errors


@router.post(
    "/tournaments/validate",
    tags=["tournois"],
    summary="Valider un tournoi",
    description="Vérifie le format et la cohérence d'un tournoi **sans le résoudre**. "
    "Répond toujours 200 : `valid` indique le résultat, `errors` liste les problèmes "
    "champ par champ, et `warnings` signale les tournois valides mais prouvés insolubles.",
)
def validate_tournament(
    payload: Annotated[
        dict[str, Any],
        Body(openapi_examples={"mini": {"summary": "Mini tournoi", "value": EXAMPLE_TOURNAMENT}}),
    ],
) -> ValidationReport:
    try:
        tournament = Tournament.model_validate(payload)
    except ValidationError as exc:
        return ValidationReport(valid=False, errors=_input_errors(exc))
    matches = generate_matches(tournament)
    return ValidationReport(
        valid=True,
        summary=TournamentSummary(
            teams=len(tournament.teams),
            fields=len(tournament.fields),
            slots=len(tournament.slots),
            matches=len(matches),
            places=len(tournament.slots) * len(tournament.fields),
        ),
        warnings=precheck(tournament, matches),
    )


@router.post(
    "/tournaments/results",
    tags=["tournois"],
    summary="Classements et tableau final",
    description="D'après les scores saisis (`results`) : classement de chaque poule "
    "(3 points la victoire, 1 le nul ; départage à la différence de buts puis aux buts "
    "marqués), tableau à élimination directe rempli au fil des résultats (les qualifiés "
    "d'une poule sont connus quand tous ses matchs ont un score ; le vainqueur d'un match "
    "passe au tour suivant), et vainqueur du tournoi s'il est connu.",
)
def tournament_results(tournament: Tournament) -> ResultsView:
    return results_view(tournament)


# --- Bibliothèque ------------------------------------------------------------------------


@router.get("/tournaments", tags=["tournois"], summary="Tournois sauvegardés")
def list_tournaments(store: Database) -> list[SavedTournament]:
    return store.list_tournaments()


@router.post("/tournaments", tags=["tournois"], status_code=status.HTTP_201_CREATED)
def save_tournament(tournament: Tournament, store: Database) -> SavedTournament:
    return store.save_tournament(tournament)


@router.get("/tournaments/{tournament_id}", tags=["tournois"])
def get_tournament(tournament_id: str, store: Database) -> SavedTournament:
    saved = store.get_tournament(tournament_id)
    if saved is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "tournoi inconnu")
    return saved


@router.put("/tournaments/{tournament_id}", tags=["tournois"])
def update_tournament(
    tournament_id: str, tournament: Tournament, store: Database
) -> SavedTournament:
    try:
        return store.save_tournament(tournament, tournament_id)
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "tournoi inconnu") from exc


@router.delete("/tournaments/{tournament_id}", tags=["tournois"], status_code=204)
def delete_tournament(tournament_id: str, store: Database) -> Response:
    try:
        deleted = store.delete_tournament(tournament_id)
    except TournamentBusyError as exc:
        raise HTTPException(409, "Annulez la génération avant de supprimer ce tournoi.") from exc
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "tournoi inconnu")
    return Response(status_code=204)


@router.get("/tournaments/{tournament_id}/schedules", tags=["tournois"])
def tournament_schedules(tournament_id: str, store: Database) -> list[SavedSchedule]:
    if store.get_tournament(tournament_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "tournoi inconnu")
    return store.list_schedules(tournament_id)


# --- Plannings ---------------------------------------------------------------------------


@router.post(
    "/schedules",
    tags=["plannings"],
    status_code=status.HTTP_202_ACCEPTED,
    summary="Lancer la génération d'un planning",
    description="Démarre la résolution en tâche de fond et renvoie immédiatement un "
    "`job_id`. Suivre l'avancement avec `GET /api/schedules/{job_id}`.",
)
def create_schedule(request: ScheduleRequest, jobs: Jobs) -> JobCreated:
    try:
        job = jobs.submit(
            request.tournament,
            request.timeout_seconds,
            request.tournament_id,
            optimization_seconds=request.optimization_seconds,
            reference=request.reference_schedule,
        )
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "tournoi inconnu") from exc
    return JobCreated(job_id=job.id, tournament_id=job.tournament_id, status=job.status)


@router.post(
    "/schedules/score",
    tags=["plannings"],
    summary="Évaluer un planning",
    description="Vérifie les contraintes dures d'un planning quelconque (généré, importé ou "
    "modifié à la main) et calcule son score souple avec les poids du tournoi. Deux plannings "
    "d'un même tournoi se comparent par leur `score.total` (plus bas = meilleur) ; le détail "
    "par contrainte explique l'écart.",
)
def score_schedule(request: ScoreRequest) -> ScoreResponse:
    matches = generate_matches(request.tournament)
    return ScoreResponse(
        violations=validate(request.tournament, request.schedule, matches),
        score=score(request.tournament, request.schedule, matches, request.reference_schedule),
    )


@router.post(
    "/schedules/explain",
    tags=["plannings"],
    summary="Expliquer la place d'un match",
    description="Pour le match `match_id`, essaie chaque case (créneau × terrain) : déplacement "
    "si elle est libre, échange avec son occupant sinon. Une case est **interdite** si le "
    "vérificateur indépendant y trouve une nouvelle violation (la raison est donnée en une "
    "ligne) ; sinon elle est **autorisée** et `score_delta` donne la variation du score "
    "souple. `summary` résume pourquoi le match est à sa place actuelle.",
    responses={422: {"description": "Match inconnu ou non placé dans `schedule`."}},
)
def explain_schedule(request: ExplainRequest) -> MatchExplanation:
    matches = generate_matches(request.tournament)
    try:
        return explain_match(
            request.tournament,
            request.schedule,
            request.match_id,
            matches,
            request.reference_schedule,
        )
    except KeyError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"match non placé : {request.match_id}"
        ) from exc


@router.put(
    "/schedules/{job_id}/schedule",
    tags=["plannings"],
    response_model=JobView,
    summary="Enregistrer un planning retouché à la main",
    description="Remplace le planning d'une génération réussie (glisser-déposer d'un match, "
    "échange…). Le planning est revérifié : s'il viole une contrainte dure, il est refusé "
    "(422, avec les violations) et rien n'est modifié. Sinon le score, le diff de "
    "re-planification et `manual_edits` sont mis à jour dans l'historique.",
    responses={
        **_NOT_FOUND,
        409: {"description": "La génération n'a pas (encore) produit de planning."},
        422: {"model": ScheduleEditRejected, "description": "Planning invalide."},
    },
)
def edit_schedule(job_id: str, edit: ScheduleEdit, jobs: Jobs) -> Response | JobView:
    try:
        result = jobs.edit(job_id, edit.schedule)
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    if result is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job inconnu")
    if isinstance(result, list):
        rejected = ScheduleEditRejected(
            detail="ce planning ne respecte pas toutes les contraintes dures",
            violations=result,
        )
        return Response(
            rejected.model_dump_json(),
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            media_type="application/json",
        )
    return result


@router.get(
    "/schedules/{job_id}",
    tags=["plannings"],
    summary="Statut et résultat d'une génération",
    description="`pending`/`running` : à réinterroger. `solved` : `schedule` est rempli. "
    "`infeasible` : impossibilité prouvée, voir `diagnosis.conflicts`. `timeout` : rien "
    "trouvé à temps, ce qui ne prouve pas l'impossibilité.",
    responses=_NOT_FOUND,
)
def get_schedule(job_id: str, jobs: Jobs) -> JobView:
    view = jobs.view(job_id)
    if view is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job inconnu")
    return view


@router.delete(
    "/schedules/{job_id}",
    tags=["plannings"],
    summary="Annuler une génération",
    description="Demande l'arrêt du job. Sans effet sur un job déjà terminé. La recherche "
    "s'arrête en quelques millisecondes ; le statut passe alors à `cancelled`.",
    responses=_NOT_FOUND,
)
def cancel_schedule(job_id: str, jobs: Jobs) -> JobView:
    jobs.cancel(job_id)
    view = jobs.view(job_id)
    if view is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job inconnu")
    return view
