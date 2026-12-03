"""Explicabilité (#17) : pourquoi ce match est placé ici, et pas ailleurs.

Pour un match du planning, on essaie chaque case (créneau × terrain) :

- case libre : le match y est déplacé ;
- case occupée par un autre match : les deux matchs échangent leurs places.

Le **vérificateur indépendant** (`checker.validate`) décide si le planning obtenu respecte
les contraintes dures : une case est interdite si le déplacement crée au moins une violation
absente du planning actuel. Pour une case autorisée, `scoring.score` donne le delta de score
souple, contrainte par contrainte. Rien ne vient du solveur : l'explication reste juste même
pour un planning importé ou retouché à la main.
"""

from __future__ import annotations

from collections import Counter
from typing import Literal

from pydantic import BaseModel, Field

from planning.checker import Violation, validate
from planning.constraints.catalog import HardConstraintId as H
from planning.constraints.catalog import SoftConstraintId as S
from planning.domain.fixtures import generate_matches, locked_matches
from planning.domain.models import Assignment, Match, Schedule, Tournament
from planning.scoring import ScoreReport, score

_DAYS = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]

SHORT_NAMES: dict[H, str] = {
    H.FIELD_CAPACITY: "terrain occupé",
    H.TEAM_ONE_MATCH_PER_SLOT: "équipe déjà occupée",
    H.TEAM_UNAVAILABLE: "équipe indisponible",
    H.FIELD_UNAVAILABLE: "terrain indisponible",
    H.MIN_REST: "repos insuffisant",
    H.MAX_MATCHES_PER_DAY: "trop de matchs dans la journée",
    H.INCOMPATIBLE_TEAMS: "équipes incompatibles",
    H.SLOT_QUOTA_MAX: "créneau complet",
    H.SLOT_QUOTA_MIN: "créneau trop peu rempli",
    H.LOCKED_MATCH: "match verrouillé",
    H.PRECEDENCE: "ordre de la phase finale",
}


class Reason(BaseModel):
    constraint: H | None = Field(
        description="Contrainte dure en cause (`None` : planning mal formé)."
    )
    message: str = Field(description="Une ligne, lisible par l'utilisateur.")


class ScoreDelta(BaseModel):
    id: S
    name: str
    delta: int = Field(description="Variation du coût de la contrainte (négatif = mieux).")


class CellOption(BaseModel):
    slot_id: str
    field_id: str
    status: Literal["current", "allowed", "forbidden"]
    swap_with: str | None = Field(
        default=None, description="Match qui occupe la case : les deux échangeraient leurs places."
    )
    reasons: list[Reason] = Field(default=[], description="Pourquoi la case est interdite.")
    score_delta: int | None = Field(
        default=None, description="Case autorisée : variation du score total (négatif = mieux)."
    )
    score_details: list[ScoreDelta] = Field(
        default=[], description="Contraintes souples dont le coût change."
    )


class MatchExplanation(BaseModel):
    match_id: str
    current: Assignment
    score: int = Field(description="Score total du planning actuel.")
    summary: str = Field(description="Pourquoi ce match est à cette place, en une phrase.")
    allowed: int
    forbidden: int
    forbidden_by: dict[H, int] = Field(
        default={}, description="Nombre de cases interdites par contrainte (première raison)."
    )
    options: list[CellOption] = Field(
        description="Toutes les cases, dans l'ordre chronologique puis des terrains."
    )


class _Context:
    def __init__(self, tournament: Tournament, matches: list[Match]) -> None:
        self.tournament = tournament
        self.matches = {m.id: m for m in matches}
        self.slots = {s.id: s for s in tournament.slots}
        self.teams = {t.id: t for t in tournament.teams}
        self.fields = {f.id: f for f in tournament.fields}

    def slot(self, slot_id: str) -> str:
        s = self.slots.get(slot_id)
        return f"{_DAYS[s.day.weekday()]} {s.start:%H:%M}" if s else slot_id

    def team(self, team_id: str) -> str:
        t = self.teams.get(team_id)
        return t.name if t else team_id

    def field(self, field_id: str) -> str:
        f = self.fields.get(field_id)
        return f.name if f else field_id

    def match(self, match_id: str) -> str:
        m = self.matches.get(match_id)
        if m is None:
            return match_id
        if not m.resolved and m.label:
            return m.label
        return f"{self.team(m.home)} – {self.team(m.away)}"


def _shared_team(ctx: _Context, moved: list[str], v: Violation) -> str | None:
    teams = [set(ctx.matches[m].teams) for m in v.matches if m in ctx.matches]
    common = set.intersection(*teams) if teams else set()
    own = {t for m in moved if m in ctx.matches for t in ctx.matches[m].teams}
    found = sorted(common & own) or sorted(common)
    return found[0] if found else None


# Ordre d'affichage des raisons : la plus parlante d'abord.
_PRIORITY = [
    H.LOCKED_MATCH,
    H.PRECEDENCE,
    H.TEAM_UNAVAILABLE,
    H.FIELD_UNAVAILABLE,
    H.TEAM_ONE_MATCH_PER_SLOT,
    H.INCOMPATIBLE_TEAMS,
    H.MAX_MATCHES_PER_DAY,
    H.MIN_REST,
    H.SLOT_QUOTA_MAX,
    H.SLOT_QUOTA_MIN,
    H.FIELD_CAPACITY,
]


def _reason(
    ctx: _Context, moved: list[str], v: Violation, placement: dict[str, Assignment]
) -> tuple[Reason, tuple[str, ...]]:
    """Traduit une violation du checker en une ligne avec des noms, sans identifiants.

    Renvoie aussi une clé de dédoublonnage : « Lions joue déjà X à cet horaire » rend
    inutile « Lions n'aurait que 0 min de repos avec X ».
    """
    c = v.constraint
    others = [m for m in v.matches if m not in moved]
    team = _shared_team(ctx, moved, v)
    msg = v.message
    key: tuple[str, ...] = (msg,)
    if c is H.TEAM_ONE_MATCH_PER_SLOT and team and others:
        msg = f"{ctx.team(team)} joue déjà {ctx.match(others[0])} à cet horaire"
        key = ("pair", team, others[0])
    elif c is H.TEAM_UNAVAILABLE and v.matches and v.matches[0] in placement:
        at = placement[v.matches[0]].slot_id
        busy = [
            t
            for t in ctx.matches[v.matches[0]].possible_teams
            if at in ctx.teams[t].unavailable_slots
        ]
        if busy:
            msg = f"{ctx.team(busy[0])} est indisponible le {ctx.slot(at)}"
    elif c is H.FIELD_UNAVAILABLE and v.matches and v.matches[0] in placement:
        spot = placement[v.matches[0]]
        msg = f"{ctx.field(spot.field_id)} est fermé le {ctx.slot(spot.slot_id)}"
    elif c is H.MIN_REST and team and others and len(v.slots) == 2:
        a, b = sorted((ctx.slots[s] for s in v.slots), key=lambda s: s.starts_at)
        gap = max(0, int((b.starts_at - a.ends_at).total_seconds() // 60))
        rest = ctx.tournament.rules.min_rest_minutes
        other_slot = placement[others[0]].slot_id if others[0] in placement else v.slots[0]
        msg = (
            f"{ctx.team(team)} n'aurait que {gap} min de repos avec {ctx.match(others[0])} "
            f"({ctx.slot(other_slot)}), minimum {rest} min"
        )
        key = ("pair", team, others[0])
    elif c is H.MAX_MATCHES_PER_DAY and team:
        limit = ctx.tournament.rules.max_matches_per_team_per_day
        msg = f"{ctx.team(team)} jouerait {len(v.matches)} matchs ce jour-là (maximum {limit})"
    elif c is H.INCOMPATIBLE_TEAMS and others:
        msg = f"{ctx.match(others[0])} se joue à cet horaire, avec une équipe incompatible"
    elif c is H.SLOT_QUOTA_MAX and v.slots:
        limit = ctx.slots[v.slots[0]].max_matches
        msg = f"le {ctx.slot(v.slots[0])} est complet ({limit} match(s) maximum)"
    elif c is H.SLOT_QUOTA_MIN and v.slots:
        need = ctx.slots[v.slots[0]].min_matches
        msg = f"le {ctx.slot(v.slots[0])} n'aurait plus ses {need} match(s) minimum"
    elif c is H.PRECEDENCE and len(v.matches) == 2:
        before, after = v.matches
        rest = ctx.tournament.rules.min_rest_minutes
        pause = f" (+ {rest} min de repos)" if rest else ""
        msg = f"{ctx.match(after)} doit attendre la fin de {ctx.match(before)}{pause}"
    elif c is H.LOCKED_MATCH and v.matches:
        msg = f"{ctx.match(v.matches[0])} est verrouillé à sa place"
    elif c is H.FIELD_CAPACITY and others:
        msg = f"le terrain est déjà pris par {ctx.match(others[0])}"
    return Reason(constraint=c, message=msg), key


def _reasons(
    ctx: _Context, moved: list[str], violations: list[Violation], placement: dict[str, Assignment]
) -> list[Reason]:
    """Raisons d'une case interdite : sans doublon, la plus parlante d'abord."""
    rank = {c: i for i, c in enumerate(_PRIORITY)}
    ordered = sorted(
        violations, key=lambda v: rank.get(v.constraint, len(rank)) if v.constraint else -1
    )
    out: list[Reason] = []
    seen: set[tuple[str, ...]] = set()
    for v in ordered:
        reason, key = _reason(ctx, moved, v, placement)
        if key not in seen and (reason.message,) not in seen:
            seen |= {key, (reason.message,)}
            out.append(reason)
    return out


def _key(v: Violation) -> tuple[str | None, str]:
    return (v.constraint, v.message)


def _score_details(before: ScoreReport, after: ScoreReport) -> list[ScoreDelta]:
    old = {c.id: c.cost for c in before.constraints}
    return [
        ScoreDelta(id=c.id, name=c.name, delta=c.cost - old[c.id])
        for c in after.constraints
        if c.cost != old[c.id]
    ]


def _plural(n: int, *words: str) -> str:
    """`_plural(2, "autre", "case")` → « 2 autres cases »."""
    s = "s" if n > 1 else ""
    return f"{n} " + " ".join(w + s for w in words)


def _summary(
    ctx: _Context, options: list[CellOption], forbidden_by: Counter[H], locked: bool
) -> str:
    allowed = [o for o in options if o.status == "allowed"]
    if locked:
        return "Ce match est verrouillé : il ne peut pas quitter sa place."
    if not allowed:
        causes = ", ".join(f"{SHORT_NAMES[c]} ({n})" for c, n in forbidden_by.most_common(3))
        return (
            f"C'est la seule place possible : toutes les autres cases sont interdites ({causes})."
        )
    best = min(allowed, key=lambda o: o.score_delta or 0)
    delta = best.score_delta or 0
    where = f"{ctx.slot(best.slot_id)} sur {ctx.field(best.field_id)}"
    if delta < 0:
        return (
            f"Une meilleure place existe : {where} ferait gagner "
            f"{_plural(-delta, 'point')} de score."
        )
    if len(allowed) == 1:
        cost = (
            "donnerait le même score"
            if delta == 0
            else f"coûterait {_plural(delta, 'point')} de plus"
        )
        return f"Meilleure place possible : la seule autre case autorisée, {where}, {cost}."
    if delta == 0:
        ties = sum(o.score_delta == 0 for o in allowed)
        same = "fait aussi bien" if ties == 1 else "font aussi bien"
        return (
            f"Place optimale : aucune des {len(allowed)} autres cases autorisées ne fait mieux, "
            f"{ties} {same} (par exemple {where})."
        )
    return (
        f"Meilleure place possible : les {len(allowed)} autres cases autorisées "
        f"coûteraient toutes au moins {_plural(delta, 'point')} de plus."
    )


def explain_match(
    tournament: Tournament,
    schedule: Schedule,
    match_id: str,
    matches: list[Match] | None = None,
    reference: Schedule | None = None,
) -> MatchExplanation:
    """Explique la place de `match_id` : chaque case alternative, autorisée ou non, et pourquoi.

    Lève `KeyError` si le match n'est pas placé dans `schedule`.
    """
    matches = generate_matches(tournament) if matches is None else matches
    ctx = _Context(tournament, matches)
    placed = {a.match_id: a for a in schedule.assignments}
    current = placed[match_id]
    occupant = {(a.slot_id, a.field_id): a.match_id for a in schedule.assignments}
    baseline = {_key(v) for v in validate(tournament, schedule, matches)}
    base_score = score(tournament, schedule, matches, reference)

    options: list[CellOption] = []
    forbidden_by: Counter[H] = Counter()
    for slot in sorted(tournament.slots, key=lambda s: s.starts_at):
        for f in tournament.fields:
            if (slot.id, f.id) == (current.slot_id, current.field_id):
                options.append(CellOption(slot_id=slot.id, field_id=f.id, status="current"))
                continue
            other = occupant.get((slot.id, f.id))
            moves = {match_id: Assignment(match_id=match_id, slot_id=slot.id, field_id=f.id)}
            if other is not None:
                moves[other] = Assignment(
                    match_id=other, slot_id=current.slot_id, field_id=current.field_id
                )
            candidate = Schedule(
                assignments=[moves.get(a.match_id, a) for a in schedule.assignments]
            )
            new = [v for v in validate(tournament, candidate, matches) if _key(v) not in baseline]
            if new:
                placement = {a.match_id: a for a in candidate.assignments}
                unique = _reasons(ctx, list(moves), new, placement)
                if unique[0].constraint is not None:
                    forbidden_by[unique[0].constraint] += 1
                options.append(
                    CellOption(
                        slot_id=slot.id,
                        field_id=f.id,
                        status="forbidden",
                        swap_with=other,
                        reasons=unique,
                    )
                )
                continue
            after = score(tournament, candidate, matches, reference)
            options.append(
                CellOption(
                    slot_id=slot.id,
                    field_id=f.id,
                    status="allowed",
                    swap_with=other,
                    score_delta=after.total - base_score.total,
                    score_details=_score_details(base_score, after),
                )
            )

    locked = match_id in locked_matches(tournament, matches)
    return MatchExplanation(
        match_id=match_id,
        current=current,
        score=base_score.total,
        summary=_summary(ctx, options, forbidden_by, locked),
        allowed=sum(o.status == "allowed" for o in options),
        forbidden=sum(o.status == "forbidden" for o in options),
        forbidden_by=dict(forbidden_by.most_common()),
        options=options,
    )
