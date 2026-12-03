// Panneau « Pourquoi ? » (#17) : pourquoi ce match est ici, et ce qui l'empêche d'être ailleurs.
import type { CellOption, HardConstraintId, MatchExplanation } from '../api/client.ts'
import { HARD_SHORT, formatDelta } from '../lib/explain.ts'

function DeltaBadge({ delta }: { delta: number }) {
  const tone = delta < 0 ? 'better' : delta > 0 ? 'worse' : 'same'
  return (
    <span
      className={`delta-badge ${tone}`}
      title={
        delta < 0
          ? `Le score baisserait de ${-delta} (mieux)`
          : delta > 0
            ? `Le score augmenterait de ${delta} (moins bien)`
            : 'Le score ne changerait pas'
      }
    >
      {formatDelta(delta)}
    </span>
  )
}

export function WhyPanel({
  title,
  explanation,
  loading,
  error,
  describe,
  labelOf,
  onMove,
  moving,
  onClose,
}: {
  /** « Lions – Aigles ». */
  title: string
  explanation: MatchExplanation | null
  loading: boolean
  error: string | null
  /** « sam. 10:00 · Terrain 1 ». */
  describe: (slotId: string, fieldId: string) => string
  /** Libellé d'un autre match (échange). */
  labelOf: (matchId: string) => string
  /** Absent : lecture seule (pas de déplacement manuel). */
  onMove?: (option: CellOption) => void
  moving: boolean
  onClose: () => void
}) {
  const e = explanation
  const allowed = e
    ? e.options
        .filter((o) => o.status === 'allowed')
        .sort((a, b) => (a.score_delta ?? 0) - (b.score_delta ?? 0))
    : []
  const forbidden = e ? e.options.filter((o) => o.status === 'forbidden') : []
  const where = (o: CellOption) => (
    <>
      <b>{describe(o.slot_id, o.field_id)}</b>
      {o.swap_with && <span className="muted"> (échange avec {labelOf(o.swap_with)})</span>}
    </>
  )

  return (
    <section
      className="why-panel"
      aria-label={`Pourquoi ${title} est placé ici`}
      aria-busy={loading}
    >
      <header>
        <div>
          <p className="eyebrow">Pourquoi ce match est ici ?</p>
          <h3>{title}</h3>
          {e && (
            <p className="muted small">
              Actuellement : {describe(e.current.slot_id, e.current.field_id)}
            </p>
          )}
        </div>
        <button className="icon-button" title="Fermer l’explication" onClick={onClose}>
          ✕
        </button>
      </header>

      {error && <p className="errors">{error}</p>}
      {!e && loading && <p className="muted">Analyse de chaque case…</p>}
      {e && (
        <>
          <p className="why-summary">{e.summary}</p>
          <ul className="why-legend">
            <li>
              <span className="legend-swatch allowed" /> {e.allowed} case{e.allowed > 1 ? 's' : ''}{' '}
              autorisée{e.allowed > 1 ? 's' : ''}
            </li>
            <li>
              <span className="legend-swatch forbidden" /> {e.forbidden} interdite
              {e.forbidden > 1 ? 's' : ''}
              {e.forbidden > 0 && ' : '}
              {Object.entries(e.forbidden_by)
                .map(([id, n]) => `${HARD_SHORT[id as HardConstraintId]} (${n})`)
                .join(', ')}
            </li>
          </ul>
          {onMove && allowed.length > 0 && (
            <p className="muted small">
              Glissez la carte vers une case verte de la grille, ou choisissez ci-dessous. Le
              planning est revérifié et enregistré.
            </p>
          )}

          {allowed.length > 0 && (
            <>
              <h4>Cases autorisées, de la meilleure à la moins bonne</h4>
              <ul className="why-list">
                {allowed.map((o) => (
                  <li key={`${o.slot_id}|${o.field_id}`}>
                    <DeltaBadge delta={o.score_delta ?? 0} />
                    <span className="why-line">
                      {where(o)}
                      {o.score_details.length > 0 && (
                        <span className="muted small">
                          {' '}
                          ·{' '}
                          {o.score_details
                            .map((d) => `${d.name} ${formatDelta(d.delta)}`)
                            .join(', ')}
                        </span>
                      )}
                    </span>
                    {onMove && (
                      <button disabled={moving} onClick={() => onMove(o)}>
                        {o.swap_with ? 'Échanger' : 'Déplacer ici'}
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            </>
          )}

          {forbidden.length > 0 && (
            <details className="why-forbidden">
              <summary>
                <h4>Cases interdites ({forbidden.length})</h4>
              </summary>
              <ul className="why-list">
                {forbidden.map((o) => (
                  <li
                    key={`${o.slot_id}|${o.field_id}`}
                    title={o.reasons.map((r) => r.message).join('\n')}
                  >
                    <span className="why-line">
                      {where(o)} : {o.reasons[0]?.message}
                      {o.reasons.length > 1 && (
                        <span className="muted small">
                          {' '}
                          (+{o.reasons.length - 1} autre{o.reasons.length > 2 ? 's' : ''})
                        </span>
                      )}
                    </span>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </>
      )}
    </section>
  )
}
