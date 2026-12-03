// Explicabilité (#17), sans React : appliquer un déplacement, libellés courts.
import type { CellOption, HardConstraintId, Schedule } from '../api/client.ts'

/** Le planning après avoir mis `matchId` dans la case de `option` (échange si occupée). */
export function applyOption(schedule: Schedule, matchId: string, option: CellOption): Schedule {
  const current = schedule.assignments.find((a) => a.match_id === matchId)
  if (!current) return schedule
  return {
    assignments: schedule.assignments.map((a) => {
      if (a.match_id === matchId)
        return { match_id: matchId, slot_id: option.slot_id, field_id: option.field_id }
      if (a.match_id === option.swap_with)
        return { match_id: a.match_id, slot_id: current.slot_id, field_id: current.field_id }
      return a
    }),
  }
}

/** « +2 », « −3 », « ±0 » (signe moins typographique). */
export function formatDelta(delta: number): string {
  if (delta === 0) return '±0'
  return delta > 0 ? `+${delta}` : `−${-delta}`
}

export const HARD_SHORT: Record<HardConstraintId, string> = {
  H1: 'terrain occupé',
  H2: 'équipe déjà occupée',
  H3: 'équipe indisponible',
  H4: 'terrain indisponible',
  H5: 'repos insuffisant',
  H6: 'trop de matchs dans la journée',
  H7: 'équipes incompatibles',
  H8: 'créneau complet',
  H9: 'créneau trop peu rempli',
  H10: 'match verrouillé',
  H11: 'ordre de la phase finale',
}

export const cellKey = (slotId: string, fieldId: string) => `${slotId}|${fieldId}`
