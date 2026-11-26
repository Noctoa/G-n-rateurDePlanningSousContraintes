"""Mesure le gain de chaque heuristique / propagation du backtracking générique (#11).

uv run python -m planning.bench ../datasets/medium.json ../datasets/large.json [--timeout 10]

Chaque configuration résout le même problème ; les plannings trouvés sont validés par le
checker indépendant. Sortie : un tableau Markdown par jeu de données (nœuds, retours
arrière, valeurs élaguées, temps), à coller dans `docs/solver.md`.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from statistics import median

from planning.checker import validate
from planning.domain import Tournament, load_tournament
from planning.domain.fixtures import generate_matches
from planning.domain.models import Match
from planning.solver import SearchOptions, SolveResult, build_problem, solve, to_schedule
from planning.solver.guided import solve_guided

CONFIGS: list[SearchOptions] = [
    SearchOptions(),
    SearchOptions(mrv=True),
    SearchOptions(forward_checking=True),
    SearchOptions(mrv=True, forward_checking=True),
    SearchOptions(mrv=True, degree=True, forward_checking=True),
    SearchOptions(mrv=True, degree=True, lcv=True, forward_checking=True),
    SearchOptions(mrv=True, degree=True, forward_checking=True, ac3=True),
    SearchOptions.full(),
]


@dataclass
class Row:
    label: str
    result: SolveResult
    valid: bool | None
    """`None` si aucun planning n'a été trouvé."""


def _run(
    tournament: Tournament, matches: list[Match], options: SearchOptions | None, timeout: float
) -> SolveResult:
    if options is None:
        return solve_guided(tournament, matches, timeout)
    return solve(build_problem(tournament, matches), timeout, options=options)


def bench(tournament: Tournament, timeout: float, repeat: int = 1) -> list[Row]:
    matches = generate_matches(tournament)
    rows = []
    for options in [*CONFIGS, None]:
        runs = [_run(tournament, matches, options, timeout) for _ in range(repeat)]
        result = runs[0]
        result.stats.elapsed_seconds = median(r.stats.elapsed_seconds for r in runs)
        valid = (
            None
            if result.assignment is None
            else validate(tournament, to_schedule(result.assignment), matches) == []
        )
        label = "solveur guidé (production)" if options is None else options.label()
        rows.append(Row(label, result, valid))
    return rows


def render(name: str, tournament: Tournament, rows: list[Row], timeout: float) -> str:
    n = len(generate_matches(tournament))
    lines = [
        f"### {name} — {n} matchs, {len(tournament.slots)} créneaux × "
        f"{len(tournament.fields)} terrains (timeout {timeout:g} s)",
        "",
        "| Configuration | Résultat | Nœuds | Retours arrière | Profondeur max "
        "| Valeurs élaguées | Temps |",
        "|---|---|--:|--:|--:|--:|--:|",
    ]
    for row in rows:
        s = row.result.stats
        status = str(row.result.status)
        if row.valid is False:
            status += " ⚠ invalide"
        lines.append(
            f"| {row.label} | {status} | {s.nodes:,} | {s.backtracks:,} | {s.max_depth}/{n} "
            f"| {s.pruned:,} | {s.elapsed_seconds * 1000:,.0f} ms |".replace(",", " ")
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tournaments", nargs="+", help="fichiers JSON de tournoi")
    parser.add_argument("--timeout", type=float, default=10.0, help="par résolution (défaut 10)")
    parser.add_argument("--repeat", type=int, default=1, help="médiane sur N essais (défaut 1)")
    args = parser.parse_args(argv)

    invalid = False
    for path in args.tournaments:
        tournament = load_tournament(path)
        rows = bench(tournament, args.timeout, args.repeat)
        invalid |= any(row.valid is False for row in rows)
        print(render(Path(path).stem, tournament, rows, args.timeout), end="\n\n", flush=True)
    return 1 if invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
