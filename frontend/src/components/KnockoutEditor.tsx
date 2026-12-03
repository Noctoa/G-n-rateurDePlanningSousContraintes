// Réglages de la phase finale (#19) : qualifiés par poule et petite finale.
import type { Tournament } from '../api/client.ts'
import { checkKnockout, pools, setKnockout, validQualifiers } from '../lib/knockout.ts'

export function KnockoutEditor({
  tournament,
  onChange,
}: {
  tournament: Tournament
  onChange: (t: Tournament) => void
}) {
  const ko = tournament.knockout ?? null
  const choices = validQualifiers(tournament)
  const poolCount = pools(tournament).length
  const check = ko ? checkKnockout(tournament, ko) : null

  if (tournament.teams.length < 2) {
    return <p className="muted small">Ajoutez d’abord des équipes.</p>
  }
  return (
    <>
      <label className="checkbox">
        <input
          type="checkbox"
          checked={ko !== null}
          disabled={!ko && choices.length === 0}
          onChange={(e) =>
            onChange(
              setKnockout(
                tournament,
                e.target.checked
                  ? {
                      qualifiers_per_pool: choices.includes(2) ? 2 : choices[0],
                      third_place: false,
                    }
                  : null,
              ),
            )
          }
        />
        <span>
          Ajouter une phase finale à élimination directe après{' '}
          {poolCount > 1 ? 'les poules' : 'le championnat'}
        </span>
      </label>
      {!ko && choices.length === 0 && (
        <p className="muted small">
          Impossible avec ces poules : le nombre total de qualifiés doit être 2, 4, 8 ou 16.
        </p>
      )}
      {ko && (
        <>
          <div className="grid-2">
            <label className="field">
              <span>Qualifiés par poule</span>
              <span className="muted small">
                Les premiers du classement de chaque poule ({poolCount} poule
                {poolCount > 1 ? 's' : ''}).
              </span>
              <select
                value={ko.qualifiers_per_pool}
                onChange={(e) =>
                  onChange(
                    setKnockout(tournament, { ...ko, qualifiers_per_pool: Number(e.target.value) }),
                  )
                }
              >
                {[...new Set([...choices, ko.qualifiers_per_pool])]
                  .sort((a, b) => a - b)
                  .map((q) => (
                    <option key={q} value={q}>
                      {q} — {q * poolCount} qualifiés
                    </option>
                  ))}
              </select>
            </label>
            <label className="checkbox">
              <input
                type="checkbox"
                checked={ko.third_place ?? false}
                disabled={!ko.third_place && (check?.size ?? 0) < 4}
                onChange={(e) =>
                  onChange(setKnockout(tournament, { ...ko, third_place: e.target.checked }))
                }
              />
              <span>Petite finale (3e place) entre les perdants des demi-finales</span>
            </label>
          </div>
          {check?.error ? (
            <p className="errors small" role="alert">
              {check.error}
            </p>
          ) : (
            <p className="muted small">
              {check?.rounds.join(' → ')}
              {ko.third_place ? ' (+ petite finale)' : ''}. Les 1ers de poule affrontent d’abord des
              qualifiés d’une autre poule (1A–2B, 1B–2A…). Chaque tour se joue après la fin du
              précédent, repos minimum compris.
            </p>
          )}
        </>
      )}
    </>
  )
}
