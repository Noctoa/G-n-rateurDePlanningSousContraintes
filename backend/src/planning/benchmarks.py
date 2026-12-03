"""Benchmarks de passage à l'échelle : temps de génération quand le volume augmente (#14).

uv run --group bench python -m planning.benchmarks --sweep teams 8 16 32 64 128 \\
    --seeds 5 --timeout 10 --out ../docs/benchmarks --name volume

Pour chaque valeur du paramètre balayé et chaque graine, un tournoi aléatoire est généré
(`planning.generator`), puis résolu par chaque variante du solveur. Les plannings trouvés
sont validés par le checker indépendant. Mesures : temps total (construction du problème
comprise), nœuds, retours arrière, statut (résolu / timeout / insoluble) et score souple
du planning, avant et après recuit simulé (nombre d'itérations fixé : reproductible).

Sorties dans `--out` : `<name>.csv` (une ligne par résolution), `<name>.md` (tableau
agrégé : médianes et taux de succès) et `<name>.png` (graphiques, si matplotlib est
installé : `uv sync --group bench`).
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any

from planning.checker import validate
from planning.diagnosis import precheck
from planning.domain.fixtures import generate_matches
from planning.domain.models import Match, Tournament
from planning.generator import GeneratorParams, generate_tournament
from planning.optimizer import AnnealingOptions, anneal
from planning.scoring import score
from planning.solver import SearchOptions, SolveResult, build_problem, solve, to_schedule
from planning.solver.guided import solve_guided

Solver = Callable[[Tournament, list[Match], float], SolveResult]


def _generic(options: SearchOptions) -> Solver:
    def run(tournament: Tournament, matches: list[Match], timeout: float) -> SolveResult:
        return solve(build_problem(tournament, matches), timeout, options=options)

    return run


VARIANTS: dict[str, Solver] = {
    "guidé": solve_guided,
    "MRV + degree + FC": _generic(SearchOptions(mrv=True, degree=True, forward_checking=True)),
    "complet (+ LCV + AC-3)": _generic(SearchOptions.full()),
    "chronologique": _generic(SearchOptions()),
}
"""Le solveur guidé est celui de la production ; les autres sont le backtracking générique."""

CPSAT_VARIANTS = {"CP-SAT": False, "CP-SAT optimisé": True}
"""Référence OR-Tools (#18) : faisabilité seule, ou minimisation du score souple. Groupe
optionnel `cpsat` ; `--cpsat-workers` fixe le nombre de threads (notre solveur en a un)."""
ALL_VARIANTS = [*VARIANTS, *CPSAT_VARIANTS]

SWEEPS = {"teams": int, "density": float, "days": int, "capacity": float}


@dataclass
class Run:
    variant: str
    x: float
    seed: int
    teams: int
    matches: int
    places: int
    status: str
    """`solved`, `timeout`, `infeasible` (prouvé par la recherche) ou `precheck` (insoluble
    détecté avant la recherche)."""
    valid: bool | None
    seconds: float
    nodes: int
    backtracks: int
    score_initial: int | None
    score_final: int | None
    anneal_seconds: float | None
    bound: int | None = None
    """CP-SAT optimisé : borne inférieure prouvée du score souple."""
    first_seconds: float | None = None
    """Temps jusqu'à la première solution valide (CP-SAT optimisé : avant d'optimiser)."""


@dataclass(frozen=True)
class Task:
    variant: str
    params: GeneratorParams
    x: float
    timeout: float
    anneal_iterations: int
    cpsat_workers: int = 8
    anneal_seconds: float = 0.0
    """> 0 : recuit limité en temps (comme en production) au lieu d'un nombre d'itérations."""


def run_task(task: Task) -> Run:
    tournament = generate_tournament(task.params)
    matches = generate_matches(tournament)
    base: dict[str, Any] = {
        "variant": task.variant,
        "x": task.x,
        "seed": task.params.seed,
        "teams": len(tournament.teams),
        "matches": len(matches),
        "places": len(tournament.slots) * len(tournament.fields),
    }
    if precheck(tournament, matches):
        return Run(
            **base,
            status="precheck",
            valid=None,
            seconds=0.0,
            nodes=0,
            backtracks=0,
            score_initial=None,
            score_final=None,
            anneal_seconds=None,
        )

    if task.variant in CPSAT_VARIANTS:
        return _run_cpsat(task, tournament, matches, base)
    started = perf_counter()
    result = VARIANTS[task.variant](tournament, matches, task.timeout)
    seconds = perf_counter() - started
    valid = score_initial = score_final = anneal_seconds = None
    if result.assignment is not None:
        valid = validate(tournament, to_schedule(result.assignment), matches) == []
        score_initial = score(tournament, to_schedule(result.assignment), matches).total
        if (task.anneal_iterations or task.anneal_seconds) and valid:
            options = (
                AnnealingOptions(time_limit_seconds=task.anneal_seconds, seed=0)
                if task.anneal_seconds
                else AnnealingOptions(
                    time_limit_seconds=600, max_iterations=task.anneal_iterations, seed=0
                )
            )
            optimized = anneal(tournament, matches, result.assignment, options)
            score_final, anneal_seconds = optimized.best_cost, optimized.elapsed_seconds
    return Run(
        **base,
        status=str(result.status),
        valid=valid,
        seconds=seconds,
        nodes=result.stats.nodes,
        backtracks=result.stats.backtracks,
        score_initial=score_initial,
        score_final=score_final,
        anneal_seconds=anneal_seconds,
        first_seconds=seconds if result.assignment is not None else None,
    )


def _run_cpsat(
    task: Task, tournament: Tournament, matches: list[Match], base: dict[str, Any]
) -> Run:
    from planning.cpsat import solve_cpsat

    optimize = CPSAT_VARIANTS[task.variant]
    r = solve_cpsat(
        tournament, matches, task.timeout, optimize=optimize, workers=task.cpsat_workers
    )
    valid = total = None
    if r.assignment is not None:
        schedule = to_schedule(r.assignment)
        valid = validate(tournament, schedule, matches) == []
        total = score(tournament, schedule, matches).total
    return Run(
        **base,
        status=str(r.status),
        valid=valid,
        seconds=r.seconds,
        nodes=int(r.stats.get("branches", 0)),
        backtracks=int(r.stats.get("conflicts", 0)),
        score_initial=total,
        score_final=None,
        anneal_seconds=None,
        bound=r.bound,
        first_seconds=r.first_solution_seconds,
    )


def tasks(
    sweep: str,
    values: Sequence[float],
    seeds: int,
    variants: Sequence[str],
    base: GeneratorParams,
    timeout: float,
    anneal_iterations: int,
    cpsat_workers: int = 8,
    anneal_seconds: float = 0.0,
) -> list[Task]:
    out = []
    for value in values:
        for seed in range(seeds):
            params = replace(base, **{sweep: SWEEPS[sweep](value)}, seed=seed)
            for variant in variants:
                # Le recuit ne dépend pas du solveur : on ne le mesure que sur la production.
                iterations = anneal_iterations if variant == "guidé" else 0
                seconds = anneal_seconds if variant == "guidé" else 0.0
                out.append(
                    Task(variant, params, value, timeout, iterations, cpsat_workers, seconds)
                )
    return out


def run_all(task_list: list[Task], jobs: int) -> list[Run]:
    runs: list[Run] = []
    if jobs <= 1:
        iterator: Any = map(run_task, task_list)
    else:
        pool = ProcessPoolExecutor(jobs)
        iterator = pool.map(run_task, task_list)
    for i, run in enumerate(iterator, 1):
        runs.append(run)
        print(
            ("\r" if sys.stderr.isatty() else "")
            + f"[{i}/{len(task_list)}] {run.variant} x={run.x:g} graine {run.seed} : "
            f"{run.status} en {run.seconds:.2f} s",
            end="\033[K" if sys.stderr.isatty() else "\n",
            file=sys.stderr,
            flush=True,
        )
    print(file=sys.stderr)
    if jobs > 1:
        pool.shutdown()
    return runs


# --- Agrégation ---------------------------------------------------------------------------


@dataclass
class Summary:
    variant: str
    x: float
    matches: int
    places: int
    runs: int
    solved: int
    infeasible: int
    """Insolubles prouvés (pré-vérification ou recherche exhaustive)."""
    time_median: float | None
    """Médiane sur les résolutions réussies uniquement."""
    time_max: float | None
    nodes_median: float | None
    backtracks_median: float | None
    score_initial: float | None
    score_final: float | None
    invalid: int
    bound: float | None = None
    optimal: int = 0
    """CP-SAT optimisé : résolutions où l'optimum est prouvé (score = borne)."""
    first_median: float | None = None


def _median(values: list[float]) -> float | None:
    return median(values) if values else None


def summarize(runs: list[Run]) -> list[Summary]:
    groups: dict[tuple[str, float], list[Run]] = {}
    for run in runs:
        groups.setdefault((run.variant, run.x), []).append(run)
    out = []
    for (variant, x), group in groups.items():
        ok = [r for r in group if r.status == "solved"]
        out.append(
            Summary(
                variant=variant,
                x=x,
                matches=round(median(r.matches for r in group)),
                places=round(median(r.places for r in group)),
                runs=len(group),
                solved=len(ok),
                infeasible=sum(r.status in ("infeasible", "precheck") for r in group),
                time_median=_median([r.seconds for r in ok]),
                time_max=max((r.seconds for r in ok), default=None),
                nodes_median=_median([r.nodes for r in ok]),
                backtracks_median=_median([r.backtracks for r in ok]),
                score_initial=_median([r.score_initial for r in ok if r.score_initial is not None]),
                score_final=_median([r.score_final for r in ok if r.score_final is not None]),
                invalid=sum(r.valid is False for r in group),
                bound=_median([r.bound for r in ok if r.bound is not None]),
                optimal=sum(r.bound is not None and r.score_initial == r.bound for r in ok),
                first_median=_median([r.first_seconds for r in ok if r.first_seconds is not None]),
            )
        )
    return out


def _fmt_time(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    return f"{seconds * 1000:.0f} ms" if seconds < 1 else f"{seconds:.2f} s"


def _fmt_int(value: float | None) -> str:
    return "—" if value is None else f"{value:,.0f}".replace(",", " ")


def render_markdown(summaries: list[Summary], sweep: str, title: str) -> str:
    anneal = any(s.score_final is not None for s in summaries)
    head = (
        f"| {sweep} | Variante | Matchs | Places | Succès | 1re solution | Temps médian "
        "| Temps max | Nœuds | Retours arrière | Score souple |"
    )
    lines = [f"### {title}", "", head, "|--:|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|"]
    for s in summaries:
        success = f"{s.solved}/{s.runs}"
        if s.infeasible:
            success += f" ({s.infeasible} insol.)"
        if s.invalid:
            success += " ⚠ invalide"
        soft = _fmt_int(s.score_initial)
        if anneal and s.score_final is not None:
            soft += f" → {_fmt_int(s.score_final)}"
        if s.bound is not None:
            soft += f" (borne {_fmt_int(s.bound)}"
            soft += f", optimum prouvé {s.optimal}/{s.solved})" if s.optimal else ")"
        lines.append(
            f"| {s.x:g} | {s.variant} | {s.matches} | {s.places} | {success} "
            f"| {_fmt_time(s.first_median)} | {_fmt_time(s.time_median)} "
            f"| {_fmt_time(s.time_max)} "
            f"| {_fmt_int(s.nodes_median)} | {_fmt_int(s.backtracks_median)} | {soft} |"
        )
    return "\n".join(lines) + "\n"


def write_csv(path: Path, runs: list[Run]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=[field.name for field in fields(Run)])
        writer.writeheader()
        for run in runs:
            writer.writerow(asdict(run))


def read_csv(path: Path) -> list[Run]:
    def parse(name: str, value: str) -> Any:
        if value == "":
            return None
        if name in ("variant", "status"):
            return value
        if name == "valid":
            return value == "True"
        if name in ("x", "seconds", "anneal_seconds", "first_seconds"):
            return float(value)
        return int(value)

    with path.open(encoding="utf-8") as f:
        return [Run(**{k: parse(k, v) for k, v in row.items()}) for row in csv.DictReader(f)]


# --- Graphiques ---------------------------------------------------------------------------

LABELS = {
    "teams": "nombre d'équipes",
    "density": "densité d'indisponibilités par équipe",
    "days": "nombre de jours (places disponibles)",
    "capacity": "places / matchs visées",
}


def plot(summaries: list[Summary], runs: list[Run], sweep: str, title: str, path: Path) -> bool:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib absent : `uv sync --group bench` pour les graphiques", file=sys.stderr)
        return False

    variants = list(dict.fromkeys(s.variant for s in summaries))
    colors = dict(
        zip(
            variants,
            ["#2f5bea", "#e8833a", "#9a5bd6", "#7f8c8d", "#c0392b", "#3aa37a"],
            strict=False,
        )
    )
    fig, axes = plt.subplots(2, 2, figsize=(11, 7.5))
    (ax_time, ax_success), (ax_nodes, ax_score) = axes
    log_x = sweep == "teams"

    for variant in variants:
        rows = sorted((s for s in summaries if s.variant == variant), key=lambda s: s.x)
        color = colors[variant]
        solved = [r for r in runs if r.variant == variant and r.status == "solved"]
        ax_time.scatter(
            [r.x for r in solved], [r.seconds for r in solved], color=color, alpha=0.25, s=12
        )
        pts = [(s.x, s.time_median) for s in rows if s.time_median is not None]
        if pts:
            ax_time.plot(*zip(*pts, strict=True), "o-", color=color, label=variant)
        ax_success.plot(
            [s.x for s in rows],
            [100 * s.solved / s.runs for s in rows],
            "o-",
            color=color,
            label=variant,
        )
        pts = [(s.x, s.nodes_median) for s in rows if s.nodes_median]
        if pts:
            ax_nodes.plot(*zip(*pts, strict=True), "o-", color=color, label=f"{variant} — nœuds")
        pts = [(s.x, s.backtracks_median) for s in rows if s.backtracks_median]
        if pts:
            ax_nodes.plot(*zip(*pts, strict=True), "x--", color=color, alpha=0.7)

    timeouts = [r.seconds for r in runs if r.status == "timeout"]
    if timeouts:
        ax_time.axhline(min(timeouts), color="#c33", lw=0.8, ls=":", label="timeout")

    guided = sorted(
        (s for s in summaries if s.score_initial is not None and s.score_final is not None),
        key=lambda s: s.x,
    )
    if guided:
        xs = [s.x for s in guided]
        ax_score.plot(
            xs,
            [s.score_initial for s in guided],
            "o--",
            color="#a8b8f0",
            label="planning du backtracking",
        )
        ax_score.plot(
            xs, [s.score_final for s in guided], "o-", color="#2f5bea", label="après recuit simulé"
        )
    cpsat = sorted(
        (s for s in summaries if s.bound is not None and s.score_initial is not None),
        key=lambda s: s.x,
    )
    if cpsat:
        xs = [s.x for s in cpsat]
        ax_score.plot(
            xs, [s.score_initial for s in cpsat], "s-", color="#3aa37a", label="CP-SAT optimisé"
        )
        ax_score.plot(
            xs,
            [s.bound for s in cpsat],
            "v:",
            color="#3aa37a",
            alpha=0.7,
            label="borne inférieure CP-SAT",
        )
    if guided or cpsat:
        ax_score.legend(fontsize=8)
    else:
        ax_score.set_visible(False)

    ax_time.set(yscale="log", ylabel="temps de résolution (s, log)", title="Temps (réussites)")
    ax_success.set(ylabel="résolus sous timeout (%)", ylim=(-5, 105), title="Taux de succès")
    ax_nodes.set(yscale="log", ylabel="médiane (log)", title="Nœuds (—) et retours arrière (- -)")
    ax_score.set(ylabel="score souple (plus bas = mieux)", title="Score souple")
    for ax in (ax_time, ax_success, ax_nodes, ax_score):
        ax.set_xlabel(LABELS[sweep])
        ax.grid(alpha=0.3)
        if log_x:
            ax.set_xscale("log", base=2)
            ax.set_xticks(sorted({s.x for s in summaries}))
            ax.get_xaxis().set_major_formatter(matplotlib.ticker.ScalarFormatter())
    ax_time.legend(fontsize=8)
    ax_success.legend(fontsize=8)
    fig.suptitle(title, fontsize=13, fontweight="bold")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return True


# --- CLI ----------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--sweep",
        nargs="+",
        metavar=("PARAM", "VALEUR"),
        default=["teams", "8", "16", "32", "64"],
        help=f"paramètre balayé ({', '.join(SWEEPS)}) puis ses valeurs",
    )
    parser.add_argument("--seeds", type=int, default=5, help="graines par valeur (défaut 5)")
    parser.add_argument("--timeout", type=float, default=10.0, help="par résolution (défaut 10)")
    parser.add_argument(
        "--variants",
        nargs="+",
        choices=ALL_VARIANTS,
        default=list(VARIANTS),
        help="CP-SAT et « CP-SAT optimisé » demandent `uv sync --group cpsat`",
    )
    parser.add_argument(
        "--anneal-seconds",
        type=float,
        default=0.0,
        help="recuit limité en temps (arrêt aussi sur stagnation) au lieu d'itérations",
    )
    parser.add_argument("--cpsat-workers", type=int, default=8, help="threads de CP-SAT (défaut 8)")
    parser.add_argument(
        "--anneal-iterations",
        type=int,
        default=20_000,
        help="itérations de recuit sur le planning guidé (0 = sans)",
    )
    parser.add_argument("--jobs", type=int, default=1, help="processus en parallèle (défaut 1)")
    parser.add_argument("--out", type=Path, default=Path("bench-results"))
    parser.add_argument("--name", default=None, help="préfixe des fichiers (défaut : PARAM)")
    parser.add_argument("--title", default=None)
    parser.add_argument(
        "--from-csv",
        action="store_true",
        help="ne rien relancer : relire <out>/<name>.csv et refaire tableau + graphiques",
    )
    # Paramètres fixes du générateur (ceux qui ne sont pas balayés).
    defaults = GeneratorParams()
    parser.add_argument("--teams", type=int, default=defaults.teams)
    parser.add_argument("--density", type=float, default=defaults.density)
    parser.add_argument("--days", type=int, default=None)
    parser.add_argument("--capacity", type=float, default=defaults.capacity)
    args = parser.parse_args(argv)

    sweep, *raw = args.sweep
    if sweep not in SWEEPS or not raw:
        parser.error(f"--sweep : un paramètre parmi {', '.join(SWEEPS)} suivi de valeurs")
    values = [float(v) for v in raw]
    base = GeneratorParams(
        teams=args.teams, density=args.density, days=args.days, capacity=args.capacity
    )
    name = args.name or sweep
    fixed = {k: getattr(base, k) for k in SWEEPS if k != sweep and getattr(base, k) is not None}
    title = args.title or (
        f"Balayage « {sweep} » — {args.seeds} graines, timeout {args.timeout:g} s ("
        + ", ".join(f"{k}={v}" for k, v in fixed.items())
        + ")"
    )
    args.out.mkdir(parents=True, exist_ok=True)
    csv_path = args.out / f"{name}.csv"

    if args.from_csv:
        runs = read_csv(csv_path)
    else:
        task_list = tasks(
            sweep,
            values,
            args.seeds,
            args.variants,
            base,
            args.timeout,
            args.anneal_iterations,
            args.cpsat_workers,
            args.anneal_seconds,
        )
        runs = run_all(task_list, args.jobs)
        write_csv(csv_path, runs)

    summaries = summarize(runs)
    markdown = render_markdown(summaries, sweep, title)
    (args.out / f"{name}.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    if plot(summaries, runs, sweep, title, args.out / f"{name}.png"):
        print(f"graphiques : {args.out / f'{name}.png'}")
    return 1 if any(s.invalid for s in summaries) else 0


if __name__ == "__main__":
    raise SystemExit(main())
