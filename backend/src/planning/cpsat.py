"""Référence industrielle (#18) : le même problème modélisé avec OR-Tools CP-SAT.

    uv run --group cpsat python -m planning.cpsat ../datasets/medium.json --seconds 10

Le modèle est écrit directement depuis `docs/constraints.md`, sans réutiliser le solveur
maison (comme le checker) :

- une variable booléenne `x[m, s, f]` par match et par case autorisée. Les contraintes
  unaires (H3 équipe indisponible, H4 terrain fermé, H10 match verrouillé) filtrent les
  cases avant même de créer les variables ;
- chaque match est placé exactement une fois ;
- H1, H2, H5, H6, H7, H8 et H9 deviennent des contraintes linéaires sur ces booléens ;
- l'objectif est **exactement** le score de `scoring.score` (S1 à S6, mêmes poids,
  mêmes arrondis). Un test vérifie que la valeur de l'objectif égale le score recalculé.

CP-SAT renvoie aussi une **borne inférieure** prouvée du score. L'écart entre notre
recuit et cette borne mesure ce qui reste à gagner, même quand l'optimum est inconnu.

`ortools` est une dépendance optionnelle (`uv sync --group cpsat`).
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from math import ceil
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING

from planning.constraints.catalog import SoftConstraintId as S
from planning.domain.fixtures import generate_matches, locked_matches
from planning.domain.models import Match, MatchStage, Schedule, Slot, Tournament
from planning.scoring import LONG_WAIT_THRESHOLD, MOVED_FIELD, MOVED_SLOT
from planning.solver.backtracking import SolveResult, SolveStats, SolveStatus
from planning.solver.csp import Value
from planning.standings import round_loads

if TYPE_CHECKING:  # pragma: no cover
    from ortools.sat.python import cp_model

_HOUR = timedelta(hours=1)


def _total(terms: Iterable[cp_model.LinearExprT]) -> cp_model.LinearExpr:
    """Somme d'expressions CP-SAT (le `sum` natif perd le type)."""
    from ortools.sat.python import cp_model

    return cp_model.LinearExpr.sum(list(terms))


@dataclass
class CpSatResult:
    status: SolveStatus
    assignment: dict[str, Value] | None
    optimal: bool = False
    """L'optimum est prouvé (sinon : meilleure solution trouvée dans le temps imparti)."""
    objective: int | None = None
    """Score de la solution, d'après le modèle (égal à `scoring.score(...).total`)."""
    bound: int | None = None
    """Borne inférieure prouvée du score : aucun planning ne peut faire mieux."""
    seconds: float = 0.0
    first_solution_seconds: float | None = None
    """Temps jusqu'à la première solution valide."""
    stats: dict[str, int | float] = field(default_factory=dict)

    def as_solve_result(self) -> SolveResult:
        return SolveResult(self.status, self.assignment, SolveStats(elapsed_seconds=self.seconds))


def available() -> bool:
    try:
        import ortools.sat.python.cp_model  # noqa: F401
    except ImportError:
        return False
    return True


class _Model:
    def __init__(
        self,
        tournament: Tournament,
        matches: list[Match],
        reference: Schedule | None,
        optimize: bool,
    ) -> None:
        from ortools.sat.python import cp_model

        self.cp = cp_model
        self.model = cp_model.CpModel()
        self.tournament = tournament
        self.matches = matches
        self.slots = sorted(tournament.slots, key=lambda s: s.starts_at)
        teams = {t.id: t for t in tournament.teams}
        locks = locked_matches(tournament, matches)
        # Re-planification : un match déjà joué (avec un score) reste à sa place.
        results = {r.match_id for r in tournament.results}
        played = {
            a.match_id: (a.slot_id, a.field_id)
            for a in (reference.assignments if reference else [])
            if a.match_id in results
        }

        # Variables : une par case autorisée par les contraintes unaires (H3, H4, H10).
        self.x: dict[tuple[str, str, str], cp_model.IntVar] = {}
        for m in matches:
            lock = locks.get(m.id)
            for s in self.slots:
                if any(s.id in teams[t].unavailable_slots for t in m.possible_teams):
                    continue
                if lock is not None and lock.slot_id != s.id:
                    continue
                for f in tournament.fields:
                    if s.id in f.unavailable_slots:
                        continue
                    if lock is not None and lock.field_id not in (None, f.id):
                        continue
                    if m.id in played and played[m.id] != (s.id, f.id):
                        continue
                    self.x[m.id, s.id, f.id] = self.model.new_bool_var(f"x_{m.id}_{s.id}_{f.id}")

        by_match: dict[str, list[cp_model.IntVar]] = defaultdict(list)
        by_cell: dict[tuple[str, str], list[cp_model.IntVar]] = defaultdict(list)
        # y[m, s] : le match m se joue au créneau s (somme sur les terrains).
        self.y: dict[tuple[str, str], list[cp_model.IntVar]] = defaultdict(list)
        for (mid, sid, fid), var in self.x.items():
            by_match[mid].append(var)
            by_cell[sid, fid].append(var)
            self.y[mid, sid].append(var)

        for m in matches:
            self.model.add_exactly_one(by_match[m.id])  # chaque match placé une fois
        for cell in by_cell.values():
            self.model.add_at_most_one(cell)  # H1

        self.team_matches: dict[str, list[Match]] = defaultdict(list)
        for m in matches:
            for team_id in m.known_teams:
                self.team_matches[team_id].append(m)

        rules = tournament.rules
        loads = round_loads(matches)
        self._round_day: dict[tuple[tuple[str, ...], date], cp_model.IntVar] = {}
        for team in tournament.teams:
            own = self.team_matches[team.id]
            for s in self.slots:
                self.model.add(self.plays(own, s) <= 1)  # H2
            if rules.min_rest_minutes > 0:  # H5
                for i, a in enumerate(self.slots):
                    for b in self.slots[i + 1 :]:
                        gap = (b.starts_at - a.ends_at).total_seconds() / 60
                        if gap < rules.min_rest_minutes:
                            self.model.add(self.plays(own, a) + self.plays(own, b) <= 1)
            if rules.max_matches_per_team_per_day is not None:  # H6
                pool_own = [m for m in own if m.stage is MatchStage.POOL]
                for day in self.days:
                    self.model.add(
                        _total(self.plays(pool_own, s) for s in self.slots if s.day == day)
                        + _total(self.round_on_day(r, day) for r in loads.get(team.id, []))
                        <= rules.max_matches_per_team_per_day
                    )

        for inc in tournament.incompatibilities:  # H7, sur les équipes possibles
            team_a, team_b = inc.teams
            side_a = {m.id for m in matches if team_a in m.possible_teams}
            side_b = {m.id for m in matches if team_b in m.possible_teams}
            only_a = [m for m in matches if m.id in side_a - side_b]
            only_b = [m for m in matches if m.id in side_b - side_a]
            both = [m for m in matches if m.id in side_a & side_b]
            for s in self.slots:
                # Interdit : un match de A et un *autre* match de B au même créneau. Avec
                # u = « au moins un match de A seul ici » : u_A + u_B + (matchs des deux) ≤ 1.
                self.model.add(
                    self.any_plays(only_a, s) + self.any_plays(only_b, s) + self.plays(both, s) <= 1
                )

        # H11 : début du match ≥ fin de chacun de ses prédécesseurs + repos (en minutes).
        origin = self.slots[0].starts_at if self.slots else None

        def minutes(m: Match, attr: str) -> cp_model.LinearExpr:
            assert origin is not None
            return _total(
                var * int((getattr(s, attr) - origin).total_seconds() // 60)
                for s in self.slots
                for var in self.y.get((m.id, s.id), [])
            )

        by_id = {m.id: m for m in matches}
        for m in matches:
            for before in m.after:
                if before in by_id:
                    self.model.add(
                        minutes(m, "starts_at")
                        >= minutes(by_id[before], "ends_at") + rules.min_rest_minutes
                    )

        for s in self.slots:  # H8, H9
            load = _total(var for (_, sid, _), var in self.x.items() if sid == s.id)
            if s.max_matches is not None:
                self.model.add(load <= s.max_matches)
            if s.min_matches:
                self.model.add(load >= s.min_matches)

        self.objective: cp_model.LinearExprT = 0
        if optimize:
            self.objective = self._soft(reference, set(locks))
            self.model.minimize(self.objective)

    @property
    def days(self) -> list[date]:
        return sorted({s.day for s in self.slots})

    def round_on_day(self, ids: list[str], day: date) -> cp_model.IntVar:
        """Phase finale (H6) : vaut 1 si l'un des matchs `ids` d'un tour se joue ce jour-là."""
        key = (tuple(ids), day)
        if key not in self._round_day:
            z = self.model.new_bool_var(f"ko_{'_'.join(ids)}_{day}")
            on_day = [
                var
                for mid in ids
                for s in self.slots
                if s.day == day
                for var in self.y.get((mid, s.id), [])
            ]
            for var in on_day:
                self.model.add_implication(var, z)
            if not on_day:
                self.model.add(z == 0)
            self._round_day[key] = z
        return self._round_day[key]

    def any_plays(self, matches: list[Match], slot: Slot) -> cp_model.LinearExpr:
        """1 si au moins un des `matches` se joue sur `slot` (0 sinon)."""
        terms = [var for m in matches for var in self.y.get((m.id, slot.id), [])]
        if len(terms) <= 1:
            return _total(terms)
        u = self.model.new_bool_var(f"any_{slot.id}_{len(terms)}")
        for var in terms:
            self.model.add_implication(var, u)
        return _total([u])

    def plays(self, matches: list[Match], slot: Slot) -> cp_model.LinearExpr:
        return _total(var for m in matches for var in self.y.get((m.id, slot.id), []))

    def _soft(self, reference: Schedule | None, locked: set[str]) -> cp_model.LinearExprT:
        """Objectif = `scoring.score(...).total`, contrainte par contrainte."""
        w = self.tournament.effective_weights
        model = self.model
        terms: list[cp_model.LinearExprT] = []

        if w[S.PREFERRED_SLOTS]:  # S1 : un point par équipe hors de ses créneaux préférés
            preferred = {
                t.id: set(t.preferred_slots) for t in self.tournament.teams if t.preferred_slots
            }
            terms.append(
                w[S.PREFERRED_SLOTS]
                * _total(
                    var
                    * sum(
                        1 for t in self.by_id[m].teams if t in preferred and s not in preferred[t]
                    )
                    for (m, s, _), var in self.x.items()
                )
            )

        if w[S.FIELD_BALANCE]:  # S2 : arrondi(Σ |charge − moyenne|), en entiers
            n, k = len(self.matches), len(self.tournament.fields)
            deviations = []
            for f in self.tournament.fields:
                load = _total(var for (_, _, fid), var in self.x.items() if fid == f.id)
                dev = model.new_int_var(0, n * k, f"dev_{f.id}")
                model.add_abs_equality(dev, k * load - n)
                deviations.append(dev)
            # floor(D / k + 1/2) = floor((2D + k) / 2k), D = Σ |k·charge − n|
            penalty = model.new_int_var(0, n * k, "s2")
            model.add_division_equality(penalty, 2 * _total(deviations) + k, 2 * k)
            terms.append(w[S.FIELD_BALANCE] * penalty)

        if w[S.AVOID_LATE_SLOTS]:  # S3 : matchs sur le dernier créneau de chaque jour
            last = {
                day: max((s for s in self.slots if s.day == day), key=lambda s: s.starts_at)
                for day in self.days
            }
            late = {s.id for s in last.values()}
            terms.append(
                w[S.AVOID_LATE_SLOTS]
                * _total(var for (_, s, _), var in self.x.items() if s in late)
            )

        if w[S.SPREAD_OVER_DAYS] or w[S.LONG_WAIT]:
            n_days = len(self.days)
            for t in self.tournament.teams:
                own = self.team_matches[t.id]
                if not own:
                    continue
                if w[S.SPREAD_OVER_DAYS]:  # S4 : excédent par jour au-delà du quota
                    quota = ceil(len(own) / n_days)
                    for day in self.days:
                        excess = model.new_int_var(0, len(own), f"s4_{t.id}_{day}")
                        model.add(
                            excess
                            >= _total(self.plays(own, s) for s in self.slots if s.day == day)
                            - quota
                        )
                        terms.append(w[S.SPREAD_OVER_DAYS] * excess)
                if w[S.LONG_WAIT]:  # S5 : attente > 3 h entre deux matchs consécutifs
                    terms.append(w[S.LONG_WAIT] * self._long_waits(t.id, own))

        if reference is not None and w[S.STABILITY]:  # S6 : écart au planning de référence
            before = {
                a.match_id: (a.slot_id, a.field_id)
                for a in reference.assignments
                if a.match_id in self.by_id and a.match_id not in locked
            }
            terms.append(
                w[S.STABILITY]
                * _total(
                    var * (MOVED_SLOT if before[m][0] != s else MOVED_FIELD)
                    for (m, s, f), var in self.x.items()
                    if m in before and before[m] != (s, f)
                )
            )
        return _total(terms)

    def _long_waits(self, team: str, own: list[Match]) -> cp_model.LinearExprT:
        """Σ des heures d'attente au-delà de 3 h entre deux matchs **consécutifs** d'un jour.

        Le couple (a, b) est consécutif si l'équipe joue en a et en b et à aucun créneau
        entre les deux : z ≥ joue(a) + joue(b) − 1 − Σ joue(c). Le solveur minimise, donc
        z vaut exactement 1 dans ce cas et 0 sinon.
        """
        out: list[cp_model.LinearExprT] = []
        for i, a in enumerate(self.slots):
            for j in range(i + 1, len(self.slots)):
                b = self.slots[j]
                if b.day != a.day:
                    break
                wait = b.starts_at - a.ends_at
                if wait <= LONG_WAIT_THRESHOLD:
                    continue
                hours = ceil((wait - LONG_WAIT_THRESHOLD) / _HOUR)
                between = self.slots[i + 1 : j]
                z = self.model.new_bool_var(f"s5_{team}_{a.id}_{b.id}")
                self.model.add(
                    z
                    >= self.plays(own, a)
                    + self.plays(own, b)
                    - 1
                    - _total(self.plays(own, c) for c in between)
                )
                out.append(hours * z)
        return _total(out)

    @property
    def by_id(self) -> dict[str, Match]:
        return {m.id: m for m in self.matches}


def solve_cpsat(
    tournament: Tournament,
    matches: list[Match] | None = None,
    timeout_seconds: float = 10.0,
    *,
    optimize: bool = True,
    reference: Schedule | None = None,
    workers: int = 8,
    seed: int = 0,
) -> CpSatResult:
    """Résout le tournoi avec CP-SAT.

    `optimize=False` : faisabilité seule (contraintes dures), comme notre backtracking.
    `optimize=True` : minimise le score souple ; s'arrête à l'optimum prouvé ou au timeout.
    """
    from ortools.sat.python import cp_model

    class FirstSolution(cp_model.CpSolverSolutionCallback):
        """Mémorise l'instant de la première solution."""

        def __init__(self) -> None:
            super().__init__()
            self.seconds: float | None = None

        def on_solution_callback(self) -> None:
            if self.seconds is None:
                self.seconds = perf_counter() - started

    matches = generate_matches(tournament) if matches is None else matches
    started = perf_counter()
    m = _Model(tournament, matches, reference, optimize)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.01, timeout_seconds - (perf_counter() - started))
    solver.parameters.num_workers = workers
    solver.parameters.random_seed = seed
    first = FirstSolution()
    status = solver.solve(m.model, first)
    seconds = perf_counter() - started

    stats: dict[str, int | float] = {
        "variables": len(m.x),
        "branches": solver.num_branches,
        "conflicts": solver.num_conflicts,
    }
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        assignment = {mid: (sid, fid) for (mid, sid, fid), var in m.x.items() if solver.value(var)}
        return CpSatResult(
            SolveStatus.SOLVED,
            assignment,
            optimal=optimize and status == cp_model.OPTIMAL,
            objective=round(solver.objective_value) if optimize else None,
            bound=round(solver.best_objective_bound) if optimize else None,
            seconds=seconds,
            first_solution_seconds=first.seconds if first.seconds is not None else seconds,
            stats=stats,
        )
    if status == cp_model.INFEASIBLE:
        return CpSatResult(SolveStatus.INFEASIBLE, None, seconds=seconds, stats=stats)
    return CpSatResult(SolveStatus.TIMEOUT, None, seconds=seconds, stats=stats)


# --- CLI : CP-SAT face à notre solveur, sur un fichier ------------------------------------


def main(argv: list[str] | None = None) -> int:
    from planning.checker import validate
    from planning.domain import load_tournament
    from planning.planner import plan
    from planning.scoring import score
    from planning.solver.tournament import to_schedule

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("tournament", type=Path)
    parser.add_argument("--seconds", type=float, default=10.0, help="budget de chaque solveur")
    parser.add_argument("--workers", type=int, default=8, help="threads CP-SAT (défaut 8)")
    args = parser.parse_args(argv)
    if not available():
        print("ortools absent : `uv sync --group cpsat`", file=sys.stderr)
        return 2

    tournament = load_tournament(args.tournament)
    matches = generate_matches(tournament)
    print(
        f"{tournament.name} : {len(matches)} matchs, {len(tournament.slots)} créneaux × "
        f"{len(tournament.fields)} terrains\n"
    )

    started = perf_counter()
    ours = plan(tournament, timeout_seconds=args.seconds, optimization_seconds=args.seconds)
    ours_seconds = perf_counter() - started
    rows: list[tuple[str, ...]] = []
    if ours.result is not None and ours.result.assignment is not None:
        first = ours.result.stats.elapsed_seconds
        schedule = to_schedule(ours.result.assignment)
        rows.append(
            (
                "notre solveur (guidé + recuit)",
                f"{first:.3f} s",
                f"{ours_seconds:.2f} s",
                str(score(tournament, schedule, matches).total),
                "—",
                "oui" if not validate(tournament, schedule, matches) else "NON",
            )
        )
    else:
        rows.append(
            (
                "notre solveur (guidé + recuit)",
                "—",
                f"{ours_seconds:.2f} s",
                str(ours.result.status if ours.result else ours.diagnosis.feasibility),
                "—",
                "—",
            )
        )

    feasible = solve_cpsat(tournament, matches, args.seconds, optimize=False, workers=args.workers)
    optimized = solve_cpsat(tournament, matches, args.seconds, workers=args.workers)
    for label, r in (("CP-SAT (faisabilité)", feasible), ("CP-SAT (optimisation)", optimized)):
        if r.assignment is None:
            rows.append((label, "—", f"{r.seconds:.2f} s", str(r.status), "—", "—"))
            continue
        schedule = to_schedule(r.assignment)
        total = score(tournament, schedule, matches).total
        rows.append(
            (
                label,
                f"{r.first_solution_seconds:.3f} s",
                f"{r.seconds:.2f} s",
                f"{total}{' (optimal)' if r.optimal else ''}",
                "—" if r.bound is None else str(r.bound),
                "oui" if not validate(tournament, schedule, matches) else "NON",
            )
        )

    head = ("Solveur", "1re solution", "Temps total", "Score", "Borne inf.", "Valide")
    widths = [max(len(row[i]) for row in [head, *rows]) for i in range(len(head))]
    for row in [head, *rows]:
        print("  ".join(str(c).ljust(w) for c, w in zip(row, widths, strict=True)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
