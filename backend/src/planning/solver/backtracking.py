"""Recherche par backtracking, avec heuristiques et propagation activables une à une.

Sans option (`SearchOptions()`), c'est le backtracking chronologique de base : variables
dans l'ordre donné, valeurs dans l'ordre de leur domaine. Chaque option se branche dessus
indépendamment, pour pouvoir mesurer son gain (`python -m planning.bench`) :

- `mrv` : prendre la variable qui a le moins de valeurs encore possibles ;
- `degree` : départager par le nombre de liens vers des variables non affectées ;
- `lcv` : essayer d'abord la valeur qui retire le moins de choix aux voisines ;
- `forward_checking` : après chaque affectation, retirer des domaines des voisines les
  valeurs devenues impossibles ; un domaine vide déclenche le retour arrière tout de suite ;
- `ac3` : avant la recherche, rendre chaque couple de variables arc-cohérent.

La recherche est itérative (pile de cadres) plutôt que récursive, pour ne pas dépendre de
la limite de récursion de Python sur les gros tournois.
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from time import perf_counter

from planning.solver.csp import Constraint, Problem, Value, Variable


class SolveStatus(StrEnum):
    SOLVED = "solved"
    """Une affectation complète respectant toutes les contraintes dures a été trouvée."""
    INFEASIBLE = "infeasible"
    """Toute la recherche a été parcourue : il est **prouvé** qu'aucune solution n'existe."""
    TIMEOUT = "timeout"
    """Pas de solution trouvée dans le temps imparti. Cela ne prouve **pas** l'impossibilité."""
    CANCELLED = "cancelled"
    """Recherche interrompue à la demande de l'appelant (`should_stop`)."""


@dataclass(frozen=True)
class SearchOptions:
    """Heuristiques et propagation du backtracking générique (toutes désactivées par défaut)."""

    mrv: bool = False
    degree: bool = False
    lcv: bool = False
    forward_checking: bool = False
    ac3: bool = False

    @classmethod
    def full(cls) -> SearchOptions:
        return cls(mrv=True, degree=True, lcv=True, forward_checking=True, ac3=True)

    def label(self) -> str:
        names = [
            name
            for name, on in [
                ("MRV", self.mrv),
                ("degree", self.degree),
                ("LCV", self.lcv),
                ("FC", self.forward_checking),
                ("AC-3", self.ac3),
            ]
            if on
        ]
        return " + ".join(names) or "chronologique"


@dataclass
class SolveStats:
    nodes: int = 0
    """Nombre de couples (variable, valeur) essayés."""
    backtracks: int = 0
    """Nombre de retours arrière (une variable n'a plus aucune valeur possible)."""
    max_depth: int = 0
    """Plus grand nombre de variables affectées simultanément."""
    pruned: int = 0
    """Valeurs retirées des domaines par la propagation (AC-3 et forward checking)."""
    elapsed_seconds: float = 0.0


@dataclass
class SolveResult:
    status: SolveStatus
    assignment: dict[Variable, Value] | None
    stats: SolveStats = field(default_factory=SolveStats)
    empty_domains: list[Variable] = field(default_factory=list)
    """Variables dont le domaine est vide dès le départ (insolubilité immédiate)."""


_TIME_CHECK_EVERY = 16

StopCallback = Callable[[], bool]
"""Fonction consultée régulièrement pendant la recherche ; `True` = s'arrêter (annulation)."""


class _StoppedError(Exception):
    def __init__(self, status: SolveStatus) -> None:
        self.status = status


# --- AC-3 ---------------------------------------------------------------------------------


def _pair_constraints(problem: Problem) -> dict[Variable, dict[Variable, list[Constraint]]]:
    """Pour chaque couple de variables liées, les contraintes qu'elles partagent et dont la
    projection binaire peut retirer des valeurs (les autres n'apportent rien à AC-3)."""
    shared: dict[Variable, dict[Variable, list[Constraint]]] = {v: {} for v in problem.variables}
    for v, constraints in problem.nary_of.items():
        for c in constraints:
            if not c.may_prune_pairs():
                continue
            for u in c.variables:
                if u != v:
                    shared[v].setdefault(u, []).append(c)
    return shared


def ac3(
    problem: Problem,
    domains: dict[Variable, list[Value]],
    stats: SolveStats,
    check: Callable[[], None] = lambda: None,
) -> Variable | None:
    """Rend `domains` arc-cohérent (en place). Renvoie une variable vidée, ou `None`.

    Une contrainte n-aire est vue à travers ses projections binaires (`Constraint.supports`) :
    c'est plus faible qu'une cohérence d'arc généralisée, mais sûr.
    """
    shared = _pair_constraints(problem)
    queue = deque((x, y) for x in problem.variables for y in shared[x])
    queued = set(queue)
    while queue:
        check()
        x, y = queue.popleft()
        queued.discard((x, y))
        constraints = shared[x][y]
        dom_y = domains[y]
        kept = [
            a
            for a in domains[x]
            if any(all(c.supports(x, a, y, b) for c in constraints) for b in dom_y)
        ]
        if len(kept) == len(domains[x]):
            continue
        stats.pruned += len(domains[x]) - len(kept)
        domains[x] = kept
        if not kept:
            return x
        for z in shared[x]:
            if z != y and (z, x) not in queued:
                queue.append((z, x))
                queued.add((z, x))
    return None


# --- Recherche ----------------------------------------------------------------------------


@dataclass
class _Frame:
    var: Variable
    values: Iterator[Value]
    trail: list[tuple[Variable, list[Value]]] = field(default_factory=list)
    """Domaines d'avant le forward checking de la valeur courante, pour les restaurer."""


class _Search:
    def __init__(
        self,
        problem: Problem,
        domains: dict[Variable, list[Value]],
        options: SearchOptions,
        stats: SolveStats,
        check: Callable[[], None],
    ) -> None:
        self.problem = problem
        self.domains = domains
        self.options = options
        self.stats = stats
        self.check = check
        self.assignment: dict[Variable, Value] = {}
        self.unassigned = set(problem.variables)
        self.rank = {v: i for i, v in enumerate(problem.variables)}
        # Nombre de contraintes partagées avec chaque voisine (pour l'heuristique de degré).
        self.links: dict[Variable, Counter[Variable]] = {
            v: Counter(u for c in cs for u in c.variables if u != v)
            for v, cs in problem.nary_of.items()
        }

    # -- choix de la variable

    def legal_count(self, var: Variable) -> int:
        if self.options.forward_checking:
            return len(self.domains[var])  # les domaines sont déjà à jour
        return sum(
            1 for b in self.domains[var] if self.problem.is_consistent(var, b, self.assignment)
        )

    def degree(self, var: Variable) -> int:
        return sum(n for u, n in self.links[var].items() if u in self.unassigned)

    def select(self) -> Variable:
        if not (self.options.mrv or self.options.degree):
            return self.problem.variables[len(self.assignment)]
        candidates = list(self.unassigned)
        if self.options.mrv:
            sizes = {v: self.legal_count(v) for v in candidates}
            best = min(sizes.values())
            candidates = [v for v in candidates if sizes[v] == best]
        if self.options.degree and len(candidates) > 1:
            degrees = {v: self.degree(v) for v in candidates}
            best = max(degrees.values())
            candidates = [v for v in candidates if degrees[v] == best]
        return min(candidates, key=self.rank.__getitem__)

    # -- ordre des valeurs

    def impact(self, var: Variable, value: Value) -> int:
        """Nombre de valeurs que `var = value` retirerait aux voisines (une valeur interdite
        par deux contraintes compte deux fois : approximation suffisante pour un tri)."""
        self.assignment[var] = value
        try:
            return sum(
                len(removed)
                for c in self.problem.nary_of[var]
                for _, removed in c.prune(var, self.assignment, self.domains, self.unassigned)
            )
        finally:
            del self.assignment[var]

    def order(self, var: Variable) -> list[Value]:
        values = self.domains[var]
        if not self.options.lcv:
            return list(values)
        scores = {}
        for value in values:
            self.check()
            scores[value] = self.impact(var, value)
        return sorted(values, key=scores.__getitem__)  # tri stable : l'ordre initial départage

    # -- propagation

    def forward_check(self, var: Variable, trail: list[tuple[Variable, list[Value]]]) -> bool:
        """Filtre les domaines des voisines de `var` (déjà placée). `False` = domaine vidé."""
        saved = set()
        for c in self.problem.nary_of[var]:
            # `prune` est un générateur : on le matérialise avant de modifier les domaines.
            for u, removed in list(c.prune(var, self.assignment, self.domains, self.unassigned)):
                dom = self.domains[u]
                if u not in saved:
                    trail.append((u, dom))
                    saved.add(u)
                gone = set(removed)
                self.domains[u] = [b for b in dom if b not in gone]
                self.stats.pruned += len(dom) - len(self.domains[u])
                if not self.domains[u]:
                    return False
        return True

    def restore(self, trail: list[tuple[Variable, list[Value]]]) -> None:
        for u, dom in reversed(trail):
            self.domains[u] = dom
        trail.clear()

    # -- boucle principale

    def push(self) -> _Frame:
        var = self.select()
        self.unassigned.discard(var)
        return _Frame(var, iter(self.order(var)))

    def run(self) -> SolveStatus:
        n = len(self.problem.variables)
        if n == 0:
            return SolveStatus.SOLVED
        fc = self.options.forward_checking
        stack = [self.push()]
        while stack:
            frame = stack[-1]
            var = frame.var
            if var in self.assignment:  # on revient sur ce cadre : défaire la valeur courante
                del self.assignment[var]
                self.restore(frame.trail)

            for value in frame.values:
                self.stats.nodes += 1
                if self.stats.nodes % _TIME_CHECK_EVERY == 0:
                    self.check()
                # Avec le forward checking, toute valeur restante est déjà cohérente.
                if not fc and not self.problem.is_consistent(var, value, self.assignment):
                    continue
                self.assignment[var] = value
                if fc and not self.forward_check(var, frame.trail):
                    self.restore(frame.trail)
                    del self.assignment[var]
                    continue
                break
            else:
                stack.pop()
                self.unassigned.add(var)
                self.stats.backtracks += 1
                continue

            self.stats.max_depth = max(self.stats.max_depth, len(self.assignment))
            if len(self.assignment) == n:
                return SolveStatus.SOLVED
            stack.append(self.push())
        return SolveStatus.INFEASIBLE


def solve(
    problem: Problem,
    timeout_seconds: float | None = 10.0,
    should_stop: StopCallback | None = None,
    options: SearchOptions | None = None,
) -> SolveResult:
    options = options or SearchOptions()
    started = perf_counter()
    deadline = None if timeout_seconds is None else started + timeout_seconds
    stats = SolveStats()

    def check() -> None:
        if should_stop is not None and should_stop():
            raise _StoppedError(SolveStatus.CANCELLED)
        if deadline is not None and perf_counter() > deadline:
            raise _StoppedError(SolveStatus.TIMEOUT)

    def finish(status: SolveStatus, assignment: dict[Variable, Value] | None = None) -> SolveResult:
        stats.elapsed_seconds = perf_counter() - started
        return SolveResult(status, assignment, stats)

    domains = problem.node_consistent_domains()
    empty = [v for v in problem.variables if not domains[v]]
    if empty:
        result = finish(SolveStatus.INFEASIBLE)
        result.empty_domains = empty
        return result

    search = _Search(problem, domains, options, stats, check)
    try:
        if options.ac3 and ac3(problem, domains, stats, check) is not None:
            return finish(SolveStatus.INFEASIBLE)
        if options.forward_checking:
            # Invariant du forward checking dès le départ : une valeur restante est cohérente
            # avec l'affectation courante (ici vide ; cf. quotas minimum H9).
            for v in problem.variables:
                kept = [b for b in domains[v] if problem.is_consistent(v, b, {})]
                stats.pruned += len(domains[v]) - len(kept)
                domains[v] = kept
                if not kept:
                    return finish(SolveStatus.INFEASIBLE)
        status = search.run()
    except _StoppedError as stopped:
        return finish(stopped.status)
    return finish(status, dict(search.assignment) if status is SolveStatus.SOLVED else None)
