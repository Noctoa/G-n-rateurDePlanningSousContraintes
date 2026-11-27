// Comparaison de deux plannings par leur score souple (fonctions pures, sans React).
import type { CurvePoint, ScoreReport, SoftConstraintId } from '../api/client.ts'

export interface ComparisonRow {
  id: SoftConstraintId
  name: string
  weight: number
  /** Coût dans le planning affiché. */
  current: number
  /** Coût dans l'autre planning, recalculé avec les poids du planning affiché. */
  other: number
  /** `other - current` : positif = le planning affiché fait mieux sur cette contrainte. */
  gain: number
}

export interface Comparison {
  rows: ComparisonRow[]
  current: number
  other: number
  /** Les poids des deux générations diffèrent : l'autre a été recalculée. */
  reweighted: boolean
}

/**
 * Compare deux plannings avec **les mêmes poids** (ceux du planning affiché) : les pénalités
 * brutes ne dépendent pas des poids, on peut donc recalculer le coût de l'autre.
 */
export function compareScores(current: ScoreReport, other: ScoreReport): Comparison {
  const penalties = new Map(other.constraints.map((c) => [c.id, c]))
  let reweighted = false
  const rows = current.constraints.map((c) => {
    const o = penalties.get(c.id)
    if (o && o.weight !== c.weight) reweighted = true
    const otherCost = (o?.penalty ?? 0) * c.weight
    return {
      id: c.id,
      name: c.name,
      weight: c.weight,
      current: c.cost,
      other: otherCost,
      gain: otherCost - c.cost,
    }
  })
  return {
    rows,
    current: current.total,
    other: rows.reduce((sum, r) => sum + r.other, 0),
    reweighted,
  }
}

const list = (rows: ComparisonRow[], sign: 1 | -1) =>
  rows
    .filter((r) => Math.sign(r.gain) === sign)
    .sort((a, b) => Math.abs(b.gain) - Math.abs(a.gain))
    .map((r) => `${r.name} (${sign > 0 ? '−' : '+'}${Math.abs(r.gain)})`)
    .join(', ')

/** Phrase d'explication : qui gagne, de combien, et grâce à quelles contraintes. */
export function explainComparison(cmp: Comparison, otherLabel: string): string {
  const diff = cmp.other - cmp.current
  if (diff === 0 && cmp.rows.every((r) => r.gain === 0)) {
    return `Ce planning et ${otherLabel} ont exactement les mêmes pénalités.`
  }
  const better = diff > 0
  const head =
    diff === 0
      ? `Ce planning et ${otherLabel} sont à égalité (${cmp.current} points)`
      : `Ce planning est ${better ? 'meilleur' : 'moins bon'} que ${otherLabel} de ${Math.abs(diff)} point${Math.abs(diff) > 1 ? 's' : ''} (${cmp.current} contre ${cmp.other})`
  const wins = list(cmp.rows, 1)
  const losses = list(cmp.rows, -1)
  const parts = [
    wins && `il fait mieux sur ${wins}`,
    losses && `${otherLabel} fait mieux sur ${losses}`,
  ].filter(Boolean)
  return `${head}${parts.length ? ' : ' + parts.join(' ; ') : ''}.`
}

/** Courbe du recuit simulé au format CSV (même colonnes que `planning.optimize --csv`). */
export function curveCsv(curve: CurvePoint[]): string {
  const rows = curve.map((p) =>
    [p.iteration, p.elapsed_ms, p.temperature, p.current, p.best].join(','),
  )
  return ['iteration,temps_ms,temperature,score_courant,meilleur', ...rows].join('\n') + '\n'
}
