"""Recuit simulé sur les contraintes souples, à partir d'un planning valide (#13).

- **Voisinages** : déplacer un match vers une autre case (créneau, terrain), échanger deux
  matchs, échanger deux créneaux complets (tous leurs matchs, terrain par terrain). Un
  déplacement vers une case occupée devient un échange avec l'occupant.
- **Contraintes dures** : un voisin n'est retenu que s'il les respecte toutes (domaines
  filtrés par H3/H4, puis `Problem.is_consistent` pour H1, H2, H5…H9). Le planning reste
  donc valide à chaque itération : on ne pénalise pas, on interdit.
- **Température** : T₀ estimée pour accepter une dégradation moyenne avec une probabilité
  de 1/2, puis refroidissement géométrique en fonction de l'avancement (temps ou
  itérations) : T = T₀ · ratio^avancement.
- **Arrêt** : budget de temps, nombre d'itérations, stagnation (meilleur score inchangé
  depuis N itérations), score nul (optimal) ou annulation.

Le meilleur planning rencontré est renvoyé, avec la courbe score / itérations.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from enum import StrEnum
from math import exp, log
from time import perf_counter

from planning.domain.models import Match, Schedule, Tournament
from planning.optimizer.cost import CostModel, CostState
from planning.solver.backtracking import StopCallback
from planning.solver.csp import Value, Variable
from planning.solver.tournament import build_problem


class MoveKind(StrEnum):
    MOVE = "move"
    """Déplacer un match vers une case libre (ou l'échanger avec l'occupant)."""
    SWAP = "swap"
    """Échanger les cases de deux matchs."""
    SLOT_SWAP = "slot_swap"
    """Échanger le contenu de deux créneaux complets."""


class StopReason(StrEnum):
    OPTIMAL = "optimal"
    """Score nul : toutes les préférences sont satisfaites."""
    TIME = "time"
    ITERATIONS = "iterations"
    STAGNATION = "stagnation"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class AnnealingOptions:
    time_limit_seconds: float = 3.0
    max_iterations: int | None = None
    stagnation_iterations: int | None = 50_000
    """Arrêt si le meilleur score n'a pas bougé depuis ce nombre d'itérations. Seulement dans
    la seconde moitié du budget : à haute température, la solution courante remonte
    volontairement et le meilleur score stagne sans que la recherche soit finie."""
    initial_temperature: float | None = None
    """`None` : estimée à partir d'un échantillon de voisins."""
    final_temperature_ratio: float = 1e-3
    seed: int | None = 0
    move_weights: tuple[float, float, float] = (0.5, 0.35, 0.15)
    """Probabilités relatives de MOVE, SWAP, SLOT_SWAP."""
    curve_points: int = 300
    """Nombre approximatif de points conservés pour la courbe."""


@dataclass
class CurvePoint:
    iteration: int
    elapsed_seconds: float
    temperature: float
    current: int
    best: int


@dataclass
class MoveStats:
    tried: int = 0
    """Voisins valides proposés (les voisins violant une contrainte dure sont comptés à part)."""
    accepted: int = 0


@dataclass
class AnnealingResult:
    assignment: dict[Variable, Value]
    initial_cost: int
    best_cost: int
    iterations: int
    accepted: int
    improvements: int
    """Nombre de fois où le meilleur score a baissé."""
    invalid: int
    """Voisins rejetés car ils violaient une contrainte dure."""
    elapsed_seconds: float
    stop_reason: StopReason
    initial_temperature: float
    curve: list[CurvePoint] = field(default_factory=list)
    moves: dict[MoveKind, MoveStats] = field(default_factory=dict)


class _Annealer:
    def __init__(
        self,
        tournament: Tournament,
        matches: list[Match],
        assignment: dict[Variable, Value],
        reference: Schedule | None = None,
    ) -> None:
        self.problem = build_problem(tournament, matches, reference)
        domains = self.problem.node_consistent_domains()
        self.domain_list = domains
        self.domain_set = {v: set(d) for v, d in domains.items()}
        # Un match verrouillé (domaine d'une seule case) ne bouge jamais : inutile de le tirer.
        self.variables = [m for m in assignment if len(domains[m]) > 1]
        self.slots = [s.id for s in tournament.slots]
        self.assignment = dict(assignment)
        self.cost = CostState(CostModel(tournament, matches, reference), self.assignment)
        self.owner: dict[Value, Variable] = {v: m for m, v in self.assignment.items()}

    # --- voisinages ---------------------------------------------------------------------

    def neighbour(self, kind: MoveKind, rng: random.Random) -> dict[Variable, Value] | None:
        a = self.assignment
        if kind is MoveKind.MOVE:
            m = rng.choice(self.variables)
            target = rng.choice(self.domain_list[m])
            if target == a[m]:
                return None
            other = self.owner.get(target)
            return {m: target} if other is None else {m: target, other: a[m]}
        if kind is MoveKind.SWAP:
            m1, m2 = rng.sample(self.variables, 2)
            if a[m1][0] == a[m2][0] and a[m1] == a[m2]:
                return None
            return {m1: a[m2], m2: a[m1]}
        s1, s2 = rng.sample(self.slots, 2)
        changes = {m: (s2 if s == s1 else s1, f) for m, (s, f) in a.items() if s in (s1, s2)}
        return changes or None

    def feasible(self, changes: dict[Variable, Value]) -> bool:
        """Les contraintes dures tiennent-elles après `changes` ? (l'état est restauré)"""
        a = self.assignment
        old = {m: a.pop(m) for m in changes}
        placed = []
        ok = True
        for m, v in changes.items():
            if v not in self.domain_set[m] or not self.problem.is_consistent(m, v, a):
                ok = False
                break
            a[m] = v
            placed.append(m)
        for m in placed:
            del a[m]
        a.update(old)
        return ok

    def apply(self, changes: dict[Variable, Value]) -> None:
        for m in changes:
            del self.owner[self.assignment[m]]
        self.cost.apply(changes)
        for m, v in changes.items():
            self.owner[v] = m

    def inverse(self, changes: dict[Variable, Value]) -> dict[Variable, Value]:
        return {m: self.assignment[m] for m in changes}


def _estimate_temperature(ann: _Annealer, rng: random.Random, kinds: list[MoveKind]) -> float:
    """T₀ telle qu'une dégradation moyenne soit acceptée une fois sur deux."""
    worse = []
    for _ in range(300):
        changes = ann.neighbour(rng.choice(kinds), rng)
        if changes is None or not ann.feasible(changes):
            continue
        undo = ann.inverse(changes)
        before = ann.cost.total
        ann.apply(changes)
        delta = ann.cost.total - before
        ann.apply(undo)
        if delta > 0:
            worse.append(delta)
    if not worse:
        return 1.0
    return sum(worse) / len(worse) / log(2)


def anneal(
    tournament: Tournament,
    matches: list[Match],
    assignment: dict[Variable, Value],
    options: AnnealingOptions | None = None,
    should_stop: StopCallback | None = None,
    reference: Schedule | None = None,
) -> AnnealingResult:
    """Améliore `assignment` (planning complet et valide) ; renvoie le meilleur trouvé.

    `reference` : planning précédent ; S6 pénalise alors chaque match déplacé.
    """
    opts = options or AnnealingOptions()
    started = perf_counter()
    rng = random.Random(opts.seed)
    ann = _Annealer(tournament, matches, assignment, reference)
    kinds = list(MoveKind)
    initial = ann.cost.total
    best_cost, best = initial, dict(ann.assignment)
    moves = {k: MoveStats() for k in kinds}
    result = AnnealingResult(
        assignment=best,
        initial_cost=initial,
        best_cost=initial,
        iterations=0,
        accepted=0,
        improvements=0,
        invalid=0,
        elapsed_seconds=0.0,
        stop_reason=StopReason.OPTIMAL,
        initial_temperature=0.0,
    )
    if initial == 0 or len(ann.variables) < 2:
        result.elapsed_seconds = perf_counter() - started
        return result

    t0 = opts.initial_temperature or _estimate_temperature(ann, rng, kinds)
    result.initial_temperature = t0
    curve_every = max(
        1,
        (opts.max_iterations or 50_000 * max(opts.time_limit_seconds, 0.1)) // opts.curve_points,
    )
    curve = [CurvePoint(0, 0.0, t0, initial, initial)]
    iteration = 0
    since_best = 0
    temperature = t0
    progress = 0.0
    stop = StopReason.TIME

    while True:
        if iteration % 64 == 0:
            elapsed = perf_counter() - started
            if should_stop is not None and should_stop():
                stop = StopReason.CANCELLED
                break
            if elapsed >= opts.time_limit_seconds:
                stop = StopReason.TIME
                break
            progress = elapsed / opts.time_limit_seconds if opts.time_limit_seconds > 0 else 1.0
            if opts.max_iterations:
                progress = max(progress, iteration / opts.max_iterations)
            progress = min(progress, 1.0)
            temperature = t0 * opts.final_temperature_ratio**progress
        if opts.max_iterations is not None and iteration >= opts.max_iterations:
            stop = StopReason.ITERATIONS
            break
        if (
            opts.stagnation_iterations is not None
            and progress >= 0.5
            and since_best >= opts.stagnation_iterations
        ):
            stop = StopReason.STAGNATION
            break
        if iteration and iteration % curve_every == 0:
            curve.append(
                CurvePoint(
                    iteration, perf_counter() - started, temperature, ann.cost.total, best_cost
                )
            )
        iteration += 1
        since_best += 1

        kind = rng.choices(kinds, weights=opts.move_weights)[0]
        changes = ann.neighbour(kind, rng)
        if changes is None:
            continue
        if not ann.feasible(changes):
            result.invalid += 1
            continue
        moves[kind].tried += 1
        undo = ann.inverse(changes)
        before = ann.cost.total
        ann.apply(changes)
        delta = ann.cost.total - before
        if delta <= 0 or rng.random() < exp(-delta / temperature):
            moves[kind].accepted += 1
            result.accepted += 1
            if ann.cost.total < best_cost:
                best_cost, best = ann.cost.total, dict(ann.assignment)
                result.improvements += 1
                since_best = 0
                if best_cost == 0:
                    stop = StopReason.OPTIMAL
                    break
        else:
            ann.apply(undo)

    elapsed = perf_counter() - started
    curve.append(CurvePoint(iteration, elapsed, temperature, ann.cost.total, best_cost))
    result.assignment = best
    result.best_cost = best_cost
    result.iterations = iteration
    result.elapsed_seconds = elapsed
    result.stop_reason = stop
    result.curve = curve
    result.moves = moves
    return result
