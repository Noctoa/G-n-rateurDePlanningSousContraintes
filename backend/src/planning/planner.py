"""Point d'entrée « métier » : planifier un tournoi et, en cas d'échec, expliquer pourquoi.

pré-vérifications ──échec──▶ INFEASIBLE (prouvé, sans recherche)
      │ ok
      ▼
backtracking ──solution──▶ recuit simulé (contraintes souples) ──▶ FEASIBLE
      │      ──timeout───▶ UNKNOWN (rien n'est prouvé)
      │ épuisé
      ▼
filtre par suppression ──▶ INFEASIBLE + sous-ensemble de contraintes en conflit
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace

from planning.checker import validate
from planning.diagnosis import (
    Diagnosis,
    Feasibility,
    explain_conflict,
    find_conflict,
    precheck,
)
from planning.domain.fixtures import generate_matches
from planning.domain.models import Match, Schedule, Tournament
from planning.optimizer import AnnealingOptions, AnnealingResult, anneal
from planning.solver.backtracking import SolveResult, SolveStatus, StopCallback
from planning.solver.guided import solve_guided
from planning.solver.tournament import build_problem, to_schedule

logger = logging.getLogger(__name__)


@dataclass
class PlanningReport:
    matches: list[Match]
    result: SolveResult | None
    """`None` si une pré-vérification a conclu sans lancer la recherche."""
    diagnosis: Diagnosis
    optimization: AnnealingResult | None = None
    """Recuit simulé appliqué au planning trouvé ; `result.assignment` est alors le planning
    optimisé (l'initial, celui du backtracking, n'est gardé qu'à travers son score)."""


def plan(
    tournament: Tournament,
    timeout_seconds: float | None = 10.0,
    conflict_budget_seconds: float = 20.0,
    should_stop: StopCallback | None = None,
    optimization_seconds: float = 0.0,
    annealing: AnnealingOptions | None = None,
    reference: Schedule | None = None,
) -> PlanningReport:
    """`should_stop` permet d'annuler depuis un autre thread (cf. l'API et ses jobs).

    `optimization_seconds > 0` : le planning trouvé est ensuite amélioré par recuit simulé
    pendant au plus cette durée. Annuler pendant l'optimisation garde le meilleur planning
    obtenu jusque-là (il est valide). `annealing` remplace les réglages par défaut.

    `reference` (re-planification) : planning précédent. Le backtracking essaie d'abord
    l'ancienne place de chaque match, et le recuit minimise S6 (matchs déplacés). Les
    matchs inconnus du tournoi actuel sont ignorés.
    """
    matches = generate_matches(tournament)

    conflicts = precheck(tournament, matches)
    if conflicts:
        return PlanningReport(
            matches,
            None,
            Diagnosis(
                feasibility=Feasibility.INFEASIBLE,
                summary="Aucun planning ne peut respecter toutes les règles obligatoires "
                "(détecté avant la recherche).",
                conflicts=conflicts,
            ),
        )

    preferred = (
        {a.match_id: (a.slot_id, a.field_id) for a in reference.assignments} if reference else None
    )
    result = solve_guided(tournament, matches, timeout_seconds, should_stop, preferred, reference)

    optimization = None
    if result.status is SolveStatus.SOLVED:
        diagnosis = Diagnosis(
            feasibility=Feasibility.FEASIBLE,
            summary="Planning trouvé : toutes les règles obligatoires sont respectées.",
        )
        assert result.assignment is not None
        if optimization_seconds > 0 and not (should_stop is not None and should_stop()):
            options = replace(
                annealing or AnnealingOptions(), time_limit_seconds=optimization_seconds
            )
            optimization = anneal(
                tournament, matches, result.assignment, options, should_stop, reference
            )
            # Filet de sécurité : le recuit ne doit jamais rendre un planning invalide. Si
            # c'était le cas (bug), on garde le planning du backtracking plutôt que d'échouer.
            if validate(tournament, to_schedule(optimization.assignment), matches):
                logger.error("recuit simulé : planning invalide ignoré (%s)", tournament.name)
                optimization = None
            else:
                result.assignment = optimization.assignment
    elif result.status is SolveStatus.CANCELLED:
        diagnosis = Diagnosis(
            feasibility=Feasibility.UNKNOWN,
            summary="Recherche annulée avant d'avoir trouvé un planning.",
        )
    elif result.status is SolveStatus.TIMEOUT:
        diagnosis = Diagnosis(
            feasibility=Feasibility.UNKNOWN,
            summary=f"Aucun planning trouvé en {timeout_seconds} s. Cela ne prouve pas qu'il "
            "n'en existe pas : la recherche n'a pas eu le temps d'explorer toutes les "
            "possibilités. Essayez un délai plus long ou assouplissez certaines règles.",
        )
    else:
        core, minimal = find_conflict(
            build_problem(tournament, matches, reference),
            budget_seconds=conflict_budget_seconds,
            should_stop=should_stop,
        )
        diagnosis = Diagnosis(
            feasibility=Feasibility.INFEASIBLE,
            summary="Aucun planning ne peut respecter toutes les règles obligatoires "
            "(prouvé par une recherche exhaustive).",
            conflicts=[explain_conflict(core, minimal)],
            minimal=minimal,
        )
    return PlanningReport(matches, result, diagnosis, optimization)
