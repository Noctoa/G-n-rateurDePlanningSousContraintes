"""Backtracking de tournoi : MRV, LCV et propagation des domaines par masques de bits.

Le moteur chronologique reste disponible pour comparer les recherches. Ici, les matchs
les plus contraints passent d'abord et chaque placement retire immédiatement les valeurs
interdites des autres domaines. Aucune règle ni indisponibilité n'est assouplie.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from time import perf_counter

from planning.domain.models import Match, MatchStage, Schedule, Tournament
from planning.solver.backtracking import SolveResult, SolveStats, SolveStatus, StopCallback
from planning.solver.csp import Value
from planning.solver.knockout_seed import seed_knockout
from planning.solver.round_seed import seed_rounds
from planning.solver.tournament import build_problem


def _bits(mask: int) -> Iterator[int]:
    while mask:
        bit = mask & -mask
        yield bit.bit_length() - 1
        mask -= bit


@dataclass
class _Frame:
    variable: int
    values: Iterator[int]
    domains: dict[int, int]


class _StoppedError(Exception):
    def __init__(self, status: SolveStatus) -> None:
        self.status = status


class _Search:
    def __init__(
        self,
        tournament: Tournament,
        matches: list[Match],
        stats: SolveStats,
        deadline: float | None,
        should_stop: StopCallback | None,
        preferred: dict[str, Value] | None = None,
        reference: Schedule | None = None,
    ) -> None:
        self.tournament = tournament
        self.matches = matches
        self.stats = stats
        self.deadline = deadline
        self.should_stop = should_stop
        self.problem = build_problem(tournament, matches, reference)
        self.slots = sorted(tournament.slots, key=lambda s: s.starts_at)
        self.width = len(tournament.fields)
        self.values = [(s.id, f.id) for s in self.slots for f in tournament.fields]
        value_index = {value: i for i, value in enumerate(self.values)}
        self.slot_masks = [
            ((1 << self.width) - 1) << (i * self.width) for i in range(len(self.slots))
        ]
        days = sorted({s.day for s in self.slots})
        self.day_of = [days.index(s.day) for s in self.slots]
        self.day_masks = [
            sum(self.slot_masks[i] for i, s in enumerate(self.slots) if s.day == day)
            for day in days
        ]
        self.rest_masks: list[int] = []
        for a in self.slots:
            self.check_stop()
            mask = 0
            for j, b in enumerate(self.slots):
                first, second = (a, b) if a.starts_at <= b.starts_at else (b, a)
                gap = (second.starts_at - first.ends_at).total_seconds()
                if gap < tournament.rules.min_rest_minutes * 60:
                    mask |= self.slot_masks[j]
            self.rest_masks.append(mask)
        # H11 (phase finale) : valeurs interdites à un successeur d'un match placé au créneau
        # i (il commencerait trop tôt), et à un prédécesseur (il finirait trop tard).
        rest = tournament.rules.min_rest_minutes * 60
        self.succ_block = [
            sum(
                self.slot_masks[j]
                for j, b in enumerate(self.slots)
                if (b.starts_at - a.ends_at).total_seconds() < rest
            )
            for a in self.slots
        ]
        self.pred_block = [
            sum(
                self.slot_masks[j]
                for j, b in enumerate(self.slots)
                if (a.starts_at - b.ends_at).total_seconds() < rest
            )
            for a in self.slots
        ]
        position = {m.id: i for i, m in enumerate(matches)}
        self.predecessors: dict[int, set[int]] = {
            i: {position[p] for p in m.after if p in position} for i, m in enumerate(matches)
        }
        self.successors: dict[int, set[int]] = {i: set() for i in range(len(matches))}
        for i, preds in self.predecessors.items():
            for p in preds:
                self.successors[p].add(i)
        self.ordered = [bool(m.after) for m in matches]
        self.teams = [frozenset(match.teams) for match in matches]
        incompatible = {frozenset(inc.teams) for inc in tournament.incompatibilities}
        self.shared = [[bool(a & b) for b in self.teams] for a in self.teams]
        # H7 sur les équipes possibles (phase finale : toutes les candidates).
        possible = [frozenset(m.possible_teams) for m in matches]
        self.incompatible = [
            [
                i != j and any(frozenset((x, y)) in incompatible for x in a for y in b)
                for j, b in enumerate(possible)
            ]
            for i, a in enumerate(possible)
        ]
        # Coupe de capacité : matchs de poule seulement (la phase finale compte par tour).
        self.team_scope = {
            team.id: [
                i
                for i, match in enumerate(matches)
                if team.id in match.teams and match.stage is MatchStage.POOL
            ]
            for team in tournament.teams
        }
        # H6 : charges (équipe, tour) de chaque match. Un match de poule compte toujours ; un
        # tour de phase finale compte une fois par jour pour chacune de ses candidates.
        self.load: list[list[tuple[str, int | None]]] = [
            [(t, m.round) for t in m.candidates]
            if m.stage is MatchStage.KNOCKOUT
            else [(t, None) for t in m.teams]
            for m in matches
        ]
        self.round_day: Counter[tuple[str, int, int]] = Counter()
        domains = self.problem.node_consistent_domains()
        self.initial = {
            i: sum(1 << value_index[value] for value in domains[match.id])
            for i, match in enumerate(matches)
        }
        self._order_bounds()
        # Re-planification : la place de chaque match dans le planning précédent, essayée en
        # premier. Les matchs non touchés par le changement retrouvent ainsi leur place.
        self.preferred = {
            i: value_index[preferred[m.id]]
            for i, m in enumerate(matches)
            if preferred and m.id in preferred and preferred[m.id] in value_index
        }
        self.assignment: dict[int, int] = {}
        self.named_assignment: dict[str, Value] = {}
        self.team_day: Counter[tuple[str, int]] = Counter()
        self.slot_load: Counter[int] = Counter()

    def _slots_of(self, mask: int) -> list[int]:
        return [j for j, slot_mask in enumerate(self.slot_masks) if mask & slot_mask]

    def _order_bounds(self) -> None:
        """Consistance d'arc de H11 sur les domaines initiaux, jusqu'au point fixe.

        Un match de poule ne peut pas finir après le dernier départ possible de la phase
        finale qui en dépend, et réciproquement : les créneaux de fin de tournoi restent
        ainsi libres pour les finales dès le départ de la recherche.
        """
        changed = True
        while changed:
            changed = False
            for s, preds in self.predecessors.items():
                for p in preds:
                    if not self.initial[p] or not self.initial[s]:
                        return
                    blocked = -1
                    for i in self._slots_of(self.initial[p]):
                        blocked &= self.succ_block[i]
                    pruned = self.initial[s] & ~blocked
                    blocked = -1
                    for j in self._slots_of(self.initial[s]):
                        blocked &= self.pred_block[j]
                    pruned_p = self.initial[p] & ~blocked
                    if pruned != self.initial[s] or pruned_p != self.initial[p]:
                        self.initial[s], self.initial[p] = pruned, pruned_p
                        changed = True

    def check_stop(self) -> None:
        if self.should_stop is not None and self.should_stop():
            raise _StoppedError(SolveStatus.CANCELLED)
        if self.deadline is not None and perf_counter() >= self.deadline:
            raise _StoppedError(SolveStatus.TIMEOUT)

    def frame(self, domains: dict[int, int]) -> _Frame:
        self.check_stop()

        # MRV ; les liens d'équipe/incompatibilité départagent les tailles égales. En
        # re-planification, d'abord les matchs qui peuvent encore garder leur ancienne place :
        # les matchs délogés passent en dernier, dans les cases restées libres.
        # Phase finale (H11) d'abord : le LCV la pousse vers les derniers créneaux, et les
        # poules se rangent avant. Dans l'autre sens, les poules occupent la fin du tournoi
        # et la recherche s'épuise à les en déloger.
        def displaced(v: int) -> bool:
            old = self.preferred.get(v)
            return old is not None and not domains[v] >> old & 1

        var = min(
            domains,
            key=lambda v: (
                displaced(v),
                not self.ordered[v],
                domains[v].bit_count(),
                -sum(self.shared[v][other] or self.incompatible[v][other] for other in domains),
                v,
            ),
        )

        def removed(index: int, other: int) -> int:
            """Valeurs de `other` qu'interdirait le placement de `var` en `index`."""
            slot = index // self.width
            return (
                (1 << index)
                | (self.rest_masks[slot] if self.shared[var][other] else 0)
                | (self.slot_masks[slot] if self.incompatible[var][other] else 0)
                | (self.succ_block[slot] if other in self.successors[var] else 0)
                | (self.pred_block[slot] if other in self.predecessors[var] else 0)
            )

        def impact(index: int) -> int:
            return sum(
                (mask & removed(index, other)).bit_count()
                for other, mask in domains.items()
                if other != var
            )

        def evicted(index: int) -> int:
            """Re-planification : matchs encore à placer que cette valeur chasserait de leur
            ancienne place. Éviter ces cascades garde le nouveau planning proche de l'ancien."""
            return sum(
                1
                for other, mask in domains.items()
                if other != var
                and other in self.preferred
                and mask & removed(index, other) & (1 << self.preferred[other])
            )

        # LCV : essayer d'abord les valeurs retirant le moins de choix aux autres matchs
        # (après l'ancienne place du match, en re-planification).
        if self.preferred:
            old = self.preferred.get(var)
            values = sorted(_bits(domains[var]), key=lambda i: (i != old, evicted(i), impact(i)))
        else:
            values = sorted(_bits(domains[var]), key=impact)
        return _Frame(var, iter(values), domains)

    def place(self, var: int, index: int) -> None:
        self.assignment[var] = index
        self.named_assignment[self.matches[var].id] = self.values[index]
        slot = index // self.width
        day = self.day_of[slot]
        for team, round_no in self.load[var]:
            if round_no is None:
                self.team_day[team, day] += 1
                continue
            if self.round_day[team, round_no, day] == 0:
                self.team_day[team, day] += 1
            self.round_day[team, round_no, day] += 1
        self.slot_load[slot] += 1
        self.stats.max_depth = max(self.stats.max_depth, len(self.assignment))

    def unplace(self, var: int) -> None:
        index = self.assignment.pop(var)
        del self.named_assignment[self.matches[var].id]
        slot = index // self.width
        day = self.day_of[slot]
        for team, round_no in self.load[var]:
            if round_no is None:
                self.team_day[team, day] -= 1
                continue
            self.round_day[team, round_no, day] -= 1
            if self.round_day[team, round_no, day] == 0:
                self.team_day[team, day] -= 1
        self.slot_load[slot] -= 1

    def propagate(self, var: int, index: int, domains: dict[int, int]) -> dict[int, int] | None:
        slot = index // self.width
        day = self.day_of[slot]
        limit = self.tournament.rules.max_matches_per_team_per_day
        quota = self.slots[slot].max_matches
        result: dict[int, int] = {}
        for other, mask in domains.items():
            if other == var:
                continue
            mask &= ~(1 << index)  # terrain occupé
            if self.shared[var][other]:
                mask &= ~self.rest_masks[slot]
            if self.incompatible[var][other]:
                mask &= ~self.slot_masks[slot]
            if other in self.successors[var]:
                mask &= ~self.succ_block[slot]
            elif other in self.predecessors[var]:
                mask &= ~self.pred_block[slot]
            if limit is not None and any(
                self.team_day[team, day] >= limit
                and (round_no is None or self.round_day[team, round_no, day] == 0)
                for team, round_no in self.load[other]
            ):
                mask &= ~self.day_masks[day]
            if quota is not None and self.slot_load[slot] >= quota:
                mask &= ~self.slot_masks[slot]
            if not mask:
                return None
            result[other] = mask
        # Coupe sûre : même l'union des horaires encore possibles doit permettre de
        # placer tous les matchs restants d'une équipe en respectant repos et limites.
        for team, scope in self.team_scope.items():
            own = [v for v in scope if v in result]
            if not own:
                continue
            possible = 0
            for v in own:
                possible |= result[v]
            capacity = 0
            for day_index in range(len(self.day_masks)):
                selected = 0
                last_end = None
                for j, s in enumerate(self.slots):
                    if self.day_of[j] != day_index or not possible & self.slot_masks[j]:
                        continue
                    if last_end is None or (s.starts_at - last_end).total_seconds() >= (
                        self.tournament.rules.min_rest_minutes * 60
                    ):
                        selected += 1
                        last_end = s.ends_at
                if limit is not None:
                    selected = min(selected, limit - self.team_day[team, day_index])
                capacity += selected
            if capacity < len(own):
                return None
        for j, s in enumerate(self.slots):
            needed = s.min_matches - self.slot_load[j]
            if needed <= 0:
                continue
            candidates = [v for v, mask in result.items() if mask & self.slot_masks[j]]
            if len(candidates) < needed:
                return None
            if len(candidates) == needed:
                for v in candidates:
                    result[v] &= self.slot_masks[j]
                    if not result[v]:
                        return None
        return result

    def run(self) -> SolveStatus:
        self.check_stop()
        if not self.initial:
            return (
                SolveStatus.SOLVED
                if all(c.is_satisfied({}) for c in self.problem.constraints)
                else SolveStatus.INFEASIBLE
            )
        if any(not mask for mask in self.initial.values()):
            return SolveStatus.INFEASIBLE
        stack = [self.frame(self.initial)]
        while stack:
            self.check_stop()
            current = stack[-1]
            for index in current.values:
                self.check_stop()
                self.stats.nodes += 1
                var = current.variable
                if not self.problem.is_consistent(
                    self.matches[var].id, self.values[index], self.named_assignment
                ):
                    continue
                self.place(var, index)
                reduced = self.propagate(var, index, current.domains)
                if reduced is None:
                    self.unplace(var)
                    continue
                if not reduced:
                    return SolveStatus.SOLVED
                stack.append(self.frame(reduced))
                break
            else:
                stack.pop()
                self.stats.backtracks += 1
                if stack:
                    self.unplace(stack[-1].variable)
        return SolveStatus.INFEASIBLE


def solve_guided(
    tournament: Tournament,
    matches: list[Match],
    timeout_seconds: float | None = 10.0,
    should_stop: StopCallback | None = None,
    preferred: dict[str, Value] | None = None,
    reference: Schedule | None = None,
) -> SolveResult:
    """`preferred` : place à essayer en premier pour chaque match (planning précédent).

    `reference` : planning précédent ; les matchs déjà joués (avec un score) y restent."""
    started = perf_counter()
    stats = SolveStats()
    deadline = None if timeout_seconds is None else started + timeout_seconds
    search = None
    try:
        if should_stop is not None and should_stop():
            raise _StoppedError(SolveStatus.CANCELLED)
        if deadline is not None and perf_counter() >= deadline:
            raise _StoppedError(SolveStatus.TIMEOUT)
        # Les amorçages ignorent le planning précédent : inutiles en re-planification.
        if not preferred and any(m.after for m in matches):
            seed_budget = 2.0 if timeout_seconds is None else timeout_seconds * 0.4
            seeded = seed_knockout(tournament, matches, seed_budget, should_stop)
            if seeded is not None:
                seeded.stats.elapsed_seconds = perf_counter() - started
                return seeded
        elif not preferred:
            seed_budget = 0.1 if timeout_seconds is None else min(0.1, timeout_seconds * 0.2)
            seeded = seed_rounds(tournament, matches, seed_budget, should_stop)
            if seeded is not None:
                seeded.stats.elapsed_seconds = perf_counter() - started
                return seeded
        search = _Search(tournament, matches, stats, deadline, should_stop, preferred, reference)
        status = search.run()
    except _StoppedError as stopped:
        status = stopped.status
    stats.elapsed_seconds = perf_counter() - started
    return SolveResult(
        status,
        dict(search.named_assignment) if status is SolveStatus.SOLVED and search else None,
        stats,
    )
