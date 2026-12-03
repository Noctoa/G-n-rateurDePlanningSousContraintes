"""Stratégies Hypothesis et oracle exhaustif, pour les tests de propriété du solveur (#15).

L'oracle ne réutilise rien du solveur. Il énumère toutes les affectations
(match → créneau × terrain) d'un petit tournoi et élague avec le checker indépendant,
appelé sur le planning partiel. Il répond donc à « existe-t-il un planning valide ? »
sans dépendre du code testé. Les tournois générés sont gardés assez petits (≤ 6 matchs,
≤ 8 places) pour que l'énumération reste instantanée.
"""

from __future__ import annotations

from datetime import date, time, timedelta

from hypothesis import strategies as st

from planning.checker import validate
from planning.constraints.catalog import HardConstraintId as H
from planning.domain.models import (
    Assignment,
    Incompatibility,
    LockedMatch,
    Match,
    Rules,
    Schedule,
    Slot,
    Team,
    Tournament,
    TournamentFormat,
    Venue,
)
from planning.generator import GeneratorParams

DAY0 = date(2027, 3, 6)
MAX_PLACES = 10


def _few(draw: st.DrawFn, items: list[str]) -> list[str]:
    """0, 1 ou 2 éléments, le plus souvent aucun : chaque contrainte reste occasionnelle,
    sinon presque tous les tournois tirés seraient insolubles dès la pré-vérification."""
    k = min(len(items), draw(st.sampled_from([0, 0, 0, 1, 1, 2])))
    return sorted(draw(st.permutations(items))[:k])


@st.composite
def tiny_tournaments(draw: st.DrawFn, tight: bool = False) -> Tournament:
    """Petits tournois (≤ 6 matchs, ≤ 10 places) couvrant toutes les contraintes dures, H10
    (match verrouillé) compris.

    `tight=True` : juste assez de créneaux et des règles plus strictes. La plupart passent
    la pré-vérification, mais beaucoup restent insolubles : c'est la recherche qui doit le
    prouver, ce qui exerce le cas le plus délicat (« impossible » ne doit jamais être faux).
    """
    n_teams = draw(st.integers(2, 4))
    double = n_teams <= 3 and draw(st.booleans())
    n_fields = draw(st.integers(1, 2))
    n_days = draw(st.integers(1, 2))
    # Assez de créneaux pour que chaque équipe puisse jouer tous ses matchs (sinon presque
    # tout serait rejeté par la pré-vérification), parfois un de moins pour tester la limite.
    legs = 2 if double else 1
    matches = legs * n_teams * (n_teams - 1) // 2
    rounds = legs * (n_teams - 1 if n_teams % 2 == 0 else n_teams)
    most = MAX_PLACES // n_fields
    base = min(most, max(rounds, -(-matches // n_fields)))
    if tight:
        total = min(most, base + draw(st.integers(0, 1)))
    else:
        total = draw(st.integers(max(1, base - draw(st.sampled_from([0, 0, 0, 1]))), most))
    n_days = min(n_days, total)
    duration = draw(st.sampled_from([60, 90]))

    slots: list[Slot] = []
    for d in range(n_days):
        per_day = total // n_days + (1 if d < total % n_days else 0)
        # Créneaux sans chevauchement ; l'écart variable entre deux créneaux rend la règle
        # de repos (H5) intéressante.
        choices = [0, 30, 60, 120] if per_day <= 5 else [0, 30, 60]  # tient dans la journée
        gaps = draw(st.lists(st.sampled_from(choices), min_size=per_day, max_size=per_day))
        minutes = 0
        for k, gap in enumerate(gaps):
            minutes += gap if k else 0
            slots.append(
                Slot(
                    id=f"D{d}S{k}",
                    day=DAY0 + timedelta(days=d),
                    start=time(minutes // 60, minutes % 60),
                    duration_minutes=duration,
                )
            )
            minutes += duration
    # Quotas (H8, H9) : au plus un créneau plafonné et un créneau avec un minimum.
    if draw(st.integers(0, 3)) == 0:
        k = draw(st.integers(0, len(slots) - 1))
        slots[k] = slots[k].model_copy(update={"max_matches": draw(st.integers(0, 1))})
    if draw(st.integers(0, 3)) == 0:
        k = draw(st.integers(0, len(slots) - 1))
        cap = slots[k].max_matches
        slots[k] = slots[k].model_copy(
            update={"min_matches": min(1, n_fields, 9 if cap is None else cap)}
        )
    slot_ids = [s.id for s in slots]

    team_ids = [f"T{i}" for i in range(n_teams)]
    teams = [
        Team(
            id=tid,
            name=f"Équipe {tid}",
            unavailable_slots=_few(draw, slot_ids),
            preferred_slots=_few(draw, slot_ids),
        )
        for tid in team_ids
    ]
    fields = [
        Venue(id=f"F{i}", name=f"Terrain {i}", unavailable_slots=_few(draw, slot_ids))
        for i in range(n_fields)
    ]
    pairs = [(a, b) for i, a in enumerate(team_ids) for b in team_ids[i + 1 :]]
    incompatible = draw(st.lists(st.sampled_from(pairs), max_size=2 if tight else 1, unique=True))
    # Verrou (H10) : un match fixé à un créneau, et parfois à un terrain.
    locks: list[LockedMatch] = []
    if draw(st.integers(0, 3)) == 0:
        locks.append(
            LockedMatch(
                teams=draw(st.sampled_from(pairs)),
                leg=draw(st.sampled_from([1, 2])) if double else 1,
                slot_id=draw(st.sampled_from(slot_ids)),
                field_id=draw(st.none() | st.sampled_from([f.id for f in fields])),
            )
        )

    return Tournament(
        name="propriété",
        format=TournamentFormat.DOUBLE_ROUND_ROBIN if double else TournamentFormat.ROUND_ROBIN,
        teams=teams,
        fields=fields,
        slots=slots,
        incompatibilities=[Incompatibility(teams=p) for p in incompatible],
        locked_matches=locks,
        rules=Rules(
            min_rest_minutes=draw(
                st.sampled_from([0, 60, 120] if tight else [0, 0, 0, 30, 60, 120])
            ),
            max_matches_per_team_per_day=draw(
                st.sampled_from([None, 2] if tight else [None, None, None, 1, 2])
            ),
        ),
    )


def generator_params() -> st.SearchStrategy[GeneratorParams]:
    """Tournois de taille moyenne (jusqu'à ~60 matchs) via le générateur des benchmarks."""
    return st.builds(
        GeneratorParams,
        teams=st.integers(2, 12),
        pool_size=st.sampled_from([None, 4, 8]),
        fields=st.none() | st.integers(1, 3),
        slots_per_day=st.integers(2, 8),
        days=st.none() | st.integers(1, 4),
        capacity=st.floats(1.0, 2.0),
        density=st.floats(0.0, 0.5),
        field_density=st.floats(0.0, 0.3),
        incompatibilities=st.floats(0.0, 0.3),
        quotas=st.floats(0.0, 0.3),
        min_rest_minutes=st.sampled_from([0, 60, 120]),
        max_matches_per_team_per_day=st.sampled_from([None, 1, 2, 3]),
        double_round_robin=st.booleans(),
        seed=st.integers(0, 10_000),
    )


# --- Oracle -------------------------------------------------------------------------------


def brute_force(tournament: Tournament, matches: list[Match]) -> Schedule | None:
    """Un planning valide s'il en existe un, sinon `None`. Recherche exhaustive."""
    places = [(s.id, f.id) for s in tournament.slots for f in tournament.fields]
    chosen: list[Assignment] = []

    def partial_ok() -> bool:
        # H9 (quota minimum) ne peut être jugé que sur un planning complet.
        violations = validate(
            tournament, Schedule(assignments=chosen), matches, require_complete=False
        )
        return all(v.constraint is H.SLOT_QUOTA_MIN for v in violations)

    def search(i: int) -> bool:
        if i == len(matches):
            return validate(tournament, Schedule(assignments=chosen), matches) == []
        used = {(a.slot_id, a.field_id) for a in chosen}
        for slot_id, field_id in places:
            if (slot_id, field_id) in used:
                continue
            chosen.append(Assignment(match_id=matches[i].id, slot_id=slot_id, field_id=field_id))
            if partial_ok() and search(i + 1):
                return True
            chosen.pop()
        return False

    return Schedule(assignments=list(chosen)) if search(0) else None
