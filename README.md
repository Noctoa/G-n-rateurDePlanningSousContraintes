# Générateur de planning sous contraintes

Génère automatiquement le planning d'un **tournoi sportif** (qui joue contre qui, sur quel terrain, à quel créneau) en respectant des règles fixées :

- **contraintes dures** (obligatoires) : disponibilités des équipes, pas deux matchs en même temps pour une équipe ou un terrain, temps de repos minimum, quotas min/max de matchs par créneau…
- **contraintes souples** (préférences) : équilibrer les horaires, éviter les matchs tardifs pour certaines équipes, etc.

Quand aucune solution ne respecte toutes les contraintes dures, l'outil le **détecte et explique pourquoi**.

Le cœur du projet est le solveur : un CSP par backtracking (MRV, forward checking, AC-3) pour les contraintes dures, puis un recuit simulé pour optimiser les contraintes souples.

> Sujet : Epitech – *Générateur de planning sous contraintes* (brief projet v1, Simulated).
> Roadmap : [GitHub Project](https://github.com/users/Noctoa/projects/3)

## Stack

| Partie | Techno |
|---|---|
| Backend | Python 3.12, FastAPI, SQLite + SQLAlchemy, `uv`, `ruff`, `mypy --strict`, `pytest` |
| Frontend | React 19 + TypeScript, Vite, `oxlint`, Prettier |
| CI | GitHub Actions : lint → tests backend → build frontend |

## Lancement local

Le plus simple, avec Docker (back + front, rechargement à chaud) :

```bash
docker compose up     # → http://localhost:5173 (API : http://localhost:8000/docs)
```

Sans Docker, prérequis : [`uv`](https://docs.astral.sh/uv/) et Node.js ≥ 20.

```bash
# Backend → http://localhost:8000 (docs : /docs)
cd backend && uv run uvicorn planning.main:app --reload

# Frontend → http://localhost:5173 (proxy /api vers le backend)
cd frontend && npm install && npm run dev
```

### Résoudre un tournoi en ligne de commande

```bash
cd backend && uv run python -m planning.solve ../datasets/small.json --timeout 10
```

### Mesurer les heuristiques du solveur

```bash
cd backend && uv run python -m planning.bench ../datasets/medium.json ../datasets/large.json
```

Résultats et explications : [`docs/solver.md`](docs/solver.md).

### Benchmarks de passage à l'échelle

```bash
cd backend && uv sync --group bench   # matplotlib, pour les graphiques
uv run --group bench python -m planning.benchmarks --sweep teams 8 16 32 64 --seeds 5 --out ../docs/benchmarks
uv run python -m planning.generator --teams 64 --seed 3 -o tournoi.json   # un tournoi aléatoire
```

Protocole, résultats (8 → 128 équipes, marge, densité d'indisponibilités) et analyse :
[`docs/benchmarks.md`](docs/benchmarks.md).

### Comparer avec OR-Tools CP-SAT

```bash
cd backend && uv run python -m planning.cpsat ../datasets/medium.json --seconds 10
```

Le même problème est modélisé avec CP-SAT : mêmes contraintes dures, et un objectif égal à
notre score souple. La commande compare le temps du premier planning, le score final et la
borne inférieure prouvée par CP-SAT. Ce groupe de dépendances (`cpsat`) est installé par
défaut avec `uv sync`.

Résultats et analyse dans [`docs/benchmarks.md`](docs/benchmarks.md#4-référence-industrielle--or-tools-cp-sat-18) :
- le recuit atteint ou frôle l'optimum prouvé ;
- notre solveur trouve un premier planning plus vite sur les cas courants ;
- quand la marge est serrée, CP-SAT l'emporte nettement.

### Optimiser les préférences (recuit simulé)

```bash
cd backend && uv run python -m planning.optimize ../datasets/medium.json --seconds 5 --csv courbe.csv --svg courbe.svg
```

Affiche le score avant / après par contrainte et exporte la courbe score / itérations.
`planning.solve` et l'API l'appliquent aussi (`--optimize` / `optimization_seconds`, 3 s par défaut).

### Re-planifier après un imprévu

Sous un planning généré, chaque match a deux boutons :
- 🔒 le fixe à sa place (contrainte dure **H10**) ;
- ✕ ferme son terrain sur ce créneau, en cas de panne ou d'intempérie.

Les cases vides se ferment de la même façon. Une équipe soudain indisponible se déclare dans
l'étape « Contraintes », où l'on retrouve aussi la liste des matchs verrouillés.

**Régénérer à partir de ce planning** relance la génération en prenant l'ancien planning
comme référence :
- le solveur place d'abord les matchs qui peuvent garder leur place ;
- la contrainte souple **S6** pénalise chaque match déplacé.

Le résultat affiche le diff : nombre de matchs déplacés, ancienne place → nouvelle place, et
les cartes concernées sont surlignées dans la grille. Sur `medium` et `large`, fermer la case
de n'importe quel match ne déplace que ce match (168 cas sur 168).

Côté API, `POST /api/schedules` accepte un `reference_schedule`. La réponse contient alors
`changes`, le diff, et le score tient compte de S6. Les verrous sont décrits dans le tournoi,
sous `locked_matches` (voir [`docs/constraints.md`](docs/constraints.md), H10 et S6).

### Comprendre et retoucher le planning

Le bouton **?** d'un match ouvre le panneau « Pourquoi ce match est ici ? ». Le match y est
essayé dans chaque case de la grille : déplacement si la case est libre, échange avec
l'occupant sinon.
- **Cases interdites** (hachurées en rouge) : la contrainte dure qui bloque, en une ligne.
  Par exemple « Lions joue déjà Lions – Loups à cet horaire » ou « Aigles n'aurait que 0 min
  de repos avec… ».
- **Cases autorisées** (en vert) : le delta de score souple, détaillé par contrainte.

Une phrase résume la situation : seule place possible, place optimale, ou meilleure place
existante.

Pour déplacer le match, on le glisse vers une case verte, ou on clique sur « Déplacer ici »
(ou « Échanger »). Le serveur revérifie le planning, recalcule le score et enregistre le
résultat dans l'historique. « Annuler le dernier déplacement » revient en arrière.

Le verdict vient du vérificateur indépendant, pas du solveur. Une propriété Hypothesis
vérifie qu'une case dite autorisée donne toujours un planning valide et qu'une case dite
interdite donne toujours un planning invalide. Elle vérifie aussi que le delta annoncé est
exact. Côté API, ce sont `POST /api/schedules/explain` et `PUT /api/schedules/{job_id}/schedule`.
Le second refuse (422, avec les violations) un planning qui viole une contrainte dure.

### Poules puis phase finale

Avec `knockout` (onglet « Tournoi », section « Phase finale »), les meilleurs de chaque
poule jouent un tableau à élimination directe : `qualifiers_per_pool` qualifiés par poule
(2, 4, 8 ou 16 au total), tableau croisé (1A–2B, 1B–2A…), petite finale en option. Exemple :
[`datasets/finals.json`](datasets/finals.json).

- **Ordre (H11)** : un match final commence au plus tôt `min_rest_minutes` après la fin des
  matchs dont il dépend (poules concernées, puis tour précédent).
- **Robuste aux résultats** : tant que les équipes ne sont pas connues, les règles d'équipe
  (indisponibilités, incompatibilités, matchs par jour) valent pour toutes les équipes qui
  peuvent encore se qualifier. Saisir des scores ne rend jamais le planning invalide.
- **Scores** : sous le planning, on saisit les scores. Les classements (3 points la
  victoire, 1 le nul, puis différence de buts et buts marqués) se mettent à jour, et le
  tableau se remplit au fil des résultats jusqu'au vainqueur. Pas de nul en phase finale.
  Une re-planification garde les matchs joués à leur place. Côté API, c'est
  `POST /api/tournaments/results`.

Le solveur place d'abord la phase finale au plus tard, puis les poules avant elle. Si cette
décomposition échoue, la recherche générale prend le relais. Limite connue : sur `large`
(112 matchs de poule), réserver la fin du tournoi aux finales resserre trop les poules pour
notre recherche, alors que CP-SAT trouve un planning en ~4 s
(`python -m planning.cpsat`). C'est le cas « marge serrée » décrit dans
[docs/benchmarks.md](docs/benchmarks.md).

### Sauvegarde et historique

Dans **Mes tournois**, enregistrez le formulaire ou ouvrez un tournoi existant. Générer un
planning enregistre aussi automatiquement le tournoi. L'**historique des générations**
permet de rouvrir chaque résultat avec ses statistiques, son diagnostic et les paramètres
du solveur. Chaque génération conserve son propre instantané du tournoi : modifier les
équipes ou les terrains ne change pas les anciens plannings.

La base SQLite est créée automatiquement dans `backend/planning.sqlite3` avec le lancement
ci-dessus. Pour choisir un autre fichier, définissez `PLANNING_DB_PATH`. Les résultats
restent disponibles après rechargement de la page et redémarrage du serveur. Une recherche
interrompue par un redémarrage est marquée comme annulée. La suppression d'un tournoi
supprime aussi son historique ; elle est refusée pendant une génération active.

L'API expose `GET/POST /api/tournaments`, `GET/PUT/DELETE /api/tournaments/{id}` et
`GET /api/tournaments/{id}/schedules`. `POST /api/schedules` accepte un `tournament_id`
pour ajouter une génération à un tournoi existant, et renvoie cet identifiant.

## Qualité

```bash
# Backend
cd backend
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest

# Frontend
cd frontend
npm run lint && npm run format:check && npm run build
```

### Ce que vérifient les tests

- **Propriétés (Hypothesis)**, `tests/test_properties.py` : pour tout petit tournoi généré,
  la réponse du solveur (planning, « impossible ») est comparée à un **oracle exhaustif**
  indépendant du solveur. Un planning rendu ne viole jamais une contrainte dure. Une
  impossibilité annoncée est toujours réelle, et un conflit annoncé minimal l'est vraiment.
  Le recuit ne dégrade jamais un planning, et le checker détecte bien les plannings
  corrompus.
- **Cas limites**, `tests/test_edge_cases.py` : 0 match, 1 terrain, tout indisponible,
  autant de matchs que de places.
- **Bout en bout**, `tests/test_e2e.py` : un vrai serveur uvicorn, en HTTP. Saisie,
  sauvegarde, génération, vérification, retouche, puis historique après redémarrage.
- **Couverture** : 95 % au total (branches comprises), 97 % sur le solveur, le
  vérificateur, le diagnostic et l'optimiseur. La CI échoue sous 90 %.

```bash
uv run pytest --cov                                 # couverture détaillée
HYPOTHESIS_PROFILE=thorough uv run pytest tests/test_properties.py   # 2 000 exemples
```

## Structure

```
backend/    API FastAPI + solveur (src/planning, tests)
frontend/   Interface React (saisie du tournoi, visualisation du planning)
docs/       Documents de conception
datasets/   Tournois d'exemple au format JSON
```
