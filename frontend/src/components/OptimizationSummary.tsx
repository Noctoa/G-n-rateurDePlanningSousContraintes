// Résultat du recuit simulé : avant / après, courbe score vs itérations, export CSV.
import type { CurvePoint, OptimizationView } from '../api/client.ts'
import { download } from '../lib/download.ts'
import { curveCsv } from '../lib/score.ts'

const STOP_REASON: Record<OptimizationView['stop_reason'], string> = {
  optimal: 'toutes les préférences sont satisfaites',
  time: 'durée maximale atteinte',
  iterations: 'nombre maximal d’itérations atteint',
  stagnation: 'le score ne s’améliorait plus',
  cancelled: 'arrêt demandé',
}

const MOVE_LABEL: Record<keyof OptimizationView['moves'], string> = {
  move: 'Déplacer un match',
  swap: 'Échanger deux matchs',
  slot_swap: 'Échanger deux créneaux',
}

const fr = (n: number) => n.toLocaleString('fr-FR')

function Curve({ curve }: { curve: CurvePoint[] }) {
  const w = 600
  const h = 180
  const pad = { left: 36, right: 8, top: 8, bottom: 22 }
  const maxIt = Math.max(curve[curve.length - 1]?.iteration ?? 1, 1)
  const maxScore = Math.max(...curve.map((p) => p.current), 1)
  const x = (it: number) => pad.left + ((w - pad.left - pad.right) * it) / maxIt
  const y = (v: number) => pad.top + (h - pad.top - pad.bottom) * (1 - v / maxScore)
  const points = (key: 'current' | 'best') =>
    curve.map((p) => `${x(p.iteration).toFixed(1)},${y(p[key]).toFixed(1)}`).join(' ')
  const ticks = [0, Math.round(maxScore / 2), maxScore]
  return (
    <svg
      className="optimization-curve"
      viewBox={`0 0 ${w} ${h}`}
      role="img"
      aria-label={`Score en fonction des itérations : de ${curve[0]?.best} à ${curve[curve.length - 1]?.best}`}
    >
      {ticks.map((v) => (
        <g key={v}>
          <line className="grid" x1={pad.left} x2={w - pad.right} y1={y(v)} y2={y(v)} />
          <text x={pad.left - 6} y={y(v) + 4} textAnchor="end">
            {v}
          </text>
        </g>
      ))}
      <text x={pad.left} y={h - 4}>
        0
      </text>
      <text x={w - pad.right} y={h - 4} textAnchor="end">
        {fr(maxIt)} itérations
      </text>
      <polyline className="current" points={points('current')} />
      <polyline className="best" points={points('best')} />
    </svg>
  )
}

export function OptimizationSummary({
  optimization: o,
  fileBase,
}: {
  optimization: OptimizationView
  fileBase: string
}) {
  const gain = o.initial_score - o.final_score
  const pct = o.initial_score ? Math.round((100 * gain) / o.initial_score) : 0
  return (
    <div className="optimization">
      <p className={`status ${gain > 0 ? 'ok' : 'neutral'}`}>
        {gain > 0
          ? `Préférences améliorées par recuit simulé : score ${o.initial_score} → ${o.final_score} (−${pct} %).`
          : o.initial_score === 0
            ? 'Le premier planning trouvé satisfaisait déjà toutes les préférences.'
            : `Aucune amélioration trouvée : le premier planning (score ${o.initial_score}) est conservé.`}
      </p>
      {o.curve.length > 1 && (
        <figure>
          <Curve curve={o.curve} />
          <figcaption className="muted small">
            <span className="legend best" /> meilleur score <span className="legend current" />{' '}
            score courant (le recuit accepte parfois de moins bons plannings pour sortir des
            impasses)
          </figcaption>
        </figure>
      )}
      <details className="technical-details">
        <summary>Détails de l’optimisation</summary>
        <p className="small">
          {fr(o.iterations)} itérations en {fr(Math.round(o.elapsed_ms))} ms · arrêt :{' '}
          {STOP_REASON[o.stop_reason]} · {fr(o.accepted)} mouvements acceptés · {fr(o.invalid)}{' '}
          voisins rejetés car ils violaient une règle obligatoire · température initiale{' '}
          {o.initial_temperature.toLocaleString('fr-FR', { maximumFractionDigits: 2 })}
        </p>
        <table className="table score-table">
          <thead>
            <tr>
              <th>Voisinage</th>
              <th className="num">Essayés</th>
              <th className="num">Acceptés</th>
            </tr>
          </thead>
          <tbody>
            {(Object.keys(MOVE_LABEL) as (keyof typeof MOVE_LABEL)[]).map((k) => (
              <tr key={k}>
                <td>{MOVE_LABEL[k]}</td>
                <td className="num">{fr(o.moves[k]?.tried ?? 0)}</td>
                <td className="num">{fr(o.moves[k]?.accepted ?? 0)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <button onClick={() => download(`${fileBase}-recuit.csv`, curveCsv(o.curve), 'text/csv')}>
          Exporter la courbe (CSV)
        </button>
      </details>
    </div>
  )
}
