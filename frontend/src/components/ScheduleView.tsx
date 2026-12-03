// Visualisation du planning généré : grille créneaux × terrains, vue par équipe, exports.
import { useEffect, useState, type DragEvent } from 'react'
import {
  api,
  type CellOption,
  type JobView,
  type MatchChange,
  type MatchExplanation,
  type Schedule,
  type Tournament,
} from '../api/client.ts'
import { applyOption, cellKey, formatDelta } from '../lib/explain.ts'
import { download, slug } from '../lib/download.ts'
import { describePlace, formatDay } from '../lib/format.ts'
import {
  involves,
  placedMatches,
  poolIndex,
  teamFixtures,
  toCsv,
  toIcs,
  type PlacedMatch,
} from '../lib/schedule.ts'
import {
  changesByMatch,
  findLock,
  hasPendingChanges,
  isFieldClosed,
  pendingChanges,
  toggleFieldClosed,
  toggleLock,
} from '../lib/replan.ts'
import { isKnockout, isPlaceholder } from '../lib/knockout.ts'
import { findSlot, slotGrid } from '../lib/tournament.ts'
import { ScorePanel, type ComparableSchedule } from './ScorePanel.tsx'
import { ConflictCard } from './ValidationPanel.tsx'
import { WhyPanel } from './WhyPanel.tsx'

const POOL_COLORS = 6

function formatRest(minutes: number | null): string {
  if (minutes == null) return '—'
  if (minutes < 60) return `${minutes} min`
  const h = Math.floor(minutes / 60)
  const m = minutes % 60
  return m ? `${h} h ${String(m).padStart(2, '0')}` : `${h} h`
}

function Stat({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="stat">
      <dt>{label}</dt>
      <dd>{typeof value === 'number' ? value.toLocaleString('fr-FR') : value}</dd>
    </div>
  )
}

function SearchStats({ job }: { job: JobView }) {
  if (!job.stats) return null
  return (
    <>
      <Stat
        label="Temps de calcul"
        value={`${Math.round(job.stats.elapsed_ms).toLocaleString('fr-FR')} ms`}
      />
      <Stat label="Nœuds explorés" value={job.stats.nodes} />
      <Stat label="Retours arrière" value={job.stats.backtracks} />
    </>
  )
}

/** Résultat sans planning (insoluble, temps dépassé, annulé) : on explique pourquoi. */
function NoSchedule({ job }: { job: JobView }) {
  const title =
    job.status === 'infeasible'
      ? 'Aucun planning ne respecte toutes les contraintes'
      : job.status === 'timeout'
        ? 'Aucun planning trouvé dans le temps imparti'
        : job.status === 'cancelled'
          ? 'Génération annulée'
          : 'La génération a échoué'
  return (
    <div className="no-schedule">
      <p className={`status ${job.status === 'infeasible' ? 'error' : 'warning'}`}>{title}</p>
      {job.diagnosis && <p>{job.diagnosis.summary}</p>}
      {job.error && <p className="status error">{job.error}</p>}
      {job.stats && (
        <details className="technical-details">
          <summary>Détails du calcul</summary>
          <dl className="stats">
            <SearchStats job={job} />
          </dl>
        </details>
      )}
      {job.diagnosis?.conflicts.map((c, i) => (
        <ConflictCard key={i} conflict={c} />
      ))}
      {job.diagnosis?.minimal && (
        <p className="muted small">
          Ensemble minimal : retirer n’importe laquelle de ces contraintes rend le problème soluble.
        </p>
      )}
    </div>
  )
}

/** Re-planification depuis la grille : le brouillon du tournoi et de quoi le modifier. */
export interface ReplanControls {
  draft: Tournament
  onDraftChange: (t: Tournament) => void
  onReplan: () => void
  disabled: boolean
}

function MatchCard({
  placed,
  pool,
  selected,
  onSelect,
  locked = false,
  closing = false,
  change,
  before,
  replan,
  explaining = false,
  onExplain,
  draggable = false,
  onDragStart,
  onDragEnd,
}: {
  placed: PlacedMatch
  pool: number | undefined
  selected: string
  onSelect: (teamId: string) => void
  locked?: boolean
  /** Le terrain vient d'être fermé à ce créneau : ce match devra bouger. */
  closing?: boolean
  change?: MatchChange
  /** Ancienne place, lisible (« Sam. 10:00 · Terrain 1 »). */
  before?: string
  replan?: ReplanControls
  /** Le panneau « Pourquoi ? » explique ce match. */
  explaining?: boolean
  onExplain?: () => void
  draggable?: boolean
  onDragStart?: (e: DragEvent) => void
  onDragEnd?: () => void
}) {
  const { match } = placed
  const knockout = isKnockout(match)
  const focus = selected !== '' && involves(placed, selected)
  const dim = selected !== '' && !focus
  const team = (id: string, name: string) =>
    isPlaceholder(id) ? (
      <span className="card-team pending" title="Équipe connue après les résultats">
        {name}
      </span>
    ) : (
      <button
        className={`card-team${id === selected ? ' current' : ''}`}
        title={`Voir le programme de ${name}`}
        onClick={() => onSelect(id === selected ? '' : id)}
      >
        {name}
      </button>
    )
  const classes = [
    'match-card',
    knockout && 'knockout',
    focus && 'focus',
    dim && 'dim',
    locked && 'locked',
    closing && 'closing',
    change && 'moved',
    explaining && 'explaining',
    draggable && 'draggable',
  ]
  return (
    <div
      className={classes.filter(Boolean).join(' ')}
      data-pool={pool === undefined ? undefined : pool % POOL_COLORS}
      draggable={draggable}
      onDragStart={onDragStart}
      onDragEnd={onDragEnd}
      title={draggable ? 'Glissez ce match vers une case verte pour le déplacer' : undefined}
    >
      {(replan || onExplain) && (
        <span className="card-actions">
          {onExplain && (
            <button
              className={`card-action${explaining ? ' active' : ''}`}
              aria-pressed={explaining}
              title="Pourquoi ce match est-il ici ? Voir chaque autre case possible"
              onClick={onExplain}
            >
              ?<span className="visually-hidden">Pourquoi ce match est ici</span>
            </button>
          )}
          {replan && (
            <>
              {/* Un match de phase finale ne se verrouille pas : ses équipes peuvent changer. */}
              {!knockout && (
                <button
                  className={`card-action${locked ? ' active' : ''}`}
                  aria-pressed={locked}
                  title={
                    locked
                      ? 'Déverrouiller : ce match pourra être déplacé à la prochaine génération'
                      : 'Verrouiller ce match ici : il ne bougera pas à la prochaine génération'
                  }
                  onClick={() =>
                    replan.onDraftChange(
                      toggleLock(replan.draft, match, placed.slot.id, placed.fieldId),
                    )
                  }
                >
                  {locked ? '🔒' : '🔓'}
                  <span className="visually-hidden">
                    {locked ? 'Déverrouiller' : 'Verrouiller'}
                  </span>
                </button>
              )}
              <button
                className={`card-action${closing ? ' active danger' : ''}`}
                aria-pressed={closing}
                title={
                  closing
                    ? 'Rouvrir ce terrain à ce créneau'
                    : 'Fermer ce terrain à ce créneau (panne, intempérie…) : le match sera déplacé'
                }
                onClick={() =>
                  replan.onDraftChange(
                    toggleFieldClosed(replan.draft, placed.fieldId, placed.slot.id),
                  )
                }
              >
                ✕
                <span className="visually-hidden">
                  {closing ? 'Rouvrir le terrain' : 'Fermer le terrain'}
                </span>
              </button>
            </>
          )}
        </span>
      )}
      {team(match.home, placed.homeName)}
      <span className="card-vs">contre</span>
      {team(match.away, placed.awayName)}
      <span className="card-meta">
        {knockout ? (
          <>🏆 {match.label}</>
        ) : (
          <>
            {match.pool && `Poule ${match.pool} · `} Journée {match.round}
            {match.leg > 1 && ' retour'}
          </>
        )}
      </span>
      {closing && <span className="card-flag danger">Terrain fermé : sera déplacé</span>}
      {!closing && change && (
        <span className="card-flag" title={before ? `Avant : ${before}` : undefined}>
          {change.kind === 'added'
            ? 'Nouveau match'
            : change.kind === 'field'
              ? 'Terrain changé'
              : 'Déplacé'}
          {before && ` · avant ${before}`}
        </span>
      )}
    </div>
  )
}

/** Bandeau de re-planification : mode d'emploi, changements en attente, bouton. */
function ReplanBar({ base, replan }: { base: Tournament; replan: ReplanControls }) {
  const pending = pendingChanges(base, replan.draft)
  const parts = [
    pending.locksAdded &&
      `${pending.locksAdded} match${pending.locksAdded > 1 ? 's' : ''} verrouillé${pending.locksAdded > 1 ? 's' : ''}`,
    pending.locksRemoved &&
      `${pending.locksRemoved} déverrouillé${pending.locksRemoved > 1 ? 's' : ''}`,
    pending.closed.length > 0 &&
      `${pending.closed.length} case${pending.closed.length > 1 ? 's' : ''} de terrain fermée${pending.closed.length > 1 ? 's' : ''}`,
    pending.reopened.length > 0 &&
      `${pending.reopened.length} rouverte${pending.reopened.length > 1 ? 's' : ''}`,
    pending.scores > 0 &&
      `${pending.scores} score${pending.scores > 1 ? 's' : ''} saisi${pending.scores > 1 ? 's' : ''} (matchs joués conservés, tableau final à jour)`,
    pending.otherEdits && 'autres modifications du tournoi',
  ].filter(Boolean)
  const ready = hasPendingChanges(pending)
  return (
    <section className="replan-bar" aria-label="Re-planifier">
      <div>
        <h3>Un imprévu ? Re-planifiez sans tout chambouler</h3>
        <p className="muted small">
          🔒 verrouille un match à sa place, ✕ ferme un terrain sur un créneau. Les indisponibilités
          d’équipe se modifient dans « Contraintes ». La nouvelle génération part de ce planning et
          déplace le moins de matchs possible.
        </p>
        {ready && <p className="small">Changements en attente : {parts.join(', ')}.</p>}
      </div>
      <button
        className={ready ? 'primary' : undefined}
        disabled={replan.disabled}
        onClick={replan.onReplan}
      >
        Régénérer à partir de ce planning
      </button>
    </section>
  )
}

/** Diff avec le planning précédent (re-planification). */
function ChangesSummary({
  job,
  rows,
  describe,
}: {
  job: JobView
  rows: PlacedMatch[]
  describe: (slotId: string, fieldId: string) => string
}) {
  const changes = job.changes
  if (!changes) return null
  const byId = new Map(rows.map((p) => [p.match.id, p]))
  const moved = changes.moved.length
  const stability = job.score?.constraints.find((c) => c.id === 'S6')
  return (
    <section className="changes" aria-label="Changements par rapport au planning précédent">
      <h3>
        {moved === 0
          ? 'Aucun match déplacé'
          : `${moved} match${moved > 1 ? 's' : ''} déplacé${moved > 1 ? 's' : ''}`}{' '}
        <span className="muted small">
          · {changes.unchanged} inchangé{changes.unchanged > 1 ? 's' : ''} par rapport au planning
          précédent
        </span>
      </h3>
      {moved > 0 && (
        <ul>
          {changes.moved.map((c) => {
            const p = byId.get(c.match_id)
            return (
              <li key={c.match_id}>
                <b>{p ? `${p.homeName} – ${p.awayName}` : c.match_id}</b> :{' '}
                {c.before ? describe(c.before.slot_id, c.before.field_id) : 'nouveau match'} →{' '}
                {describe(c.after.slot_id, c.after.field_id)}
                {c.kind === 'field' && <span className="muted small"> (même horaire)</span>}
              </li>
            )
          })}
        </ul>
      )}
      {stability !== undefined && stability.cost > 0 && (
        <p className="muted small">
          Le score inclut {stability.cost} points de « {stability.name} » (S6) pour ces
          déplacements. Son poids se règle dans « Contraintes ».
        </p>
      )}
      {changes.removed.length > 0 && (
        <p className="muted small">Matchs supprimés : {changes.removed.join(', ')}</p>
      )}
    </section>
  )
}

function TeamProgramme({
  rows,
  teamId,
  name,
}: {
  rows: PlacedMatch[]
  teamId: string
  name: string
}) {
  const fixtures = teamFixtures(rows, teamId)
  const homeCount = fixtures.filter((f) => f.home).length
  return (
    <div className="programme">
      <h3>
        Programme de {name}{' '}
        <span className="muted small">
          {fixtures.length} matchs · {homeCount} à domicile · {fixtures.length - homeCount} à
          l’extérieur
        </span>
      </h3>
      <table className="table">
        <thead>
          <tr>
            <th>Jour</th>
            <th>Heure</th>
            <th>Terrain</th>
            <th>Adversaire</th>
            <th>Repos avant</th>
          </tr>
        </thead>
        <tbody>
          {fixtures.map((f) => (
            <tr key={f.placed.match.id}>
              <td>{formatDay(f.placed.slot.day)}</td>
              <td>
                {f.placed.slot.start.slice(0, 5)} – {f.placed.end}
              </td>
              <td>{f.placed.fieldName}</td>
              <td>
                {f.opponent} <span className="muted small">({f.home ? 'dom.' : 'ext.'})</span>
              </td>
              <td>{formatRest(f.restMinutes)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function ScheduleView({
  job,
  tournament,
  others = [],
  replan,
  onEdit,
  onUndo,
}: {
  job: JobView
  tournament: Tournament
  /** Autres plannings du même tournoi, pour comparer les scores. */
  others?: ComparableSchedule[]
  /** Absent : grille en lecture seule (pas de verrouillage ni de fermeture de terrain). */
  replan?: ReplanControls
  /** Déplacement manuel : enregistre le planning retouché (absent = lecture seule). */
  onEdit?: (schedule: Schedule) => Promise<void>
  /** Annule le dernier déplacement manuel (absent = rien à annuler). */
  onUndo?: () => Promise<void>
}) {
  const [selected, setSelected] = useState('')
  const [explainId, setExplainId] = useState<string | null>(null)
  const [explained, setExplained] = useState<{
    key: string
    explanation: MatchExplanation | null
    error: string | null
  } | null>(null)
  const [dragging, setDragging] = useState<string | null>(null)
  const [dropTarget, setDropTarget] = useState<string | null>(null)
  const [moving, setMoving] = useState(false)
  const [moveError, setMoveError] = useState<string | null>(null)

  // Explication du match choisi, recalculée si le planning change (après un déplacement).
  const explainKey =
    explainId && job.schedule ? `${explainId}|${JSON.stringify(job.schedule)}` : null
  useEffect(() => {
    if (!explainKey || !explainId || !job.schedule) return
    const controller = new AbortController()
    api
      .explainMatch(tournament, job.schedule, explainId, job.reference_schedule, controller.signal)
      .then((explanation) => setExplained({ key: explainKey, explanation, error: null }))
      .catch((e: unknown) => {
        if (!controller.signal.aborted)
          setExplained({
            key: explainKey,
            explanation: null,
            error: e instanceof Error ? e.message : String(e),
          })
      })
    return () => controller.abort()
  }, [explainKey, explainId, job.schedule, job.reference_schedule, tournament])

  if (!job.schedule) return <NoSchedule job={job} />
  const schedule = job.schedule
  const explainedNow = explained?.key === explainKey ? explained : null
  const explanation = explainedNow?.explanation ?? null
  const options = new Map(
    (explanation?.options ?? []).map((o) => [cellKey(o.slot_id, o.field_id), o]),
  )
  const locks = (tournament.locked_matches ?? []).length > 0

  async function run(action: () => Promise<void>) {
    setMoving(true)
    setMoveError(null)
    try {
      await action()
    } catch (e: unknown) {
      setMoveError(e instanceof Error ? e.message : String(e))
    } finally {
      setMoving(false)
    }
  }
  function move(option: CellOption) {
    if (onEdit && explainId) {
      const edit = onEdit
      const id = explainId
      void run(() => edit(applyOption(schedule, id, option)))
    }
  }
  const allowedAt = (key: string) => {
    const o = options.get(key)
    return o?.status === 'allowed' && dragging === explanation?.match_id ? o : undefined
  }
  const dropProps = (key: string) =>
    onEdit && dragging
      ? {
          onDragOver: (e: DragEvent) => {
            if (!allowedAt(key)) return
            e.preventDefault()
            e.dataTransfer.dropEffect = 'move'
            if (dropTarget !== key) setDropTarget(key)
          },
          onDragLeave: () => setDropTarget((t) => (t === key ? null : t)),
          onDrop: (e: DragEvent) => {
            const o = allowedAt(key)
            e.preventDefault()
            setDragging(null)
            setDropTarget(null)
            if (o) move(o)
          },
        }
      : {}
  const cellClass = (key: string, base?: string) => {
    const o = options.get(key)
    return [base, o && `why-${o.status}`, dropTarget === key && 'drop-target']
      .filter(Boolean)
      .join(' ')
  }
  const cellHint = (key: string) => {
    const o = options.get(key)
    if (!o) return undefined
    if (o.status === 'forbidden') return o.reasons.map((r) => r.message).join('\n')
    if (o.status === 'allowed')
      return `Autorisé${o.swap_with ? ' (échange)' : ''} : score ${formatDelta(o.score_delta ?? 0)}`
    return 'Place actuelle'
  }
  const badge = (key: string) => {
    const o = options.get(key)
    if (o?.status !== 'allowed') return null
    const delta = o.score_delta ?? 0
    const label = `${o.swap_with ? 'Échanger' : 'Déplacer ici'} (${formatDelta(delta)})`
    return onEdit ? (
      <button
        className={`cell-move ${delta < 0 ? 'better' : delta > 0 ? 'worse' : 'same'}`}
        disabled={moving}
        title={`${label} : score ${delta <= 0 ? 'inchangé ou meilleur' : 'moins bon'}`}
        onClick={() => move(o)}
      >
        {formatDelta(delta)}
        <span className="visually-hidden">{label}</span>
      </button>
    ) : (
      <span className={`cell-move ${delta < 0 ? 'better' : delta > 0 ? 'worse' : 'same'}`}>
        {formatDelta(delta)}
      </span>
    )
  }

  const rows = placedMatches(job, tournament)
  const rowById = new Map(rows.map((p) => [p.match.id, p]))
  const labelOf = (id: string) => {
    const p = rowById.get(id)
    return p ? `${p.homeName} – ${p.awayName}` : id
  }
  const pools = poolIndex(tournament)
  const { days, times } = slotGrid(tournament)
  const byCell = new Map(rows.map((p) => [`${p.slot.id}|${p.fieldId}`, p]))
  const usedSlots = new Set(rows.map((p) => p.slot.id)).size
  // L'équipe sélectionnée peut avoir disparu si le planning vient d'un autre tournoi.
  const team = tournament.teams.find((x) => x.id === selected)
  const current = team ? selected : ''
  const exported = current ? rows.filter((p) => involves(p, current)) : rows
  const fileBase = slug(team ? `${tournament.name} ${team.name}` : tournament.name)
  // Verrous et fermetures : ceux du brouillon en cours d'édition, sinon ceux du planning.
  const live = replan?.draft ?? tournament
  const changes = changesByMatch(job.changes?.moved)
  const describe = (slotId: string, fieldId: string) => describePlace(tournament, slotId, fieldId)

  const byPool = new Map<string, typeof tournament.teams>()
  for (const x of tournament.teams) {
    const key = x.pool ?? ''
    byPool.set(key, [...(byPool.get(key) ?? []), x])
  }

  return (
    <div className={`schedule${explainId ? ' with-why' : ''}`}>
      <dl className="stats">
        <Stat label="Matchs placés" value={`${rows.length} / ${job.matches.length}`} />
        <Stat label="Créneaux utilisés" value={`${usedSlots} / ${tournament.slots.length}`} />
        {job.stats && (
          <Stat
            label="Temps de calcul"
            value={`${Math.round(job.stats.elapsed_ms).toLocaleString('fr-FR')} ms`}
          />
        )}
        {job.score && <Stat label="Score (plus bas = mieux)" value={job.score.total} />}
      </dl>

      {job.violations.length > 0 && (
        <ul className="errors">
          {job.violations.map((v, i) => (
            <li key={i}>
              <b>{v.constraint}</b> {v.message}
            </li>
          ))}
        </ul>
      )}

      <div className="schedule-toolbar">
        <label className="field inline">
          <span>Afficher une équipe</span>
          <select value={current} onChange={(e) => setSelected(e.target.value)}>
            <option value="">Toutes les équipes</option>
            {[...byPool].map(([pool, teams]) => {
              const options = teams.map((x) => (
                <option key={x.id} value={x.id}>
                  {x.name}
                </option>
              ))
              return pool ? (
                <optgroup key={pool} label={`Poule ${pool}`}>
                  {options}
                </optgroup>
              ) : (
                options
              )
            })}
          </select>
        </label>
        {pools.size > 0 && (
          <span className="pool-legend">
            {[...pools].map(([pool, i]) => (
              <span key={pool} className="pool-chip" data-pool={i % POOL_COLORS}>
                Poule {pool}
              </span>
            ))}
          </span>
        )}
        <span className="spacer" />
        <button onClick={() => download(`${fileBase}.csv`, '﻿' + toCsv(exported), 'text/csv')}>
          Exporter CSV
        </button>
        <button
          onClick={() =>
            download(
              `${fileBase}.ics`,
              toIcs(exported, team ? `${tournament.name} – ${team.name}` : tournament.name),
              'text/calendar',
            )
          }
        >
          Exporter agenda (.ics)
        </button>
      </div>
      {team && (
        <p className="muted small">
          Les exports ne contiennent que les matchs de {team.name}. Cliquez à nouveau sur son nom
          pour revenir à toutes les équipes.
        </p>
      )}

      {team && <TeamProgramme rows={rows} teamId={team.id} name={team.name} />}

      <ChangesSummary job={job} rows={rows} describe={describe} />
      {replan && <ReplanBar base={tournament} replan={replan} />}

      <ScorePanel job={job} others={others} fileBase={slug(tournament.name)} />

      {(job.manual_edits ?? 0) > 0 && (
        <p className="edit-bar small">
          Planning retouché à la main ({job.manual_edits} modification
          {(job.manual_edits ?? 0) > 1 ? 's' : ''}), revérifié et enregistré.
          {onUndo && (
            <button disabled={moving} onClick={() => void run(onUndo)}>
              Annuler le dernier déplacement
            </button>
          )}
        </p>
      )}
      {moveError && <p className="errors">Déplacement refusé : {moveError}</p>}
      {!explainId && (
        <p className="muted small">
          Cliquez sur <b>?</b> d’un match pour voir pourquoi il est à cette place
          {onEdit ? ', ou glissez-le vers une autre case' : ''}.
          {locks && ' Les matchs verrouillés ne se déplacent pas.'}
        </p>
      )}

      <p className="mobile-grid-hint muted small">
        Faites défiler la grille horizontalement pour voir tous les terrains.
      </p>

      {days.map((day) => (
        <div key={day} className="day">
          <h3>{formatDay(day)}</h3>
          <div className="day-grid-wrapper">
            <table className="day-grid">
              <thead>
                <tr>
                  <th />
                  {tournament.fields.map((f) => (
                    <th key={f.id}>{f.name}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {times.map((time) => {
                  const slot = findSlot(tournament, day, time)
                  if (!slot) return null
                  return (
                    <tr key={time}>
                      <th>{time}</th>
                      {tournament.fields.map((f) => {
                        const placed = byCell.get(`${slot.id}|${f.id}`)
                        const key = cellKey(slot.id, f.id)
                        if (placed) {
                          const change = changes.get(placed.match.id)
                          const id = placed.match.id
                          const movable =
                            !!onEdit && findLock(tournament, placed.match) === undefined && !moving
                          return (
                            <td
                              key={f.id}
                              className={cellClass(key)}
                              title={cellHint(key)}
                              {...dropProps(key)}
                            >
                              {badge(key)}
                              <MatchCard
                                explaining={explainId === id}
                                onExplain={() => {
                                  setMoveError(null)
                                  setExplainId(explainId === id ? null : id)
                                }}
                                draggable={movable}
                                onDragStart={(e) => {
                                  e.dataTransfer.setData('text/plain', id)
                                  e.dataTransfer.effectAllowed = 'move'
                                  setMoveError(null)
                                  setExplainId(id)
                                  setDragging(id)
                                }}
                                onDragEnd={() => {
                                  setDragging(null)
                                  setDropTarget(null)
                                }}
                                placed={placed}
                                pool={placed.match.pool ? pools.get(placed.match.pool) : undefined}
                                selected={current}
                                onSelect={setSelected}
                                locked={findLock(live, placed.match) !== undefined}
                                closing={isFieldClosed(live, f.id, slot.id)}
                                change={change}
                                before={
                                  change?.before
                                    ? describe(change.before.slot_id, change.before.field_id)
                                    : undefined
                                }
                                replan={replan}
                              />
                            </td>
                          )
                        }
                        const closed = isFieldClosed(live, f.id, slot.id)
                        return (
                          <td
                            key={f.id}
                            className={cellClass(key, closed ? 'closed' : 'free')}
                            title={cellHint(key)}
                            {...dropProps(key)}
                          >
                            {badge(key)}
                            {closed ? 'terrain fermé' : ''}
                            {replan && (
                              <button
                                className="cell-action"
                                title={
                                  closed
                                    ? 'Rouvrir ce terrain à ce créneau'
                                    : 'Fermer ce terrain à ce créneau'
                                }
                                onClick={() =>
                                  replan.onDraftChange(
                                    toggleFieldClosed(replan.draft, f.id, slot.id),
                                  )
                                }
                              >
                                {closed ? 'Rouvrir' : 'Fermer'}
                              </button>
                            )}
                          </td>
                        )
                      })}
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>
      ))}
      {explainId && (
        <WhyPanel
          title={labelOf(explainId)}
          explanation={explanation}
          loading={!explainedNow}
          error={explainedNow?.error ?? null}
          describe={describe}
          labelOf={labelOf}
          onMove={onEdit ? move : undefined}
          moving={moving}
          onClose={() => setExplainId(null)}
        />
      )}
      {job.stats && (
        <details className="technical-details">
          <summary>Détails du calcul</summary>
          <dl className="stats">
            <SearchStats job={job} />
          </dl>
        </details>
      )}
    </div>
  )
}
