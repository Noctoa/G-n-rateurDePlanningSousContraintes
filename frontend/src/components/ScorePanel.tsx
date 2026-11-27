// Score souple d'un planning : total, détail des pénalités, comparaison avec une autre génération.
import { useState } from 'react'
import type { JobView, ScoreReport } from '../api/client.ts'
import { compareScores, explainComparison } from '../lib/score.ts'
import { OptimizationSummary } from './OptimizationSummary.tsx'

export interface ComparableSchedule {
  id: string
  label: string
  score: ScoreReport
}

function Breakdown({ score }: { score: ScoreReport }) {
  return (
    <table className="table score-table">
      <thead>
        <tr>
          <th>Préférence</th>
          <th className="num">Poids</th>
          <th className="num">Pénalité</th>
          <th className="num">Points</th>
        </tr>
      </thead>
      <tbody>
        {score.constraints.map((c) => (
          <tr key={c.id} className={c.weight === 0 ? 'disabled' : ''}>
            <td>
              {c.details.length === 0 ? (
                <span>
                  {c.name} <span className="score-ok">✓ respectée</span>
                </span>
              ) : (
                <details className="score-details">
                  <summary>
                    {c.name}{' '}
                    <span className="muted small">
                      ({c.details.length} cause{c.details.length > 1 ? 's' : ''})
                    </span>
                  </summary>
                  <ul>
                    {c.details.map((d, i) => (
                      <li key={i}>{d.message}</li>
                    ))}
                  </ul>
                </details>
              )}
            </td>
            <td className="num">{c.weight === 0 ? 'désactivée' : `× ${c.weight}`}</td>
            <td className="num">{c.penalty}</td>
            <td className="num">
              <strong>{c.cost}</strong>
            </td>
          </tr>
        ))}
      </tbody>
      <tfoot>
        <tr>
          <th colSpan={3}>Total</th>
          <th className="num">{score.total}</th>
        </tr>
      </tfoot>
    </table>
  )
}

function ComparisonTable({ score, other }: { score: ScoreReport; other: ComparableSchedule }) {
  const cmp = compareScores(score, other.score)
  return (
    <div className="score-comparison">
      <p
        className={`status ${cmp.current < cmp.other ? 'ok' : cmp.current > cmp.other ? 'warning' : 'neutral'}`}
      >
        {explainComparison(cmp, other.label)}
      </p>
      <div className="table-scroll">
        <table className="table score-table">
          <thead>
            <tr>
              <th>Préférence</th>
              <th className="num">Ce planning</th>
              <th className="num">{other.label}</th>
              <th className="num">Écart</th>
            </tr>
          </thead>
          <tbody>
            {cmp.rows.map((r) => (
              <tr key={r.id} className={r.weight === 0 ? 'disabled' : ''}>
                <td>{r.name}</td>
                <td className="num">{r.current}</td>
                <td className="num">{r.other}</td>
                <td className={`num ${r.gain > 0 ? 'gain' : r.gain < 0 ? 'loss' : ''}`}>
                  {r.gain === 0 ? '=' : r.gain > 0 ? `−${r.gain}` : `+${-r.gain}`}
                </td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr>
              <th>Total</th>
              <th className="num">{cmp.current}</th>
              <th className="num">{cmp.other}</th>
              <th className="num">
                {cmp.other === cmp.current
                  ? '='
                  : cmp.other > cmp.current
                    ? `−${cmp.other - cmp.current}`
                    : `+${cmp.current - cmp.other}`}
              </th>
            </tr>
          </tfoot>
        </table>
      </div>
      {cmp.reweighted && (
        <p className="muted small">
          Les poids ont changé entre les deux générations : {other.label} est recalculée avec les
          poids de ce planning pour comparer à règles égales.
        </p>
      )}
    </div>
  )
}

export function ScorePanel({
  job,
  others,
  fileBase,
}: {
  job: JobView
  others: ComparableSchedule[]
  fileBase: string
}) {
  const [compareId, setCompareId] = useState('')
  const score = job.score
  if (!score) return null
  const other = others.find((o) => o.id === compareId)
  return (
    <section className="score-panel" aria-labelledby={`score-${job.job_id}`}>
      <div className="score-heading">
        <div>
          <h3 id={`score-${job.job_id}`}>Qualité du planning</h3>
          <p className="muted small">
            Points de pénalité sur les préférences : plus le score est bas, mieux c’est (0 = toutes
            les préférences satisfaites). Les poids se règlent à l’étape « Contraintes ».
          </p>
        </div>
        <div className="score-total">
          <span className="muted small">Score</span>
          <strong>{score.total.toLocaleString('fr-FR')}</strong>
        </div>
      </div>
      {job.optimization && (
        <OptimizationSummary optimization={job.optimization} fileBase={fileBase} />
      )}
      <Breakdown score={score} />
      {others.length > 0 && (
        <>
          <label className="field inline">
            <span>Comparer avec</span>
            <select value={compareId} onChange={(e) => setCompareId(e.target.value)}>
              <option value="">—</option>
              {others.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.label} (score {o.score.total})
                </option>
              ))}
            </select>
          </label>
          {other && <ComparisonTable score={score} other={other} />}
        </>
      )}
    </section>
  )
}
