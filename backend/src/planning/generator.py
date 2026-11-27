"""Générateur de tournois aléatoires paramétrables, reproductibles (graine), pour les benchmarks.

uv run python -m planning.generator --teams 32 --density 0.1 --seed 1 -o tournoi.json

Par défaut, la taille du calendrier suit le nombre de matchs : des poules de 8, 8 créneaux
d'une heure par jour (09h → 16h) et assez de jours / terrains pour offrir `capacity` fois
plus de places que de matchs. On fait donc grossir le problème sans le rendre artificiellement
plus serré ou plus lâche : seul le volume change. Les indisponibilités, incompatibilités,
quotas et préférences sont tirés au hasard selon les densités demandées. Rien ne garantit
qu'une solution existe (c'est justement ce que mesure le taux de succès).
"""

from __future__ import annotations

import argparse
import json
import math
import random
from dataclasses import asdict, dataclass
from datetime import date, time, timedelta
from pathlib import Path

from planning.domain.fixtures import generate_matches
from planning.domain.models import (
    Incompatibility,
    Rules,
    Slot,
    Team,
    Tournament,
    TournamentFormat,
    Venue,
)

FIRST_DAY = date(2027, 1, 9)
FIRST_HOUR = 9


@dataclass(frozen=True)
class GeneratorParams:
    teams: int = 16
    pool_size: int | None = 8
    """Équipes par poule (la dernière peut être plus grande). `None` = une seule poule."""
    fields: int | None = None
    """Nombre de terrains ; `None` = calculé (environ une équipe sur huit, au moins 2)."""
    slots_per_day: int = 8
    days: int | None = None
    """Nombre de jours ; `None` = juste assez pour atteindre `capacity`."""
    capacity: float = 1.5
    """Places (créneaux × terrains) / matchs visées quand `days` est calculé."""
    density: float = 0.1
    """Part des créneaux où chaque équipe est indisponible (contrainte dure)."""
    field_density: float = 0.05
    """Part des créneaux où chaque terrain est indisponible."""
    incompatibilities: float = 0.1
    """Nombre de paires incompatibles, rapporté au nombre d'équipes."""
    quotas: float = 0.1
    """Part des créneaux limités à un terrain de moins que le maximum."""
    preferences: float = 0.1
    """Part des créneaux préférés par chaque équipe (contrainte souple S1)."""
    min_rest_minutes: int = 60
    max_matches_per_team_per_day: int | None = 3
    double_round_robin: bool = False
    seed: int = 0


def _pools(params: GeneratorParams) -> list[int]:
    """Taille de chaque poule. Le reste de la division va dans la dernière poule."""
    if params.pool_size is None or params.pool_size >= params.teams:
        return [params.teams]
    count = max(1, params.teams // params.pool_size)
    sizes = [params.pool_size] * count
    sizes[-1] += params.teams - params.pool_size * count
    return sizes


def match_count(params: GeneratorParams) -> int:
    legs = 2 if params.double_round_robin else 1
    return legs * sum(n * (n - 1) // 2 for n in _pools(params))


def _calendar(params: GeneratorParams) -> tuple[int, int]:
    """(terrains, jours) : explicites, sinon dimensionnés sur le nombre de matchs."""
    matches = match_count(params)
    fields = params.fields or max(2, math.ceil(params.teams / 8))
    if params.days is not None:
        return fields, params.days
    days = math.ceil(params.capacity * matches / (fields * params.slots_per_day))
    # Chaque équipe doit aussi pouvoir caser ses matchs avec le maximum par jour.
    per_team = (2 if params.double_round_robin else 1) * (max(_pools(params)) - 1)
    if params.max_matches_per_team_per_day:
        days = max(days, math.ceil(per_team / params.max_matches_per_team_per_day))
    return fields, max(1, days)


def _sample(rng: random.Random, items: list[str], ratio: float) -> list[str]:
    k = min(len(items), round(ratio * len(items)))
    return sorted(rng.sample(items, k))


def generate_tournament(params: GeneratorParams) -> Tournament:
    if params.teams < 2:
        raise ValueError("il faut au moins 2 équipes")
    rng = random.Random(params.seed)
    fields_count, days = _calendar(params)

    slots: list[Slot] = []
    for d in range(days):
        for h in range(params.slots_per_day):
            slots.append(
                Slot(
                    id=f"J{d + 1}-{FIRST_HOUR + h:02d}h",
                    day=FIRST_DAY + timedelta(days=d),
                    start=time(FIRST_HOUR + h),
                    duration_minutes=60,
                )
            )
    slot_ids = [s.id for s in slots]
    limited = set(_sample(rng, slot_ids, params.quotas)) if fields_count > 1 else set()
    slots = [
        s.model_copy(update={"max_matches": fields_count - 1}) if s.id in limited else s
        for s in slots
    ]

    pool_sizes = _pools(params)
    width = len(str(params.teams))
    teams: list[Team] = []
    for p, size in enumerate(pool_sizes):
        for _ in range(size):
            unavailable = _sample(rng, slot_ids, params.density)
            free = [s for s in slot_ids if s not in unavailable]
            teams.append(
                Team(
                    id=f"E{len(teams) + 1:0{width}d}",
                    name=f"Équipe {len(teams) + 1}",
                    pool=chr(ord("A") + p) if len(pool_sizes) > 1 else None,
                    unavailable_slots=unavailable,
                    preferred_slots=_sample(rng, free, params.preferences),
                )
            )

    venues = [
        Venue(
            id=f"T{f + 1}",
            name=f"Terrain {f + 1}",
            unavailable_slots=_sample(rng, slot_ids, params.field_density),
        )
        for f in range(fields_count)
    ]

    pairs: set[tuple[str, str]] = set()
    wanted = min(round(params.incompatibilities * params.teams), params.teams // 2)
    team_ids = [t.id for t in teams]
    while len(pairs) < wanted:
        a, b = sorted(rng.sample(team_ids, 2))
        pairs.add((a, b))

    return Tournament(
        name=f"Aléatoire — {params.teams} équipes (graine {params.seed})",
        description="Généré par planning.generator : "
        + ", ".join(f"{k}={v}" for k, v in asdict(params).items()),
        format=TournamentFormat.DOUBLE_ROUND_ROBIN
        if params.double_round_robin
        else TournamentFormat.ROUND_ROBIN,
        teams=teams,
        fields=venues,
        slots=slots,
        incompatibilities=[
            Incompatibility(teams=pair, reason="encadrement partagé") for pair in sorted(pairs)
        ],
        rules=Rules(
            min_rest_minutes=params.min_rest_minutes,
            max_matches_per_team_per_day=params.max_matches_per_team_per_day,
        ),
    )


def describe(tournament: Tournament) -> str:
    matches = len(generate_matches(tournament))
    places = len(tournament.slots) * len(tournament.fields)
    return (
        f"{len(tournament.teams)} équipes, {matches} matchs, {len(tournament.slots)} créneaux × "
        f"{len(tournament.fields)} terrains = {places} places ({places / matches:.2f} par match)"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    defaults = GeneratorParams()
    parser.add_argument("--teams", type=int, default=defaults.teams)
    parser.add_argument("--pool-size", type=int, default=8, help="0 = une seule poule")
    parser.add_argument("--fields", type=int, default=None)
    parser.add_argument("--days", type=int, default=None)
    parser.add_argument("--capacity", type=float, default=defaults.capacity)
    parser.add_argument("--density", type=float, default=defaults.density)
    parser.add_argument("--double", action="store_true", help="aller-retour")
    parser.add_argument("--seed", type=int, default=defaults.seed)
    parser.add_argument("-o", "--output", type=Path, help="fichier JSON (sinon stdout)")
    args = parser.parse_args(argv)

    tournament = generate_tournament(
        GeneratorParams(
            teams=args.teams,
            pool_size=args.pool_size or None,
            fields=args.fields,
            days=args.days,
            capacity=args.capacity,
            density=args.density,
            double_round_robin=args.double,
            seed=args.seed,
        )
    )
    data = tournament.model_dump(mode="json", by_alias=True, exclude_none=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
        print(f"{args.output} : {describe(tournament)}")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
