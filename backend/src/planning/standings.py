"""Classements de poule et tableau à élimination directe (#19).

- **Classement** : 3 points la victoire, 1 le nul. Départage : points, différence de buts,
  buts marqués, puis ordre de saisie des équipes. Une poule est *terminée* quand tous ses
  matchs ont un score : ses qualifiés sont alors connus.
- **Tableau** : les qualifiés sont classés par rang puis par poule (1A, 1B…, 2A, 2B…) et
  placés selon l'ordre classique des têtes de série (1 contre 8, 4 contre 5…). Les 1ers de
  poule ne peuvent se croiser qu'au plus tard possible, et un 1er rencontre d'abord un
  qualifié d'une autre poule (1A–2B, 1B–2A).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from pydantic import BaseModel, computed_field

from planning.domain.models import PLACEHOLDER, Match, MatchResult, MatchStage, Tournament

ROUND_NAMES = {
    2: ("F", "Finale"),
    4: ("SF", "Demi-finale"),
    8: ("QF", "Quart de finale"),
    16: ("R16", "Huitième de finale"),
    32: ("R32", "Seizième de finale"),
}


class StandingRow(BaseModel):
    team_id: str
    played: int = 0
    won: int = 0
    drawn: int = 0
    lost: int = 0
    goals_for: int = 0
    goals_against: int = 0
    points: int = 0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def goal_difference(self) -> int:
        return self.goals_for - self.goals_against


class PoolStanding(BaseModel):
    pool: str | None
    rows: list[StandingRow]
    """Dans l'ordre du classement."""
    played: int
    total: int

    @computed_field  # type: ignore[prop-decorator]
    @property
    def complete(self) -> bool:
        return self.played == self.total


def pool_standings(
    tournament: Tournament, pool_matches: list[Match], results: dict[str, MatchResult]
) -> list[PoolStanding]:
    order = {t.id: i for i, t in enumerate(tournament.teams)}
    out = []
    for pool, teams in tournament.pools.items():
        rows = {t.id: StandingRow(team_id=t.id) for t in teams}
        own = [m for m in pool_matches if m.pool == pool]
        played = 0
        for m in own:
            r = results.get(m.id)
            if r is None:
                continue
            played += 1
            for team, scored, conceded in (
                (m.home, r.home_score, r.away_score),
                (m.away, r.away_score, r.home_score),
            ):
                row = rows[team]
                row.played += 1
                row.goals_for += scored
                row.goals_against += conceded
                if scored > conceded:
                    row.won += 1
                    row.points += 3
                elif scored == conceded:
                    row.drawn += 1
                    row.points += 1
                else:
                    row.lost += 1
        ranked = sorted(
            rows.values(),
            key=lambda r: (-r.points, -r.goal_difference, -r.goals_for, order[r.team_id]),
        )
        out.append(PoolStanding(pool=pool, rows=ranked, played=played, total=len(own)))
    return out


def _ordinal(rank: int) -> str:
    return "1er" if rank == 1 else f"{rank}e"


def bracket_order(size: int) -> list[int]:
    """Têtes de série (1 = la meilleure) dans l'ordre des matchs du 1er tour.

    8 → [1, 8, 4, 5, 2, 7, 3, 6] : 1–8, 4–5, 2–7, 3–6 ; 1 et 2 ne peuvent se croiser qu'en
    finale.
    """
    order = [1]
    while len(order) < size:
        n = 2 * len(order) + 1
        order = [x for seed in order for x in (seed, n - seed)]
    return order


@dataclass
class _Slot:
    """Une place du tableau : son équipe (si connue), d'où elle vient, et les équipes qui
    peuvent encore l'occuper."""

    team: str | None
    source: str
    candidates: frozenset[str]


def knockout_matches(
    tournament: Tournament, pool_matches: list[Match], results: dict[str, MatchResult]
) -> list[Match]:
    """Matchs de phase finale, équipes remplies selon les résultats déjà saisis."""
    ko = tournament.knockout
    if ko is None:
        return []
    standings = {s.pool: s for s in pool_standings(tournament, pool_matches, results)}
    pools = list(tournament.pools)
    entrants = [(rank, pool) for rank in range(1, ko.qualifiers_per_pool + 1) for pool in pools]
    pool_ids: dict[str | None, list[str]] = defaultdict(list)
    for m in pool_matches:
        pool_ids[m.pool].append(m.id)

    def entrant(seed: int) -> tuple[_Slot, list[str]]:
        rank, pool = entrants[seed - 1]
        s = standings[pool]
        source = _ordinal(rank) + (f" poule {pool}" if pool is not None else "")
        team = s.rows[rank - 1].team_id if s.complete else None
        # Poule pas terminée : n'importe laquelle de ses équipes peut finir à ce rang.
        candidates = frozenset([team] if team else (r.team_id for r in s.rows))
        return _Slot(team, source, candidates), pool_ids[pool]

    out: list[Match] = []

    def make(code: str, label: str, round_no: int, a: _Slot, b: _Slot, after: list[str]) -> Match:
        match_id = f"KO-{code}"
        return Match(
            id=match_id,
            home=a.team or f"{PLACEHOLDER}{match_id}-1",
            away=b.team or f"{PLACEHOLDER}{match_id}-2",
            round=round_no,
            stage=MatchStage.KNOCKOUT,
            label=label,
            sources=(a.source, b.source),
            after=sorted(set(after)),
            candidates=sorted(a.candidates | b.candidates),
        )

    def side(m: Match, team: str | None, source: str) -> _Slot:
        return _Slot(team, source, frozenset([team]) if team else frozenset(m.candidates))

    def outcome(m: Match) -> tuple[str | None, str | None]:
        """(vainqueur, perdant) si le match est joué et ses deux équipes connues."""
        r = results.get(m.id)
        if r is None or not m.resolved or r.home_score == r.away_score:
            return None, None
        return (m.home, m.away) if r.home_score > r.away_score else (m.away, m.home)

    size = ko.qualifiers_per_pool * len(pools)
    order = bracket_order(size)
    round_no = 1
    current: list[Match] = []
    code, name = ROUND_NAMES.get(size, (f"R{size}", f"Tour à {size}"))
    for i in range(size // 2):
        (a, after_a), (b, after_b) = entrant(order[2 * i]), entrant(order[2 * i + 1])
        suffix = "" if size == 2 else str(i + 1)
        label = name if size == 2 else f"{name} {i + 1}"
        current.append(make(f"{code}{suffix}", label, round_no, a, b, after_a + after_b))
    out += current

    semis: list[Match] = current if size == 4 else []
    while len(current) > 1:
        size //= 2
        round_no += 1
        code, name = ROUND_NAMES.get(size, (f"R{size}", f"Tour à {size}"))
        nxt = []
        for i in range(0, len(current), 2):
            m1, m2 = current[i], current[i + 1]
            a = side(m1, outcome(m1)[0], f"Vainqueur {m1.label}")
            b = side(m2, outcome(m2)[0], f"Vainqueur {m2.label}")
            suffix = "" if size == 2 else str(i // 2 + 1)
            label = name if size == 2 else f"{name} {i // 2 + 1}"
            nxt.append(make(f"{code}{suffix}", label, round_no, a, b, [m1.id, m2.id]))
        if size == 4:
            semis = nxt
        current = nxt
        out += nxt

    if ko.third_place and len(semis) == 2:
        s1, s2 = semis
        out.append(
            make(
                "3P",
                "Petite finale",
                round_no,
                side(s1, outcome(s1)[1], f"Perdant {s1.label}"),
                side(s2, outcome(s2)[1], f"Perdant {s2.label}"),
                [s1.id, s2.id],
            )
        )
    return out


class ResultsView(BaseModel):
    """Classements, tableau final et vainqueur, d'après les scores saisis."""

    standings: list[PoolStanding]
    matches: list[Match]
    """Tous les matchs, équipes de phase finale remplies quand elles sont connues."""
    results: list[MatchResult]
    champion: str | None = None


def results_view(tournament: Tournament) -> ResultsView:
    from planning.domain.fixtures import generate_matches

    matches = generate_matches(tournament)
    results = {r.match_id: r for r in tournament.results}
    pool = [m for m in matches if m.stage is MatchStage.POOL]
    champion = None
    final = next((m for m in matches if m.id == "KO-F"), None)
    if final is not None and final.resolved and final.id in results:
        r = results[final.id]
        if r.home_score != r.away_score:
            champion = final.home if r.home_score > r.away_score else final.away
    elif tournament.knockout is None and pool and len(tournament.pools) == 1:
        s = pool_standings(tournament, pool, results)[0]
        champion = s.rows[0].team_id if s.complete else None
    return ResultsView(
        standings=pool_standings(tournament, pool, results),
        matches=matches,
        results=list(tournament.results),
        champion=champion,
    )


def round_loads(matches: list[Match]) -> dict[str, list[list[str]]]:
    """H6 en phase finale : pour chaque équipe, les tours où elle peut jouer, chacun avec les
    matchs de ce tour où elle est candidate. Une équipe joue au plus un match par tour : un
    tour compte pour 1 match chaque jour où l'un de ces matchs est placé.

    La finale et la petite finale forment un même tour (même numéro).
    """
    by_round: dict[tuple[str, int], list[str]] = defaultdict(list)
    for m in matches:
        if m.stage is MatchStage.KNOCKOUT:
            for team in m.candidates:
                by_round[team, m.round].append(m.id)
    loads: dict[str, list[list[str]]] = defaultdict(list)
    for (team, _), ids in sorted(by_round.items()):
        loads[team].append(ids)
    return dict(loads)
