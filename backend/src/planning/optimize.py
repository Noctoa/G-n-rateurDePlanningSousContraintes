"""Recuit simulé en ligne de commande : avant / après, et courbe score vs itérations.

uv run python -m planning.optimize ../datasets/medium.json --seconds 5 \\
    --csv courbe.csv --svg courbe.svg

Le CSV (une ligne par point de la courbe) se réutilise dans un tableur ; le SVG est un
graphique autonome, prêt à glisser dans une présentation.
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

from planning.domain import Tournament, load_tournament
from planning.optimizer import AnnealingOptions, AnnealingResult, CurvePoint
from planning.planner import plan
from planning.scoring import score
from planning.solver import to_schedule


def write_csv(path: Path, curve: list[CurvePoint]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["iteration", "temps_ms", "temperature", "score_courant", "meilleur"])
        for p in curve:
            writer.writerow(
                [
                    p.iteration,
                    round(p.elapsed_seconds * 1000, 1),
                    round(p.temperature, 4),
                    p.current,
                    p.best,
                ]
            )


def curve_svg(curve: list[CurvePoint], title: str) -> str:
    """Graphique SVG autonome : score courant (clair) et meilleur score (foncé)."""
    width, height = 720, 360
    left, right, top, bottom = 56, 16, 40, 44
    plot_w, plot_h = width - left - right, height - top - bottom
    max_it = max(curve[-1].iteration, 1)
    max_score = max(max(p.current for p in curve), 1)

    def xy(it: int, value: int) -> str:
        return f"{left + plot_w * it / max_it:.1f},{top + plot_h * (1 - value / max_score):.1f}"

    def line(values: list[tuple[int, int]], color: str, w: float) -> str:
        pts = " ".join(xy(i, v) for i, v in values)
        return f'<polyline fill="none" stroke="{color}" stroke-width="{w}" points="{pts}"/>'

    ticks_y = [round(max_score * k / 4) for k in range(5)]
    ticks_x = [round(max_it * k / 4) for k in range(5)]
    grid = "".join(
        f'<line x1="{left}" x2="{width - right}" y1="{y}" y2="{y}" stroke="#e3e6ec"/>'
        f'<text x="{left - 8}" y="{y + 4}" text-anchor="end">{v}</text>'
        for v in ticks_y
        for y in [top + plot_h * (1 - v / max_score)]
    ) + "".join(
        f'<text x="{left + plot_w * v / max_it:.1f}" y="{height - bottom + 18}" '
        f'text-anchor="middle">{v:,}</text>'.replace(",", " ")
        for v in ticks_x
    )
    first, last = curve[0], curve[-1]
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" \
font-family="system-ui, sans-serif" font-size="12" fill="#444">
<rect width="100%" height="100%" fill="#fff"/>
<text x="{left}" y="22" font-size="15" font-weight="600" fill="#1c2230">{title}</text>
<text x="{width - right}" y="22" text-anchor="end">score {first.best} → {last.best}</text>
{grid}
{line([(p.iteration, p.current) for p in curve], "#a8b8f0", 1.2)}
{line([(p.iteration, p.best) for p in curve], "#2f5bea", 2.4)}
<text x="{left + plot_w / 2}" y="{height - 8}" text-anchor="middle">itérations</text>
<text transform="translate(14 {top + plot_h / 2}) rotate(-90)" text-anchor="middle">score \
(plus bas = mieux)</text>
<g transform="translate({width - right - 190} {top + 8})">
<line x1="0" x2="18" y1="0" y2="0" stroke="#2f5bea" stroke-width="2.4"/>
<text x="24" y="4">meilleur score</text>
<line x1="0" x2="18" y1="18" y2="18" stroke="#a8b8f0" stroke-width="1.2"/>
<text x="24" y="22">score courant</text>
</g>
</svg>
"""


def _n(x: int) -> str:
    return f"{x:,}".replace(",", " ")


def render(
    tournament: Tournament, before: dict[str, int], after: dict[str, int], o: AnnealingResult
) -> str:
    gain = o.initial_cost - o.best_cost
    pct = 100 * gain / o.initial_cost if o.initial_cost else 0.0
    lines = [
        f"{tournament.name} — recuit simulé : score {o.initial_cost} → {o.best_cost} "
        f"(−{gain}, −{pct:.0f} %)",
        f"{_n(o.iterations)} itérations en {o.elapsed_seconds:.2f} s, arrêt : {o.stop_reason} ; "
        f"{_n(o.accepted)} acceptées, {_n(o.invalid)} voisins invalides rejetés, "
        f"T₀ = {o.initial_temperature:.2f}",
        "",
        "contrainte                     avant   après",
    ]
    for name in before:
        lines.append(f"{name:<30} {before[name]:>5}   {after[name]:>5}")
    lines += ["", "voisinage    essayés   acceptés"]
    for kind, stats in o.moves.items():
        lines.append(f"{kind.value:<12} {stats.tried:>7}   {stats.accepted:>8}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tournament", help="fichier JSON du tournoi")
    parser.add_argument("--timeout", type=float, default=10.0, help="recherche initiale (s)")
    parser.add_argument("--seconds", type=float, default=5.0, help="budget du recuit (s)")
    parser.add_argument("--seed", type=int, default=0, help="graine aléatoire")
    parser.add_argument("--csv", type=Path, help="exporter la courbe en CSV")
    parser.add_argument("--svg", type=Path, help="exporter la courbe en SVG")
    args = parser.parse_args(argv)

    tournament = load_tournament(args.tournament)
    initial = plan(tournament, args.timeout)
    if initial.result is None or initial.result.assignment is None:
        print(f"Pas de planning valide à optimiser : {initial.diagnosis.summary}")
        return 1
    start = dict(initial.result.assignment)
    report = plan(
        tournament,
        args.timeout,
        optimization_seconds=args.seconds,
        annealing=AnnealingOptions(seed=args.seed),
    )
    assert report.optimization is not None and report.result is not None
    assert report.result.assignment is not None

    def costs(assignment: dict[str, tuple[str, str]]) -> dict[str, int]:
        rep = score(tournament, to_schedule(assignment), report.matches)
        return {f"{c.id} {c.name}": c.cost for c in rep.constraints} | {"total": rep.total}

    print(render(tournament, costs(start), costs(report.result.assignment), report.optimization))
    if args.csv:
        write_csv(args.csv, report.optimization.curve)
        print(f"\ncourbe : {args.csv}")
    if args.svg:
        args.svg.write_text(
            curve_svg(report.optimization.curve, f"Recuit simulé — {tournament.name}"),
            encoding="utf-8",
        )
        print(f"graphique : {args.svg}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
