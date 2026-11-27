# Solveur : heuristiques et propagation

Le backtracking générique (`backend/src/planning/solver/backtracking.py`) prend des
`SearchOptions`. Chaque option est **indépendante**, désactivée par défaut, pour mesurer ce
qu'elle apporte :

```python
from planning.solver import SearchOptions, build_problem, solve

solve(problem, timeout_seconds=10, options=SearchOptions(mrv=True, degree=True, forward_checking=True))
solve(problem, options=SearchOptions.full())  # tout activé
```

| Option | Rôle | Coût |
|---|---|---|
| `mrv` | *Minimum Remaining Values* : placer d'abord le match qui a le moins de valeurs encore possibles (échouer tôt). | Sans forward checking, il faut recompter les valeurs légales de chaque match à chaque nœud : très cher. Avec, c'est la taille du domaine courant. |
| `degree` | Départage MRV : le match lié au plus grand nombre de matchs non placés (même équipe, incompatibilité…). | O(n) par candidat à égalité. |
| `lcv` | *Least Constraining Value* : essayer d'abord le couple (créneau, terrain) qui retire le moins de valeurs aux voisins. | Simule un forward checking par valeur : × taille du domaine à chaque nœud. |
| `forward_checking` | Après chaque placement, retirer des domaines des voisins les valeurs devenues impossibles. Un domaine vide → retour arrière immédiat. Toute valeur restante est cohérente : plus besoin de la retester. | Une passe sur les voisins par placement ; la mémoire est restaurée au retour arrière (*trail*). |
| `ac3` | Prétraitement : rendre chaque couple de matchs arc-cohérent (projection binaire des contraintes, `Constraint.supports`). | O(arcs × d²) dans le pire cas, une seule fois. |

Les contraintes (`constraints/hard.py`) fournissent des versions spécialisées de
`supports` (AC-3) et `prune` (forward checking) ; les contraintes globales (H1, H8, H9, de
portée « tous les matchs ») comptent une seule fois par placement au lieu d'une fois par
voisin. Les versions génériques de `Constraint` restent correctes pour toute nouvelle
contrainte, simplement plus lentes. Tests : `backend/tests/test_search_options.py`
(notamment : toutes les combinaisons concluent comme la recherche de base sur des tournois
aléatoires, solubles ou non, et leurs plannings passent le checker indépendant).

## Benchmarks avant / après

```bash
cd backend && uv run python -m planning.bench ../datasets/medium.json ../datasets/large.json --repeat 3
```

Médiane de 3 essais, timeout 10 s, CPython 3.12. Tous les plannings trouvés sont validés par
le checker indépendant. La dernière ligne est le solveur utilisé par l'API (`solver/guided.py` :
journées de poule regroupées, puis CSP spécialisé par masques de bits), pour comparaison.

### medium — 56 matchs, 24 créneaux × 4 terrains

| Configuration | Résultat | Nœuds | Retours arrière | Profondeur max | Valeurs élaguées | Temps |
|---|---|--:|--:|--:|--:|--:|
| chronologique | solved | 1 896 | 0 | 56/56 | 0 | 9 ms |
| MRV | solved | 2 122 | 0 | 56/56 | 0 | 918 ms |
| FC | solved | 56 | 0 | 56/56 | 2 205 | 50 ms |
| MRV + FC | solved | 56 | 0 | 56/56 | 3 240 | 50 ms |
| MRV + degree + FC | solved | 56 | 0 | 56/56 | 3 152 | 50 ms |
| MRV + degree + LCV + FC | solved | 56 | 0 | 56/56 | 2 627 | 815 ms |
| MRV + degree + FC + AC-3 | solved | 56 | 0 | 56/56 | 3 152 | 240 ms |
| MRV + degree + LCV + FC + AC-3 | solved | 56 | 0 | 56/56 | 2 627 | 1 005 ms |
| solveur guidé (production) | solved | 111 | 0 | 56/56 | 0 | 4 ms |

### large — 112 matchs, 32 créneaux × 5 terrains

| Configuration | Résultat | Nœuds | Retours arrière | Profondeur max | Valeurs élaguées | Temps |
|---|---|--:|--:|--:|--:|--:|
| chronologique | **timeout** | 1 526 176 | 12 048 | 109/112 | 0 | 10 000 ms |
| MRV | **timeout** | 1 872 | 0 | 43/112 | 0 | 10 102 ms |
| FC | **timeout** | 340 144 | 39 843 | 104/112 | 6 483 928 | 10 000 ms |
| MRV + FC | **timeout** | 448 080 | 54 281 | 110/112 | 7 599 681 | 10 000 ms |
| MRV + degree + FC | solved | 112 | 0 | 112/112 | 9 515 | 363 ms |
| MRV + degree + LCV + FC | solved | 112 | 0 | 112/112 | 8 868 | 3 853 ms |
| MRV + degree + FC + AC-3 | solved | 112 | 0 | 112/112 | 9 515 | 1 411 ms |
| MRV + degree + LCV + FC + AC-3 | solved | 112 | 0 | 112/112 | 8 868 | 4 876 ms |
| solveur guidé (production) | solved | 112 | 0 | 112/112 | 0 | 276 ms |

### Lecture

- **Forward checking** divise les nœuds par 34 sur `medium` (1 896 → 56 : plus aucune valeur
  essayée pour rien) ; chaque nœud coûte plus cher (50 ms au total contre 9 ms), mais le
  vrai gain apparaît quand la recherche doit reculer.
- Sur `large`, le chronologique s'enlise (1,5 M nœuds, 12 000 retours arrière en 10 s).
  **MRV + degree + FC** le résout **sans un seul retour arrière** (112 nœuds pour 112 matchs) en
  ~0,4 s. C'est le départage par degré qui fait la différence : au début, tous les domaines
  ont la même taille et MRV seul choisit à l'aveugle.
- **MRV sans FC** est contre-productif : recompter les valeurs légales de chaque match à
  chaque nœud coûte bien plus que ce que l'ordre fait gagner.
- **LCV** ne réduit pas les nœuds ici (la recherche ne recule déjà plus) et multiplie le temps
  par ~10 : utile seulement quand les retours arrière dominent.
- **AC-3** n'élague rien sur ces jeux : les contraintes binaires sont des « ≠ » sur des
  domaines de plus de 100 valeurs, toujours supportées tant qu'aucun domaine n'est réduit à
  un singleton. Il ne coûte qu'un prétraitement (~0,2 s sur `medium`, ~1 s sur `large`).
- Configuration recommandée pour le moteur générique : `mrv + degree + forward_checking`.
  Le solveur guidé reste plus rapide, car il exploite la structure du tournoi.

# Optimisation : recuit simulé

Le backtracking s'arrête au **premier** planning valide, sans regarder les préférences. Le recuit
simulé (`backend/src/planning/optimizer/`) part de ce planning et le modifie pas à pas pour
faire baisser le score souple (S1…S5, cf. `constraints.md`), **sans jamais violer une contrainte
dure**.

- **Voisinages** : déplacer un match vers une autre case (créneau, terrain) ; échanger deux
  matchs ; échanger deux créneaux complets (tous leurs matchs, terrain par terrain). Déplacer
  vers une case occupée revient à échanger avec l'occupant.
- **Contraintes dures** : un voisin est d'abord filtré par les domaines (H3, H4), puis par
  `Problem.is_consistent` (H1, H2, H5…H9). Un voisin invalide est rejeté, il n'est pas
  pénalisé : le planning courant est valide à chaque itération. Un filet de sécurité repasse
  le planning final au checker indépendant.
- **Coût incrémental** (`optimizer/cost.py`) : le score est décomposé par match (S1, S3), par
  terrain (S2) et par équipe (S4, S5). Un mouvement ne recalcule que les équipes touchées,
  soit environ 50 000 itérations par seconde. Un test vérifie qu'il reste égal à
  `scoring.score`.
- **Température** : T₀ est choisie pour qu'une dégradation moyenne soit acceptée une fois sur
  deux (estimée sur 300 voisins). Le refroidissement est géométrique selon l'avancement :
  T = T₀ · 10⁻³ ^ (temps écoulé / budget).
- **Arrêt** : budget de temps (`optimization_seconds`, 3 s par défaut dans l'API), ou
  stagnation (meilleur score inchangé depuis 50 000 itérations, seulement dans la seconde
  moitié du budget, quand la température est basse), ou score nul, ou annulation. Annuler
  pendant l'optimisation garde le meilleur planning trouvé jusque-là. Le meilleur planning
  rencontré est renvoyé, pas le dernier.

```bash
cd backend && uv run python -m planning.optimize ../datasets/medium.json --seconds 5 \
    --csv courbe.csv --svg courbe.svg
```

## Résultats (budget 5 s)

| Jeu | Score initial | Score final | Baisse | Itérations | Arrêt |
|---|--:|--:|--:|--:|---|
| `medium` | 47 | **36** | −23 % | 190 440 en 3,5 s | stagnation |
| `large` | 102 | **3** | −97 % | 134 528 en 5 s | temps |

Détail par contrainte (points) :

| Contrainte | medium avant | medium après | large avant | large après |
|---|--:|--:|--:|--:|
| S1 Créneaux préférés | 39 | 36 | 0 | 0 |
| S2 Équilibrage des terrains | 0 | 0 | 20 | 2 |
| S3 Éviter les créneaux tardifs | 8 | 0 | 12 | 0 |
| S4 Étaler sur les jours | 0 | 0 | 38 | 0 |
| S5 Éviter les longues attentes | 0 | 0 | 32 | 1 |
| **Total** | **47** | **36** | **102** | **3** |

**36 est l'optimum sur `medium`**, et on peut le prouver : Rennes et Reims jouent 7 matchs chacune
et préfèrent 2 créneaux consécutifs (J2 14 h/15 h, J1 13 h/14 h). Avec 60 min de repos
obligatoire, une équipe ne peut pas jouer sur les deux. Chacune a donc au moins 6 matchs hors
préférences, soit S1 ≥ 12 et un score ≥ 3 × 12 = 36. Le recuit l'atteint sur toutes les
graines testées (test `test_medium_reaches_the_proven_optimum`).

Le résultat varie un peu d'une exécution à l'autre, car le refroidissement suit le temps
écoulé (sur `large` en 3 s : 2 à 8 selon la graine). Pour un résultat reproductible, fixer
`max_iterations` et `seed` dans `AnnealingOptions`.

![Courbe du recuit sur medium](img/recuit-medium.svg)

![Courbe du recuit sur large](img/recuit-large.svg)

La courbe claire (score courant) remonte souvent au début : à haute température, le recuit
accepte des plannings moins bons pour sortir des minima locaux. La courbe foncée (meilleur
score) ne fait que descendre. Dans l'UI, la même courbe est affichée sous le planning et
s'exporte en CSV.
