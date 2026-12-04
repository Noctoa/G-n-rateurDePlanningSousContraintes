// Phase finale (#19), sans React : réglages du tableau, saisie des scores, tours du tableau.
import type { Knockout, Match, MatchResult, Tournament } from '../api/client.ts'

/** Préfixe des équipes encore inconnues (« ?KO-F-1 »), comme côté serveur. */
export const isPlaceholder = (teamId: string) => teamId.startsWith('?')

export const isKnockout = (m: Match) => m.stage === 'knockout'

export const isResolved = (m: Match) => !isPlaceholder(m.home) && !isPlaceholder(m.away)

/** Nom affiché d'un côté du match : l'équipe si elle est connue, sinon d'où elle viendra. */
export function sideName(
  m: Match,
  side: 0 | 1,
  teamName: (id: string) => string | undefined,
): string {
  const id = side === 0 ? m.home : m.away
  if (!isPlaceholder(id)) return teamName(id) ?? id
  return m.sources?.[side] ?? 'À déterminer'
}

/** Poules du tournoi (null = poule unique), dans l'ordre d'apparition des équipes. */
export function pools(t: Tournament): (string | null)[] {
  return [...new Set(t.teams.map((team) => team.pool ?? null))]
}

const ROUND_NAMES: Record<number, string> = {
  2: 'Finale',
  4: 'Demi-finales',
  8: 'Quarts de finale',
  16: 'Huitièmes de finale',
  32: 'Seizièmes de finale',
}

export interface KnockoutCheck {
  /** Nombre total de qualifiés. */
  size: number
  /** Tours joués, du premier à la finale. */
  rounds: string[]
  /** Pourquoi ce réglage est impossible (null s'il est valide). */
  error: string | null
}

/** Mêmes règles que la validation du serveur, pour guider la saisie. */
export function checkKnockout(t: Tournament, ko: Knockout): KnockoutCheck {
  const sizes = new Map<string | null, number>()
  for (const team of t.teams) sizes.set(team.pool ?? null, (sizes.get(team.pool ?? null) ?? 0) + 1)
  const size = ko.qualifiers_per_pool * sizes.size
  const rounds: string[] = []
  for (let n = size; n >= 2 && Number.isInteger(Math.log2(n)); n /= 2) {
    rounds.push(ROUND_NAMES[n] ?? `Tour à ${n}`)
  }
  const small = [...sizes].filter(([, n]) => n < ko.qualifiers_per_pool)
  let error: string | null = null
  if (small.length > 0) {
    const names = small.map(([pool]) => pool ?? 'unique').join(', ')
    error = `La poule ${names} n’a pas ${ko.qualifiers_per_pool} équipes.`
  } else if (size < 2 || (size & (size - 1)) !== 0) {
    error = `${size} qualifié${size > 1 ? 's' : ''} au total (${sizes.size} poule${sizes.size > 1 ? 's' : ''} × ${ko.qualifiers_per_pool}) : il en faut 2, 4, 8 ou 16 pour un tableau à élimination directe.`
  } else if (ko.third_place && size < 4) {
    error = 'Pas de petite finale sans demi-finales.'
  }
  return { size, rounds, error }
}

/** Nombres de qualifiés par poule qui donnent un tableau valide. */
export function validQualifiers(t: Tournament): number[] {
  const sizes = pools(t).map((p) => t.teams.filter((team) => (team.pool ?? null) === p).length)
  // Sans équipe, aucune poule : Math.min() vaudrait Infinity et la boucle ne finirait jamais.
  const smallest = sizes.length > 0 ? Math.min(...sizes) : 0
  const out: number[] = []
  for (let q = 1; q <= smallest; q++) {
    if (checkKnockout(t, { qualifiers_per_pool: q }).error === null) out.push(q)
  }
  return out
}

export function setKnockout(t: Tournament, ko: Knockout | null): Tournament {
  // Les résultats de phase finale n'ont plus de sens si le tableau change.
  const results = (t.results ?? []).filter((r) => !r.match_id.startsWith('KO-'))
  return { ...t, knockout: ko, results }
}

/** Matchs qui dépendent (directement ou non) de `matchId`. */
export function downstream(matches: Match[], matchId: string): Set<string> {
  const out = new Set<string>()
  const stack = [matchId]
  while (stack.length > 0) {
    const current = stack.pop()!
    for (const m of matches) {
      if (m.after?.includes(current) && !out.has(m.id)) {
        out.add(m.id)
        stack.push(m.id)
      }
    }
  }
  return out
}

/**
 * Enregistre (ou efface, avec `null`) le score d'un match. Si le score change, les scores
 * des matchs de phase finale qui en dépendent sont effacés : leurs équipes peuvent changer.
 */
export function setResult(
  t: Tournament,
  matches: Match[],
  matchId: string,
  score: [number, number] | null,
): Tournament {
  const results = t.results ?? []
  const old = results.find((r) => r.match_id === matchId)
  if (old && score && old.home_score === score[0] && old.away_score === score[1]) return t
  const stale = downstream(matches, matchId)
  const kept = results.filter((r) => r.match_id !== matchId && !stale.has(r.match_id))
  const next: MatchResult[] = score
    ? [...kept, { match_id: matchId, home_score: score[0], away_score: score[1] }]
    : kept
  return { ...t, results: next }
}

export function resultOf(t: Tournament, matchId: string): MatchResult | undefined {
  return (t.results ?? []).find((r) => r.match_id === matchId)
}

/** Matchs de phase finale groupés par tour (la petite finale avec la finale). */
export function bracketRounds(matches: Match[]): Match[][] {
  const rounds = new Map<number, Match[]>()
  for (const m of matches.filter(isKnockout)) {
    rounds.set(m.round, [...(rounds.get(m.round) ?? []), m])
  }
  return [...rounds.entries()].sort(([a], [b]) => a - b).map(([, ms]) => ms)
}

/** Vainqueur d'un match joué (null si pas encore joué, ou nul). */
export function winner(m: Match, r: MatchResult | undefined): string | null {
  if (!r || !isResolved(m) || r.home_score === r.away_score) return null
  return r.home_score > r.away_score ? m.home : m.away
}

/** Remplace, pour l'affichage, les matchs de phase finale par leur version résolue. */
export function withResolved(matches: Match[], resolved: Match[] | undefined): Match[] {
  if (!resolved) return matches
  const byId = new Map(resolved.filter(isKnockout).map((m) => [m.id, m]))
  return matches.map((m) => byId.get(m.id) ?? m)
}
