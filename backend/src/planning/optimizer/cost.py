"""Coût souple incrémental, pour le recuit simulé.

`scoring.score` produit un rapport complet (messages, détails) : parfait pour l'affichage,
trop lent pour des dizaines de milliers d'itérations. Ici, le même total est décomposé :

    coût = w1·Σ S1(match) + w3·Σ S3(match)       (ne dépend que du créneau du match)
         + w2·S2(charges des terrains)           (O(|F|) à partir des compteurs)
         + Σ_équipes [ w4·S4(équipe) + w5·S5(équipe) ]
         + w6·Σ S6(match)                        (place du match vs planning de référence)

Un mouvement ne touche que quelques matchs, donc quelques équipes : seul leur coût est
recalculé. Un test vérifie que `total` reste égal à `scoring.score(...).total`.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, timedelta
from itertools import pairwise
from math import ceil, floor

from planning.constraints.catalog import SoftConstraintId as S
from planning.domain.fixtures import locked_matches
from planning.domain.models import Match, Schedule, Slot, Tournament
from planning.scoring import LONG_WAIT_THRESHOLD, moved_penalty
from planning.solver.csp import Value

_HOUR = timedelta(hours=1)


class CostModel:
    def __init__(
        self, tournament: Tournament, matches: list[Match], reference: Schedule | None = None
    ) -> None:
        w = tournament.effective_weights
        self.w1, self.w2, self.w3 = w[S.PREFERRED_SLOTS], w[S.FIELD_BALANCE], w[S.AVOID_LATE_SLOTS]
        self.w4, self.w5, self.w6 = w[S.SPREAD_OVER_DAYS], w[S.LONG_WAIT], w[S.STABILITY]
        locked = locked_matches(tournament, matches)
        known = {m.id for m in matches}
        self.reference: dict[str, Value] = {
            a.match_id: (a.slot_id, a.field_id)
            for a in (reference.assignments if reference else [])
            if a.match_id in known and a.match_id not in locked
        }
        self.slots: dict[str, Slot] = {s.id: s for s in tournament.slots}
        self.matches = {m.id: m for m in matches}
        self.fields = [f.id for f in tournament.fields]
        self.n_days = len({s.day for s in tournament.slots})

        last: dict[date, Slot] = {}
        for slot in tournament.slots:
            if slot.day not in last or slot.starts_at > last[slot.day].starts_at:
                last[slot.day] = slot
        late = {s.id for s in last.values()}
        preferred = {t.id: set(t.preferred_slots) for t in tournament.teams if t.preferred_slots}
        # Coût S1 + S3 d'un match selon son créneau : précalculé une fois pour toutes.
        self.slot_cost: dict[str, dict[str, int]] = {
            m.id: {
                sid: self.w1 * sum(1 for t in m.teams if t in preferred and sid not in preferred[t])
                + self.w3 * (sid in late)
                for sid in self.slots
            }
            for m in matches
        }
        self.quota = {
            t.id: ceil(sum(1 for m in matches if t.id in m.teams) / self.n_days)
            for t in tournament.teams
        }

    # --- composantes ---------------------------------------------------------------------

    def match_cost(self, match_id: str, value: Value) -> int:
        """S1 + S3 + S6 pondérés d'un match à la place `value`."""
        cost = self.slot_cost[match_id][value[0]]
        before = self.reference.get(match_id)
        if before is not None and self.w6:
            cost += self.w6 * moved_penalty(before, value)
        return cost

    def field_cost(self, loads: Counter[str], n_placed: int) -> int:
        mean = n_placed / len(self.fields)
        return self.w2 * floor(sum(abs(loads[f] - mean) for f in self.fields) + 0.5 + 1e-9)

    def team_cost(self, team: str, slot_ids: list[str]) -> int:
        """S4 + S5 pondérés d'une équipe, à partir des créneaux de ses matchs."""
        slots = sorted((self.slots[s] for s in slot_ids), key=lambda s: s.starts_at)
        cost = 0
        if self.w4:
            per_day = Counter(s.day for s in slots)
            cost += self.w4 * sum(max(0, n - self.quota[team]) for n in per_day.values())
        if self.w5:
            for a, b in pairwise(slots):
                if a.day == b.day:
                    wait = b.starts_at - a.ends_at
                    if wait > LONG_WAIT_THRESHOLD:
                        cost += self.w5 * ceil((wait - LONG_WAIT_THRESHOLD) / _HOUR)
        return cost


class CostState:
    """Coût courant d'une affectation complète, mis à jour mouvement par mouvement."""

    def __init__(self, model: CostModel, assignment: dict[str, Value]) -> None:
        self.model = model
        self.assignment = assignment
        self.loads: Counter[str] = Counter(f for _, f in assignment.values())
        self.team_slots: dict[str, dict[str, str]] = defaultdict(dict)
        for m, (s, _) in assignment.items():
            for t in model.matches[m].known_teams:
                self.team_slots[t][m] = s
        self.team_costs = {
            t: model.team_cost(t, list(ms.values())) for t, ms in self.team_slots.items()
        }
        self.match_costs = sum(model.match_cost(m, v) for m, v in assignment.items())
        self.total = self._total()

    def _total(self) -> int:
        return (
            self.match_costs
            + self.model.field_cost(self.loads, len(self.assignment))
            + sum(self.team_costs.values())
        )

    def apply(self, changes: dict[str, Value]) -> int:
        """Applique `changes` (match → nouvelle valeur) et renvoie l'ancien total."""
        before = self.total
        teams: set[str] = set()
        for m, new in changes.items():
            old = self.assignment[m]
            self.match_costs += self.model.match_cost(m, new) - self.model.match_cost(m, old)
            self.loads[old[1]] -= 1
            self.loads[new[1]] += 1
            self.assignment[m] = new
            for t in self.model.matches[m].known_teams:
                self.team_slots[t][m] = new[0]
                teams.add(t)
        for t in teams:
            self.team_costs[t] = self.model.team_cost(t, list(self.team_slots[t].values()))
        self.total = self._total()
        return before
