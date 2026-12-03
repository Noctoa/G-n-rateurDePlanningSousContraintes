"""Score d'un planning : contraintes souples S1 à S6 (définitions : docs/constraints.md).

    score = Σ poids(Si) × pénalité(Si)        (plus bas = meilleur, 0 = parfait)

Le score ne regarde que les préférences : il suppose le planning valide pour les contraintes
dures (cf. `checker.validate`). Chaque contrainte renvoie, en plus de sa pénalité, le détail
de ce qui la cause (équipe, terrain ou créneau concerné, matchs en cause), pour pouvoir
expliquer pourquoi un planning est meilleur qu'un autre.

Comme le checker, ce module relit directement le tournoi et le planning, sans le solveur.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import date, timedelta
from itertools import pairwise
from math import ceil, floor

from pydantic import BaseModel, Field

from planning.constraints.catalog import SoftConstraintId as S
from planning.domain.fixtures import generate_matches, locked_matches
from planning.domain.models import Match, Schedule, Slot, Tournament

NAMES: dict[S, str] = {
    S.PREFERRED_SLOTS: "Créneaux préférés",
    S.FIELD_BALANCE: "Équilibrage des terrains",
    S.AVOID_LATE_SLOTS: "Éviter les créneaux tardifs",
    S.SPREAD_OVER_DAYS: "Étaler sur les jours",
    S.LONG_WAIT: "Éviter les longues attentes",
    S.STABILITY: "Changer le moins possible",
}

LONG_WAIT_THRESHOLD = timedelta(hours=3)

MOVED_SLOT = 2
"""S6 : pénalité d'un match changé de créneau (les équipes doivent changer d'horaire)."""
MOVED_FIELD = 1
"""S6 : pénalité d'un match resté au même créneau mais changé de terrain."""


def moved_penalty(before: tuple[str, str], after: tuple[str, str]) -> int:
    """Pénalité S6 d'un match placé en `after` (créneau, terrain) alors qu'il était en `before`."""
    if before[0] != after[0]:
        return MOVED_SLOT
    return MOVED_FIELD if before[1] != after[1] else 0


_DAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]


class PenaltyDetail(BaseModel):
    """Une cause de pénalité, lisible par l'utilisateur."""

    subject: str = Field(description="Équipe, terrain ou créneau concerné (identifiant).")
    penalty: float = Field(description="Part de la pénalité de la contrainte due à cette cause.")
    message: str
    matches: list[str] = []


class ConstraintScore(BaseModel):
    id: S
    name: str
    weight: int = Field(description="0 = contrainte désactivée (pénalité affichée, coût nul).")
    penalty: int = Field(description="Pénalité brute, indépendante du poids.")
    cost: int = Field(description="`weight × penalty` : contribution au score total.")
    details: list[PenaltyDetail] = []


class ScoreReport(BaseModel):
    total: int = Field(description="Somme pondérée des pénalités. Plus bas = meilleur.")
    constraints: list[ConstraintScore]


# --- Contexte commun ----------------------------------------------------------------------


class _Placed:
    """Le planning relu : chaque match placé avec son créneau et son terrain."""

    def __init__(
        self,
        tournament: Tournament,
        schedule: Schedule,
        matches: list[Match],
        reference: Schedule | None = None,
    ) -> None:
        self.tournament = tournament
        self.reference = {
            a.match_id: (a.slot_id, a.field_id) for a in (reference or Schedule()).assignments
        }
        self.locked = set(locked_matches(tournament, matches))
        slots = {s.id: s for s in tournament.slots}
        by_id = {m.id: m for m in matches}
        self.items: list[tuple[Match, Slot, str]] = [
            (by_id[a.match_id], slots[a.slot_id], a.field_id)
            for a in schedule.assignments
            if a.match_id in by_id and a.slot_id in slots
        ]
        self.by_team: dict[str, list[tuple[Match, Slot]]] = defaultdict(list)
        for match, slot, _ in self.items:
            for team in match.teams:
                self.by_team[team].append((match, slot))
        for own in self.by_team.values():
            own.sort(key=lambda ms: ms[1].starts_at)
        self.days = sorted({s.day for s in tournament.slots})
        self._names = {t.id: t.name for t in tournament.teams}

    def team(self, team_id: str) -> str:
        return self._names.get(team_id, team_id)

    def label(self, match: Match) -> str:
        if not match.resolved and match.label:
            return match.label
        return f"{self.team(match.home)} – {self.team(match.away)}"


def _day(d: date) -> str:
    return f"{_DAYS[d.weekday()]} {d:%d/%m}"


def _duration(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return f"{h} h {m:02d}" if m else f"{h} h"


def _number(x: float) -> str:
    return f"{round(x, 2):g}".replace(".", ",")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n > 1 else ''}"


# --- S1 à S5 ------------------------------------------------------------------------------

_Result = tuple[int, list[PenaltyDetail]]


def _preferred_slots(p: _Placed) -> _Result:
    details = []
    for team in p.tournament.teams:
        if not team.preferred_slots:
            continue
        preferred = set(team.preferred_slots)
        own = p.by_team.get(team.id, [])
        outside = [m for m, s in own if s.id not in preferred]
        if outside:
            details.append(
                PenaltyDetail(
                    subject=team.id,
                    penalty=len(outside),
                    message=f"{team.name} : {_plural(len(outside), 'match')} sur {len(own)} "
                    "hors de ses créneaux préférés.",
                    matches=[m.id for m in outside],
                )
            )
    return sum(int(d.penalty) for d in details), details


def _field_balance(p: _Placed) -> _Result:
    fields = p.tournament.fields
    load = Counter(field_id for _, _, field_id in p.items)
    mean = len(p.items) / len(fields)
    details = []
    total = 0.0
    for venue in fields:
        gap = abs(load[venue.id] - mean)
        total += gap
        if gap > 0:
            details.append(
                PenaltyDetail(
                    subject=venue.id,
                    penalty=round(gap, 2),
                    message=f"{venue.name} : {_plural(load[venue.id], 'match')} pour une "
                    f"moyenne de {_number(mean)} par terrain (écart {_number(gap)}).",
                )
            )
    return floor(total + 0.5 + 1e-9), details


def _avoid_late_slots(p: _Placed) -> _Result:
    last: dict[date, Slot] = {}
    for slot in p.tournament.slots:
        if slot.day not in last or slot.starts_at > last[slot.day].starts_at:
            last[slot.day] = slot
    late: dict[str, list[Match]] = defaultdict(list)
    for match, slot, _ in p.items:
        if last[slot.day].id == slot.id:
            late[slot.id].append(match)
    details = []
    for slot in sorted(last.values(), key=lambda s: s.starts_at):
        ms = late.get(slot.id)
        if not ms:
            continue
        details.append(
            PenaltyDetail(
                subject=slot.id,
                penalty=len(ms),
                message=f"{_plural(len(ms), 'match')} à {slot.start:%H:%M}, dernier créneau "
                f"du {_day(slot.day)} : " + ", ".join(p.label(m) for m in ms) + ".",
                matches=[m.id for m in ms],
            )
        )
    return sum(len(ms) for ms in late.values()), details


def _spread_over_days(p: _Placed) -> _Result:
    n_days = len(p.days)
    details = []
    for team in p.tournament.teams:
        own = p.by_team.get(team.id, [])
        if not own:
            continue
        quota = ceil(len(own) / n_days)
        per_day: dict[date, list[Match]] = defaultdict(list)
        for m, s in own:
            per_day[s.day].append(m)
        for day, ms in sorted(per_day.items()):
            excess = len(ms) - quota
            if excess > 0:
                details.append(
                    PenaltyDetail(
                        subject=team.id,
                        penalty=excess,
                        message=f"{team.name} : {_plural(len(ms), 'match')} le {_day(day)}, "
                        f"pour {quota} au plus si ses {len(own)} matchs étaient étalés sur "
                        f"{_plural(n_days, 'jour')}.",
                        matches=[m.id for m in ms],
                    )
                )
    return sum(int(d.penalty) for d in details), details


def _long_wait(p: _Placed) -> _Result:
    details = []
    for team in p.tournament.teams:
        for (m1, s1), (m2, s2) in pairwise(p.by_team.get(team.id, [])):
            if s1.day != s2.day:
                continue
            wait = s2.starts_at - s1.ends_at
            if wait <= LONG_WAIT_THRESHOLD:
                continue
            hours = ceil((wait - LONG_WAIT_THRESHOLD) / timedelta(hours=1))
            minutes = int(wait.total_seconds() // 60)
            details.append(
                PenaltyDetail(
                    subject=team.id,
                    penalty=hours,
                    message=f"{team.name} : {_duration(minutes)} d'attente le "
                    f"{_day(s1.day)} entre {s1.ends_at:%H:%M} et {s2.start:%H:%M}.",
                    matches=[m1.id, m2.id],
                )
            )
    return sum(int(d.penalty) for d in details), details


def _stability(p: _Placed) -> _Result:
    """S6 : chaque match déplacé par rapport au planning de référence (s'il y en a un).

    Les matchs verrouillés ne comptent pas : leur place est imposée, pas choisie.
    """
    details = []
    for match, slot, field_id in p.items:
        before = p.reference.get(match.id)
        if before is None or match.id in p.locked:
            continue
        penalty = moved_penalty(before, (slot.id, field_id))
        if penalty == 0:
            continue
        what = "change de créneau" if penalty == MOVED_SLOT else "change de terrain"
        details.append(
            PenaltyDetail(
                subject=match.id,
                penalty=penalty,
                message=f"{p.label(match)} {what} : {before[0]} sur {before[1]} → "
                f"{slot.id} sur {field_id}.",
                matches=[match.id],
            )
        )
    return sum(int(d.penalty) for d in details), details


_RULES: dict[S, Callable[[_Placed], _Result]] = {
    S.PREFERRED_SLOTS: _preferred_slots,
    S.FIELD_BALANCE: _field_balance,
    S.AVOID_LATE_SLOTS: _avoid_late_slots,
    S.SPREAD_OVER_DAYS: _spread_over_days,
    S.LONG_WAIT: _long_wait,
    S.STABILITY: _stability,
}


def score(
    tournament: Tournament,
    schedule: Schedule,
    matches: list[Match] | None = None,
    reference: Schedule | None = None,
) -> ScoreReport:
    """Score pondéré du planning, avec les poids du tournoi (`effective_weights`).

    `reference` : planning précédent, pour S6 (sans référence, S6 vaut 0).
    """
    placed = _Placed(
        tournament,
        schedule,
        generate_matches(tournament) if matches is None else matches,
        reference,
    )
    weights = tournament.effective_weights
    constraints = []
    for cid, rule in _RULES.items():
        penalty, details = rule(placed)
        constraints.append(
            ConstraintScore(
                id=cid,
                name=NAMES[cid],
                weight=weights[cid],
                penalty=penalty,
                cost=weights[cid] * penalty,
                details=details,
            )
        )
    return ScoreReport(total=sum(c.cost for c in constraints), constraints=constraints)
