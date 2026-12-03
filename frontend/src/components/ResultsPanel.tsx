// Résultats (#19) : saisie des scores, classements de poule et tableau final.
// Les scores sont enregistrés dans le brouillon du tournoi ; le serveur calcule les
// classements et remplit le tableau (`POST /api/tournaments/results`).
import { useState } from 'react'
import type { Match, PoolStanding, ResultsView, Tournament } from '../api/client.ts'
import {
  bracketRounds,
  isKnockout,
  isResolved,
  resultOf,
  setResult,
  sideName,
  winner,
} from '../lib/knockout.ts'

function ScoreInputs({
  match,
  tournament,
  matches,
  onChange,
  disabled = false,
}: {
  match: Match
  tournament: Tournament
  matches: Match[]
  onChange: (t: Tournament) => void
  disabled?: boolean
}) {
  const saved = resultOf(tournament, match.id)
  const savedText: [string, string] = saved
    ? [String(saved.home_score), String(saved.away_score)]
    : ['', '']
  // Saisie en cours (un seul côté rempli) : gardée localement jusqu'à ce que les deux le soient.
  const [draft, setDraft] = useState<{ base: string; values: [string, string] } | null>(null)
  const base = savedText.join('-')
  const values = draft?.base === base ? draft.values : savedText
  const draw = isKnockout(match) && values[0] !== '' && values[0] === values[1]

  function update(side: 0 | 1, text: string) {
    const next: [string, string] = side === 0 ? [text, values[1]] : [values[0], text]
    setDraft({ base, values: next })
    if (next[0] === '' && next[1] === '') {
      onChange(setResult(tournament, matches, match.id, null))
      return
    }
    const [h, a] = next.map(Number)
    const complete = next.every((v) => v !== '' && Number.isInteger(Number(v)) && Number(v) >= 0)
    if (!complete) return
    if (isKnockout(match) && h === a) return // pas de nul en phase finale
    onChange(setResult(tournament, matches, match.id, [h, a]))
  }

  const label = (side: string) => `Buts de ${side} (${match.label ?? match.id})`
  return (
    <span className={`score-inputs${draw ? ' invalid' : ''}`}>
      <input
        type="number"
        min={0}
        inputMode="numeric"
        aria-label={label('l’équipe à domicile')}
        disabled={disabled}
        value={values[0]}
        onChange={(e) => update(0, e.target.value)}
      />
      <span aria-hidden="true">–</span>
      <input
        type="number"
        min={0}
        inputMode="numeric"
        aria-label={label('l’équipe à l’extérieur')}
        disabled={disabled}
        value={values[1]}
        onChange={(e) => update(1, e.target.value)}
      />
      {draw && (
        <span className="score-hint" role="alert">
          Pas de nul : comptez les tirs au but
        </span>
      )}
    </span>
  )
}

function StandingTable({
  standing,
  name,
  qualifiers,
}: {
  standing: PoolStanding
  name: (id: string) => string
  qualifiers: number
}) {
  return (
    <div className="standing">
      <h4>
        {standing.pool ? `Poule ${standing.pool}` : 'Classement'}{' '}
        <span className="muted small">
          {standing.played}/{standing.total} matchs joués
          {standing.complete ? ' · terminée' : ''}
        </span>
      </h4>
      <table className="table standing-table">
        <thead>
          <tr>
            <th scope="col">#</th>
            <th scope="col">Équipe</th>
            <th scope="col" title="Matchs joués">
              J
            </th>
            <th scope="col" title="Gagnés – nuls – perdus">
              G-N-P
            </th>
            <th scope="col" title="Différence de buts">
              Diff.
            </th>
            <th scope="col" title="Points (3 la victoire, 1 le nul)">
              Pts
            </th>
          </tr>
        </thead>
        <tbody>
          {standing.rows.map((row, i) => (
            <tr key={row.team_id} className={i < qualifiers ? 'qualified' : undefined}>
              <td>{i + 1}</td>
              <td>
                {name(row.team_id)}
                {i < qualifiers && standing.complete && (
                  <span className="badge-ok small"> qualifié</span>
                )}
              </td>
              <td>{row.played}</td>
              <td>
                {row.won}-{row.drawn}-{row.lost}
              </td>
              <td>{row.goal_difference > 0 ? `+${row.goal_difference}` : row.goal_difference}</td>
              <td>
                <b>{row.points}</b>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function ResultsPanel({
  tournament,
  view,
  error,
  onChange,
  when,
}: {
  /** Brouillon du tournoi : les scores y sont enregistrés. */
  tournament: Tournament
  /** Classements et tableau calculés par le serveur (null pendant le calcul). */
  view: ResultsView | null
  error: string | null
  onChange: (t: Tournament) => void
  /** Date et terrain d'un match dans le planning affiché (« Sam. 10:00 · Terrain 1 »). */
  when: (matchId: string) => string | undefined
}) {
  const [openPool, setOpenPool] = useState<string | null>(null)
  if (!view) {
    return (
      <p className="muted small" role="status">
        {error ? `Résultats indisponibles : ${error}` : 'Calcul des classements…'}
      </p>
    )
  }
  const names = new Map(tournament.teams.map((t) => [t.id, t.name]))
  const name = (id: string) => names.get(id) ?? id
  const matches = view.matches
  const rounds = bracketRounds(matches)
  const qualifiers = tournament.knockout?.qualifiers_per_pool ?? 1
  const scored = (tournament.results ?? []).length
  const poolKey = (pool: string | null) => pool ?? ''

  return (
    <section className="results" aria-labelledby="results-title">
      <div className="results-heading">
        <h3 id="results-title">Résultats et classements</h3>
        <p className="muted small">
          {scored} score{scored > 1 ? 's' : ''} saisi{scored > 1 ? 's' : ''} sur {matches.length}{' '}
          matchs. Les qualifiés sont connus quand tous les matchs de leur poule ont un score ; le
          vainqueur de chaque match passe au tour suivant.
        </p>
        {view.champion && (
          <p className="champion" role="status">
            🏆 Vainqueur du tournoi : <b>{name(view.champion)}</b>
          </p>
        )}
      </div>

      <div className="standings">
        {view.standings.map((s) => (
          <StandingTable
            key={poolKey(s.pool)}
            standing={s}
            name={name}
            qualifiers={tournament.knockout ? qualifiers : 0}
          />
        ))}
      </div>

      {rounds.length > 0 && (
        <>
          <h4>Tableau final</h4>
          <div className="bracket" role="list" aria-label="Tableau final">
            {rounds.map((round) => (
              <div className="bracket-round" role="listitem" key={round[0].round}>
                {round.map((m) => {
                  const r = resultOf(tournament, m.id)
                  const won = winner(m, r)
                  const placed = when(m.id)
                  return (
                    <div key={m.id} className={`bracket-match${isResolved(m) ? '' : ' pending'}`}>
                      <div className="bracket-label">
                        <b>{m.label}</b>
                        {placed && <span className="muted small"> · {placed}</span>}
                      </div>
                      {([0, 1] as const).map((side) => {
                        const id = side === 0 ? m.home : m.away
                        return (
                          <div
                            key={side}
                            className={`bracket-team${won === id ? ' winner' : ''}${won && won !== id ? ' loser' : ''}`}
                          >
                            {sideName(m, side, (x) => names.get(x))}
                          </div>
                        )
                      })}
                      <ScoreInputs
                        match={m}
                        tournament={tournament}
                        matches={matches}
                        onChange={onChange}
                        disabled={!isResolved(m)}
                      />
                    </div>
                  )
                })}
              </div>
            ))}
          </div>
        </>
      )}

      <h4>Scores des poules</h4>
      {view.standings.map((s) => {
        const own = matches.filter((m) => !isKnockout(m) && m.pool === s.pool)
        const key = poolKey(s.pool)
        const open = openPool === key || view.standings.length === 1
        return (
          <details
            key={key}
            className="pool-scores"
            open={open}
            onToggle={(e) => {
              const isOpen = (e.currentTarget as HTMLDetailsElement).open
              if (isOpen !== open) setOpenPool(isOpen ? key : null)
            }}
          >
            <summary>
              {s.pool ? `Poule ${s.pool}` : 'Matchs'} — {s.played}/{s.total} scores
            </summary>
            <table className="table score-table">
              <tbody>
                {own.map((m) => (
                  <tr key={m.id}>
                    <td className="muted small">{when(m.id) ?? `Journée ${m.round}`}</td>
                    <td className="home">{name(m.home)}</td>
                    <td>
                      <ScoreInputs
                        match={m}
                        tournament={tournament}
                        matches={matches}
                        onChange={onChange}
                      />
                    </td>
                    <td>{name(m.away)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </details>
        )
      })}
    </section>
  )
}
