// Re-planification (#16), sans React : verrous, terrains fermés à la dernière minute,
// changements en attente par rapport au planning affiché, diff ancien / nouveau.
import type { LockedMatch, Match, MatchChange, Tournament } from '../api/client.ts'

const sameTeams = (lock: LockedMatch, match: Match) =>
  new Set([lock.teams[0], lock.teams[1], match.home, match.away]).size === 2 &&
  lock.teams.includes(match.home)

/** Verrou du match, s'il y en a un (désigné par ses équipes et la manche). Les verrous ne
 * désignent que des matchs de poule : deux équipes peuvent se retrouver en phase finale. */
export function findLock(t: Tournament, match: Match): LockedMatch | undefined {
  if (match.stage === 'knockout') return undefined
  return (t.locked_matches ?? []).find(
    (lock) => sameTeams(lock, match) && (lock.leg ?? 1) === match.leg,
  )
}

/** Verrouille le match à sa place actuelle (créneau et terrain), ou le déverrouille. */
export function toggleLock(
  t: Tournament,
  match: Match,
  slotId: string,
  fieldId: string,
): Tournament {
  const locks = t.locked_matches ?? []
  const current = findLock(t, match)
  if (current) return { ...t, locked_matches: locks.filter((lock) => lock !== current) }
  const lock: LockedMatch = {
    teams: [match.home, match.away],
    leg: match.leg,
    slot_id: slotId,
    field_id: fieldId,
  }
  return { ...t, locked_matches: [...locks, lock] }
}

export function removeLock(t: Tournament, index: number): Tournament {
  return { ...t, locked_matches: (t.locked_matches ?? []).filter((_, i) => i !== index) }
}

export function isFieldClosed(t: Tournament, fieldId: string, slotId: string): boolean {
  return t.fields.find((f) => f.id === fieldId)?.unavailable_slots?.includes(slotId) ?? false
}

/** Ferme (panne, intempérie…) ou rouvre un terrain sur un créneau. */
export function toggleFieldClosed(t: Tournament, fieldId: string, slotId: string): Tournament {
  return {
    ...t,
    fields: t.fields.map((f) => {
      if (f.id !== fieldId) return f
      const closed = f.unavailable_slots ?? []
      return {
        ...f,
        unavailable_slots: closed.includes(slotId)
          ? closed.filter((s) => s !== slotId)
          : [...closed, slotId],
      }
    }),
  }
}

const lockId = (lock: LockedMatch) =>
  `${[...lock.teams].sort().join('-')}|${lock.leg ?? 1}|${lock.slot_id}|${lock.field_id ?? ''}`

const closures = (t: Tournament) =>
  new Set(t.fields.flatMap((f) => (f.unavailable_slots ?? []).map((s) => `${f.id}|${s}`)))

export interface PendingChanges {
  locksAdded: number
  locksRemoved: number
  closed: string[]
  reopened: string[]
  /** Scores ajoutés, modifiés ou effacés (#19). */
  scores: number
  /** Autres modifications du tournoi (équipes, règles…), hors verrous, terrains et scores. */
  otherEdits: boolean
}

/** Ce que le brouillon `draft` change par rapport au tournoi `base` du planning affiché. */
export function pendingChanges(base: Tournament, draft: Tournament): PendingChanges {
  const before = new Set((base.locked_matches ?? []).map(lockId))
  const after = new Set((draft.locked_matches ?? []).map(lockId))
  const closedBefore = closures(base)
  const closedAfter = closures(draft)
  const strip = (t: Tournament) =>
    JSON.stringify({
      ...t,
      locked_matches: [],
      results: [],
      fields: t.fields.map((f) => ({ ...f, unavailable_slots: [] })),
    })
  const scoreKey = (t: Tournament) =>
    new Map((t.results ?? []).map((r) => [r.match_id, `${r.home_score}-${r.away_score}`]))
  const scoresBefore = scoreKey(base)
  const scoresAfter = scoreKey(draft)
  const scoreIds = new Set([...scoresBefore.keys(), ...scoresAfter.keys()])
  return {
    locksAdded: [...after].filter((x) => !before.has(x)).length,
    locksRemoved: [...before].filter((x) => !after.has(x)).length,
    closed: [...closedAfter].filter((x) => !closedBefore.has(x)),
    reopened: [...closedBefore].filter((x) => !closedAfter.has(x)),
    scores: [...scoreIds].filter((id) => scoresBefore.get(id) !== scoresAfter.get(id)).length,
    otherEdits: strip(base) !== strip(draft),
  }
}

export const hasPendingChanges = (p: PendingChanges) =>
  p.locksAdded + p.locksRemoved + p.closed.length + p.reopened.length + p.scores > 0 || p.otherEdits

/** Changements du diff indexés par match, pour marquer les cartes de la grille. */
export function changesByMatch(moved: MatchChange[] | undefined): Map<string, MatchChange> {
  return new Map((moved ?? []).map((c) => [c.match_id, c]))
}
