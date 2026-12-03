"""Modèle métier d'un tournoi : ce qu'on planifie et dans quel cadre.

On planifie des **matchs** (qui joue contre qui) sur des couples **(créneau, terrain)**.
Ce module ne contient que des données et leur validation *structurelle* (références
existantes, identifiants uniques, valeurs cohérentes). Savoir si un planning respectant
toutes les règles existe est le travail du solveur, pas de la validation.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from itertools import pairwise
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, model_validator

from planning.constraints.catalog import DEFAULT_WEIGHTS, SoftConstraintId

Identifier = Annotated[
    str,
    Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9_-]+$",
        description="Identifiant unique (lettres, chiffres, '-' et '_').",
    ),
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Team(_Model):
    """Une équipe participante."""

    id: Identifier
    name: str = Field(min_length=1)
    pool: str | None = Field(
        default=None,
        description="Poule de l'équipe. Si une équipe a une poule, toutes doivent en avoir une.",
    )
    unavailable_slots: list[str] = Field(
        default_factory=list, description="Créneaux où l'équipe ne peut pas jouer (dur)."
    )
    preferred_slots: list[str] = Field(
        default_factory=list, description="Créneaux où l'équipe préfère jouer (souple)."
    )


class Venue(_Model):
    """Un terrain. Nommé `Venue` côté Python pour ne pas masquer `pydantic.Field`."""

    id: Identifier
    name: str = Field(min_length=1)
    unavailable_slots: list[str] = Field(
        default_factory=list, description="Créneaux où le terrain est indisponible (dur)."
    )


class Slot(_Model):
    """Un créneau horaire : un jour, une heure de début, une durée.

    `min_matches` / `max_matches` sont les quotas du créneau (tous terrains confondus).
    """

    id: Identifier
    day: date
    start: time
    duration_minutes: int = Field(gt=0, le=24 * 60)
    min_matches: int = Field(default=0, ge=0)
    max_matches: int | None = Field(default=None, ge=0)

    @property
    def starts_at(self) -> datetime:
        return datetime.combine(self.day, self.start)

    @property
    def ends_at(self) -> datetime:
        return self.starts_at + timedelta(minutes=self.duration_minutes)

    def overlaps(self, other: Slot) -> bool:
        return self.starts_at < other.ends_at and other.starts_at < self.ends_at

    @model_validator(mode="after")
    def _check_quotas(self) -> Self:
        if self.max_matches is not None and self.min_matches > self.max_matches:
            raise ValueError(
                f"créneau {self.id!r} : min_matches ({self.min_matches}) "
                f"> max_matches ({self.max_matches})"
            )
        return self


class Incompatibility(_Model):
    """Deux équipes qui ne doivent jamais jouer en même temps (staff ou joueurs partagés…)."""

    teams: tuple[str, str]
    reason: str | None = None


class LockedMatch(_Model):
    """Un match fixé à l'avance (contrainte dure H10), par exemple déjà annoncé au public.

    Le match est désigné par ses deux équipes (dans n'importe quel ordre) et, en aller-retour,
    par la manche : cette désignation reste valable si les identifiants `M001`… changent.
    """

    teams: tuple[str, str]
    leg: int = Field(default=1, ge=1, le=2, description="1 = aller, 2 = retour.")
    slot_id: str
    field_id: str | None = Field(
        default=None, description="Terrain imposé ; absent = n'importe quel terrain du créneau."
    )

    @property
    def key(self) -> tuple[frozenset[str], int]:
        return frozenset(self.teams), self.leg

    def describe(self) -> str:
        where = self.slot_id + (f" sur {self.field_id}" if self.field_id else "")
        return f"{self.teams[0]}–{self.teams[1]}{' (retour)' if self.leg == 2 else ''} à {where}"


class TournamentFormat(StrEnum):
    ROUND_ROBIN = "round_robin"
    """Chaque équipe rencontre une fois chaque autre équipe (de sa poule)."""
    DOUBLE_ROUND_ROBIN = "double_round_robin"
    """Aller-retour : chaque rencontre est jouée deux fois, domicile/extérieur inversés."""


class Knockout(_Model):
    """Phase finale à élimination directe, après les poules (#19).

    Les `qualifiers_per_pool` premiers de chaque poule sont qualifiés. Le tableau croise
    les poules : les 1ers rencontrent les derniers qualifiés (1A–2B, 1B–2A…).
    """

    qualifiers_per_pool: int = Field(
        default=2, ge=1, description="Qualifiés par poule ; le total doit être 2, 4, 8, 16…"
    )
    third_place: bool = Field(
        default=False, description="Petite finale entre les perdants des demi-finales."
    )


class MatchResult(_Model):
    """Score d'un match joué. En phase finale, pas de match nul : tirs au but compris."""

    match_id: str
    home_score: NonNegativeInt
    away_score: NonNegativeInt


class Rules(_Model):
    """Paramètres des contraintes dures globales."""

    min_rest_minutes: int = Field(
        default=0,
        ge=0,
        description="Repos minimum d'une équipe entre la fin d'un match et le début du suivant.",
    )
    max_matches_per_team_per_day: int | None = Field(default=None, ge=1)


class Tournament(_Model):
    """Données d'entrée complètes d'un tournoi à planifier."""

    json_schema: str | None = Field(
        default=None,
        alias="$schema",
        description="Chemin du JSON Schema (autocomplétion dans l'éditeur), ignoré sinon.",
    )
    name: str = Field(min_length=1)
    description: str | None = None
    format: TournamentFormat = TournamentFormat.ROUND_ROBIN
    teams: list[Team] = Field(min_length=2)
    fields: list[Venue] = Field(min_length=1, description="Terrains disponibles.")
    slots: list[Slot] = Field(min_length=1)
    incompatibilities: list[Incompatibility] = Field(default_factory=list)
    rules: Rules = Field(default_factory=Rules)
    locked_matches: list[LockedMatch] = Field(
        default_factory=list,
        description="Matchs fixés à un créneau (et éventuellement un terrain) : contrainte dure "
        "H10, utilisée pour re-planifier sans toucher à ce qui est déjà annoncé.",
    )
    knockout: Knockout | None = Field(
        default=None, description="Phase finale à élimination directe après les poules."
    )
    results: list[MatchResult] = Field(
        default_factory=list,
        description="Scores saisis : ils classent les poules et remplissent le tableau final.",
    )
    weights: dict[SoftConstraintId, NonNegativeInt] = Field(
        default_factory=dict,
        description="Poids des contraintes souples (S1…S5). Les poids absents prennent leur "
        "valeur par défaut ; 0 désactive la contrainte.",
    )

    # --- accès pratiques -------------------------------------------------------------

    @property
    def effective_weights(self) -> dict[SoftConstraintId, int]:
        return {**DEFAULT_WEIGHTS, **self.weights}

    @property
    def pools(self) -> dict[str | None, list[Team]]:
        """Équipes regroupées par poule (clé `None` si pas de poules), dans l'ordre d'entrée."""
        result: dict[str | None, list[Team]] = {}
        for team in self.teams:
            result.setdefault(team.pool, []).append(team)
        return result

    def team(self, team_id: str) -> Team:
        return next(t for t in self.teams if t.id == team_id)

    def slot(self, slot_id: str) -> Slot:
        return next(s for s in self.slots if s.id == slot_id)

    # --- validation structurelle -----------------------------------------------------

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        errors: list[str] = []

        for label, ids in (
            ("d'équipe", [t.id for t in self.teams]),
            ("de terrain", [f.id for f in self.fields]),
            ("de créneau", [s.id for s in self.slots]),
        ):
            duplicates = sorted(i for i, n in Counter(ids).items() if n > 1)
            if duplicates:
                errors.append(f"identifiant(s) {label} en double : {', '.join(duplicates)}")

        slot_ids = {s.id for s in self.slots}
        team_ids = {t.id for t in self.teams}

        for team in self.teams:
            for attr in ("unavailable_slots", "preferred_slots"):
                unknown = sorted(set(getattr(team, attr)) - slot_ids)
                if unknown:
                    errors.append(
                        f"équipe {team.id!r} : {attr} référence des créneaux inconnus : "
                        f"{', '.join(unknown)}"
                    )
        for venue in self.fields:
            unknown = sorted(set(venue.unavailable_slots) - slot_ids)
            if unknown:
                errors.append(
                    f"terrain {venue.id!r} : unavailable_slots référence des créneaux inconnus : "
                    f"{', '.join(unknown)}"
                )

        for inc in self.incompatibilities:
            a, b = inc.teams
            if a == b:
                errors.append(f"incompatibilité d'une équipe avec elle-même : {a!r}")
            for t in (a, b):
                if t not in team_ids:
                    errors.append(f"incompatibilité : équipe inconnue {t!r}")

        pools = [t.pool for t in self.teams]
        if any(p is not None for p in pools):
            if any(p is None for p in pools):
                errors.append("poules : certaines équipes ont une poule et d'autres non")
            else:
                small = sorted(p for p, n in Counter(pools).items() if p is not None and n < 2)
                if small:
                    errors.append(f"poule(s) avec moins de 2 équipes : {', '.join(small)}")

        errors += self._lock_errors(slot_ids, team_ids)
        errors += self._knockout_errors()

        ordered = sorted(self.slots, key=lambda s: s.starts_at)
        for prev, nxt in pairwise(ordered):
            if prev.overlaps(nxt):
                errors.append(f"les créneaux {prev.id!r} et {nxt.id!r} se chevauchent")

        if errors:
            raise ValueError("tournoi invalide :\n- " + "\n- ".join(errors))
        errors = self._result_errors()
        if errors:
            raise ValueError("tournoi invalide :\n- " + "\n- ".join(errors))
        return self

    def _knockout_errors(self) -> list[str]:
        if self.knockout is None:
            return []
        errors = []
        q = self.knockout.qualifiers_per_pool
        sizes = {pool: len(teams) for pool, teams in self.pools.items()}
        small = sorted(str(p) if p is not None else "unique" for p, n in sizes.items() if n < q)
        if small:
            errors.append(
                f"phase finale : {q} qualifiés par poule, mais la poule {', '.join(small)} "
                "n'a pas assez d'équipes"
            )
        size = q * len(sizes)
        if size < 2 or size & (size - 1):
            errors.append(
                f"phase finale : {size} qualifié(s) au total ({len(sizes)} poule(s) × {q}) ; "
                "il en faut 2, 4, 8, 16… pour un tableau à élimination directe"
            )
        elif self.knockout.third_place and size < 4:
            errors.append("phase finale : pas de petite finale sans demi-finales")
        return errors

    def _result_errors(self) -> list[str]:
        if not self.results:
            return []
        from planning.domain.fixtures import generate_matches  # import circulaire sinon

        known = {m.id: m for m in generate_matches(self)}
        errors = []
        seen: set[str] = set()
        for r in self.results:
            if r.match_id in seen:
                errors.append(f"résultat : le match {r.match_id!r} a plusieurs scores")
            seen.add(r.match_id)
            match = known.get(r.match_id)
            if match is None:
                errors.append(f"résultat : match inconnu {r.match_id!r}")
            elif match.stage is MatchStage.KNOCKOUT:
                if not match.resolved:
                    errors.append(
                        f"résultat : {match.label} n'a pas encore ses deux équipes "
                        "(résultats des tours précédents manquants)"
                    )
                elif r.home_score == r.away_score:
                    errors.append(
                        f"résultat : {match.label} à élimination directe ne peut pas finir "
                        "sur un nul (comptez les tirs au but)"
                    )
        return errors

    def _lock_errors(self, slot_ids: set[str], team_ids: set[str]) -> list[str]:
        errors: list[str] = []
        field_ids = {f.id for f in self.fields}
        pool_of = {t.id: t.pool for t in self.teams}
        seen: set[tuple[frozenset[str], int]] = set()
        cells: set[tuple[str, str]] = set()
        for lock in self.locked_matches:
            label = f"match verrouillé {lock.describe()}"
            a, b = lock.teams
            unknown = [t for t in (a, b) if t not in team_ids]
            if unknown:
                errors.append(f"{label} : équipe inconnue {', '.join(map(repr, unknown))}")
            elif a == b:
                errors.append(f"{label} : une équipe ne joue pas contre elle-même")
            elif pool_of[a] != pool_of[b]:
                errors.append(f"{label} : les deux équipes ne sont pas dans la même poule")
            if lock.leg == 2 and self.format is not TournamentFormat.DOUBLE_ROUND_ROBIN:
                errors.append(f"{label} : pas de match retour hors aller-retour")
            if lock.slot_id not in slot_ids:
                errors.append(f"{label} : créneau inconnu {lock.slot_id!r}")
            if lock.field_id is not None and lock.field_id not in field_ids:
                errors.append(f"{label} : terrain inconnu {lock.field_id!r}")
            if lock.key in seen:
                errors.append(f"{label} : ce match est verrouillé plusieurs fois")
            seen.add(lock.key)
            if lock.field_id is not None:
                cell = (lock.slot_id, lock.field_id)
                if cell in cells:
                    errors.append(f"{label} : un autre match est déjà verrouillé sur cette case")
                cells.add(cell)
        return errors


class MatchStage(StrEnum):
    POOL = "pool"
    KNOCKOUT = "knockout"


PLACEHOLDER = "?"
"""Préfixe des équipes encore inconnues d'un match de phase finale (`?KO-SF1-1`). Il ne
peut pas apparaître dans un identifiant d'équipe : aucune collision possible."""


class Match(_Model):
    """Une rencontre à placer. C'est une *variable* du CSP."""

    id: Identifier
    home: str
    away: str
    round: int = Field(
        ge=1,
        description="Journée théorique (méthode du cercle) ; en phase finale, numéro du tour.",
    )
    leg: int = Field(default=1, ge=1, le=2, description="1 = aller, 2 = retour.")
    pool: str | None = None
    stage: MatchStage = MatchStage.POOL
    label: str | None = Field(
        default=None, description="Phase finale : « Quart de finale 1 », « Finale »…"
    )
    sources: tuple[str, str] | None = Field(
        default=None,
        description="Phase finale : d'où viennent les deux équipes (« 1er poule A », "
        "« Vainqueur Quart de finale 1 »).",
    )
    after: list[str] = Field(
        default_factory=list,
        description="Matchs qui doivent être terminés (repos compris) avant celui-ci : H11.",
    )
    candidates: list[str] = Field(
        default_factory=list,
        description="Phase finale : équipes qui peuvent encore jouer ce match. H6 les compte "
        "toutes (au plus un match par tour) : le planning reste valide quels que soient les "
        "résultats des poules.",
    )

    @property
    def teams(self) -> tuple[str, str]:
        return (self.home, self.away)

    @property
    def resolved(self) -> bool:
        """Les deux équipes sont connues (toujours vrai en poule)."""
        return not (self.home.startswith(PLACEHOLDER) or self.away.startswith(PLACEHOLDER))

    @property
    def possible_teams(self) -> tuple[str, ...]:
        """Les équipes qui peuvent jouer ce match : ses deux équipes en poule, ses
        `candidates` en phase finale. H3 et H6 portent sur elles : le planning reste valide
        quels que soient les résultats."""
        return tuple(self.candidates) if self.stage is MatchStage.KNOCKOUT else self.teams

    @property
    def known_teams(self) -> tuple[str, ...]:
        """Les équipes déjà connues du match (0, 1 ou 2)."""
        return tuple(t for t in self.teams if not t.startswith(PLACEHOLDER))


class Assignment(_Model):
    """Placement d'un match : la *valeur* affectée à une variable du CSP."""

    match_id: str
    slot_id: str
    field_id: str


class Schedule(_Model):
    """Un planning (complet ou partiel) : la liste des placements."""

    assignments: list[Assignment] = Field(default_factory=list)
