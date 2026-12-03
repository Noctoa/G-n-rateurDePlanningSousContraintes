// Client HTTP typé vers le backend FastAPI.
// Les types reflètent le contrat OpenAPI exposé par le backend (http://localhost:8000/docs).
// En dev, Vite proxifie /api vers http://localhost:8000 (voir vite.config.ts).

// --- Tournoi (entrée) -------------------------------------------------------------------

export interface Team {
  id: string
  name: string
  pool?: string | null
  unavailable_slots?: string[]
  preferred_slots?: string[]
}

export interface Venue {
  id: string
  name: string
  unavailable_slots?: string[]
}

export interface Slot {
  id: string
  day: string // AAAA-MM-JJ
  start: string // HH:MM
  duration_minutes: number
  min_matches?: number
  max_matches?: number | null
}

export interface Incompatibility {
  teams: [string, string]
  reason?: string | null
}

export interface Rules {
  min_rest_minutes?: number
  max_matches_per_team_per_day?: number | null
}

export type TournamentFormat = 'round_robin' | 'double_round_robin'

export type SoftConstraintId = 'S1' | 'S2' | 'S3' | 'S4' | 'S5' | 'S6'

/** Match fixé à l'avance (H10), désigné par ses équipes (dans n'importe quel ordre). */
export interface LockedMatch {
  teams: [string, string]
  /** 1 = aller, 2 = retour. */
  leg?: number
  slot_id: string
  /** Absent : n'importe quel terrain du créneau. */
  field_id?: string | null
}

/** Phase finale à élimination directe après les poules (#19). */
export interface Knockout {
  /** Qualifiés par poule ; le total doit être 2, 4, 8, 16… */
  qualifiers_per_pool: number
  /** Petite finale entre les perdants des demi-finales. */
  third_place?: boolean
}

/** Score d'un match joué. En phase finale, pas de nul (tirs au but compris). */
export interface MatchResult {
  match_id: string
  home_score: number
  away_score: number
}

export interface Tournament {
  $schema?: string
  name: string
  description?: string | null
  format?: TournamentFormat
  teams: Team[]
  fields: Venue[]
  slots: Slot[]
  incompatibilities?: Incompatibility[]
  rules?: Rules
  locked_matches?: LockedMatch[]
  knockout?: Knockout | null
  /** Scores saisis : ils classent les poules et remplissent le tableau final. */
  results?: MatchResult[]
  /** Poids des contraintes souples ; les absents prennent leur valeur par défaut. */
  weights?: Partial<Record<SoftConstraintId, number>>
}

// --- Résultats --------------------------------------------------------------------------

export type HardConstraintId =
  'H1' | 'H2' | 'H3' | 'H4' | 'H5' | 'H6' | 'H7' | 'H8' | 'H9' | 'H10' | 'H11'

export interface Match {
  id: string
  /** En phase finale, « ?KO-F-1 » tant que l'équipe n'est pas connue. */
  home: string
  away: string
  /** Journée de poule, ou numéro du tour en phase finale. */
  round: number
  leg: number
  pool: string | null
  stage?: 'pool' | 'knockout'
  /** Phase finale : « Demi-finale 1 », « Finale »… */
  label?: string | null
  /** Phase finale : d'où viennent les équipes (« 1er poule A », « Vainqueur Demi-finale 1 »). */
  sources?: [string, string] | null
  /** Matchs qui doivent être terminés avant celui-ci (H11). */
  after?: string[]
}

export interface StandingRow {
  team_id: string
  played: number
  won: number
  drawn: number
  lost: number
  goals_for: number
  goals_against: number
  goal_difference: number
  points: number
}

export interface PoolStanding {
  pool: string | null
  /** Dans l'ordre du classement. */
  rows: StandingRow[]
  played: number
  total: number
  complete: boolean
}

/** Classements, tableau final rempli d'après les scores, et vainqueur s'il est connu. */
export interface ResultsView {
  standings: PoolStanding[]
  matches: Match[]
  results: MatchResult[]
  champion: string | null
}

export interface Assignment {
  match_id: string
  slot_id: string
  field_id: string
}

export interface Schedule {
  assignments: Assignment[]
}

export interface ConstraintRef {
  id: HardConstraintId
  label: string
}

export interface Conflict {
  source: 'precheck' | 'search'
  constraints: ConstraintRef[]
  explanation: string
  suggestions: string[]
}

export interface Diagnosis {
  feasibility: 'feasible' | 'infeasible' | 'unknown'
  summary: string
  conflicts: Conflict[]
  minimal: boolean | null
}

export interface Violation {
  constraint: HardConstraintId | null
  message: string
  matches: string[]
  slots: string[]
}

export interface SearchStats {
  nodes: number
  backtracks: number
  max_depth: number
  elapsed_ms: number
}

export type JobStatus =
  'pending' | 'running' | 'solved' | 'infeasible' | 'timeout' | 'cancelled' | 'error'

export const FINAL_STATUSES: ReadonlySet<JobStatus> = new Set([
  'solved',
  'infeasible',
  'timeout',
  'cancelled',
  'error',
])

export interface JobCreated {
  job_id: string
  tournament_id: string
  status: JobStatus
}

export interface JobView {
  job_id: string
  tournament_id: string
  status: JobStatus
  tournament_name: string
  timeout_seconds: number
  optimization_seconds: number
  created_at: string
  started_at: string | null
  finished_at: string | null
  matches: Match[]
  schedule: Schedule | null
  stats: SearchStats | null
  diagnosis: Diagnosis | null
  violations: Violation[]
  score: ScoreReport | null
  optimization: OptimizationView | null
  /** Re-planification : planning précédent, et ce qui a changé par rapport à lui. */
  reference_schedule?: Schedule | null
  changes?: ScheduleChanges | null
  /** Déplacements faits à la main depuis la génération. */
  manual_edits?: number
  error: string | null
}

// --- Explicabilité : pourquoi ce match est ici (#17) -------------------------------------

export interface Reason {
  constraint: HardConstraintId | null
  /** Une ligne, avec des noms (pas d'identifiants). */
  message: string
}

export interface ScoreDelta {
  id: SoftConstraintId
  name: string
  /** Négatif = mieux. */
  delta: number
}

export interface CellOption {
  slot_id: string
  field_id: string
  status: 'current' | 'allowed' | 'forbidden'
  /** Case occupée : les deux matchs échangeraient leurs places. */
  swap_with: string | null
  reasons: Reason[]
  score_delta: number | null
  score_details: ScoreDelta[]
}

export interface MatchExplanation {
  match_id: string
  current: Assignment
  score: number
  summary: string
  allowed: number
  forbidden: number
  forbidden_by: Partial<Record<HardConstraintId, number>>
  options: CellOption[]
}

export interface MatchChange {
  match_id: string
  /** `slot` : nouveau créneau ; `field` : même créneau, autre terrain ; `added` : nouveau match. */
  kind: 'slot' | 'field' | 'added'
  before: Assignment | null
  after: Assignment
}

export interface ScheduleChanges {
  unchanged: number
  moved: MatchChange[]
  removed: string[]
}

/** Recuit simulé appliqué au premier planning trouvé. */
export interface OptimizationView {
  initial_score: number
  final_score: number
  iterations: number
  accepted: number
  improvements: number
  invalid: number
  elapsed_ms: number
  stop_reason: 'optimal' | 'time' | 'iterations' | 'stagnation' | 'cancelled'
  initial_temperature: number
  moves: Record<'move' | 'swap' | 'slot_swap', { tried: number; accepted: number }>
  curve: CurvePoint[]
}

export interface CurvePoint {
  iteration: number
  elapsed_ms: number
  temperature: number
  current: number
  best: number
}

/** Contraintes souples : plus le total est bas, meilleur est le planning (0 = parfait). */
export interface ScoreReport {
  total: number
  constraints: ConstraintScore[]
}

export interface ConstraintScore {
  id: SoftConstraintId
  name: string
  weight: number
  /** Pénalité brute, indépendante du poids. */
  penalty: number
  /** `weight × penalty`. */
  cost: number
  details: PenaltyDetail[]
}

export interface PenaltyDetail {
  subject: string
  penalty: number
  message: string
  matches: string[]
}

export interface ScoreResponse {
  violations: Violation[]
  score: ScoreReport
}

export interface InputError {
  location: string
  message: string
}

export interface ValidationReport {
  valid: boolean
  errors: InputError[]
  summary: {
    teams: number
    fields: number
    slots: number
    matches: number
    places: number
  } | null
  warnings: Conflict[]
}

export interface Health {
  status: string
  version: string
}

export interface SavedTournament {
  id: string
  tournament: Tournament
  created_at: string
  updated_at: string
  schedules_count: number
}

export interface SavedSchedule extends JobView {
  tournament: Tournament
  solver_parameters: { algorithm: string; timeout_seconds: number; optimization_seconds?: number }
}

// --- Transport --------------------------------------------------------------------------

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

const BASE_URL: string = import.meta.env.VITE_API_URL ?? ''

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE_URL}/api${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null)
    const detail = body && typeof body === 'object' && 'detail' in body ? body.detail : null
    throw new ApiError(
      response.status,
      typeof detail === 'string' ? detail : `Erreur ${response.status}`,
    )
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

export const api = {
  health: () => request<Health>('/health'),

  listTournaments: () => request<SavedTournament[]>('/tournaments'),

  getTournament: (id: string) => request<SavedTournament>(`/tournaments/${id}`),

  saveTournament: (tournament: Tournament, id?: string) =>
    request<SavedTournament>(id ? `/tournaments/${id}` : '/tournaments', {
      method: id ? 'PUT' : 'POST',
      body: JSON.stringify(tournament),
    }),

  deleteTournament: (id: string) => request<void>(`/tournaments/${id}`, { method: 'DELETE' }),

  listSchedules: (id: string) => request<SavedSchedule[]>(`/tournaments/${id}/schedules`),

  /** Classements de poule et tableau final d'après les scores saisis. */
  results: (tournament: Tournament, signal?: AbortSignal) =>
    request<ResultsView>('/tournaments/results', {
      method: 'POST',
      body: JSON.stringify(tournament),
      signal,
    }),

  validateTournament: (tournament: unknown) =>
    request<ValidationReport>('/tournaments/validate', {
      method: 'POST',
      body: JSON.stringify(tournament),
    }),

  createSchedule: (
    tournament: Tournament,
    timeoutSeconds = 10,
    tournamentId?: string,
    optimizationSeconds = 3,
    /** Re-planification : planning à modifier le moins possible. */
    referenceSchedule?: Schedule,
  ) =>
    request<JobCreated>('/schedules', {
      method: 'POST',
      body: JSON.stringify({
        tournament,
        timeout_seconds: timeoutSeconds,
        optimization_seconds: optimizationSeconds,
        tournament_id: tournamentId,
        reference_schedule: referenceSchedule,
      }),
    }),

  /** Vérifie et note un planning quelconque (généré, importé, modifié à la main). */
  explainMatch: (
    tournament: Tournament,
    schedule: Schedule,
    matchId: string,
    referenceSchedule?: Schedule | null,
    signal?: AbortSignal,
  ) =>
    request<MatchExplanation>('/schedules/explain', {
      method: 'POST',
      body: JSON.stringify({
        tournament,
        schedule,
        match_id: matchId,
        reference_schedule: referenceSchedule,
      }),
      signal,
    }),

  /** Enregistre un planning retouché à la main (revérifié par le serveur). */
  editSchedule: (jobId: string, schedule: Schedule) =>
    request<JobView>(`/schedules/${jobId}/schedule`, {
      method: 'PUT',
      body: JSON.stringify({ schedule }),
    }),

  scoreSchedule: (
    tournament: Tournament,
    schedule: Schedule,
    referenceSchedule?: Schedule | null,
  ) =>
    request<ScoreResponse>('/schedules/score', {
      method: 'POST',
      body: JSON.stringify({ tournament, schedule, reference_schedule: referenceSchedule }),
    }),

  getSchedule: (jobId: string) => request<JobView>(`/schedules/${jobId}`),

  cancelSchedule: (jobId: string) => request<JobView>(`/schedules/${jobId}`, { method: 'DELETE' }),

  /** Interroge le job jusqu'à un statut final. `onUpdate` reçoit chaque état intermédiaire. */
  async waitForSchedule(
    jobId: string,
    {
      intervalMs = 300,
      signal,
      onUpdate,
    }: {
      intervalMs?: number
      signal?: AbortSignal
      onUpdate?: (job: JobView) => void
    } = {},
  ): Promise<JobView> {
    for (;;) {
      if (signal?.aborted) throw new DOMException('Attente annulée', 'AbortError')
      const job = await api.getSchedule(jobId)
      if (signal?.aborted) throw new DOMException('Attente annulée', 'AbortError')
      onUpdate?.(job)
      if (FINAL_STATUSES.has(job.status)) return job
      if (signal?.aborted) throw new DOMException('Attente annulée', 'AbortError')
      await sleep(intervalMs)
    }
  },
}
