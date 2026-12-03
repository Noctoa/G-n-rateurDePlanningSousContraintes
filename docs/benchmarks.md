# Benchmarks : temps de génération quand le volume augmente

Le sujet demande de **mesurer concrètement** comment le temps de génération évolue avec la
taille du tournoi. On compare le solveur de production (« guidé ») à trois réglages du
backtracking générique, sur des tournois aléatoires reproductibles, et on fait varier trois
paramètres : **le nombre d'équipes**, **la marge** (places disponibles par match) et **la
densité d'indisponibilités**.

## Protocole

**Instances.** `planning.generator` produit un tournoi aléatoire à partir d'une graine :

| Paramètre | Valeur par défaut |
|---|---|
| Poules | de 8 équipes, round-robin (28 matchs par poule, soit 3,5 matchs par équipe engagée) |
| Créneaux | 8 par jour, d'une heure (09h → 16h) |
| Terrains | ⌈équipes / 8⌉, au moins 2 |
| Jours | juste assez pour avoir ≥ 1,5 place par match (≈ 1,71 après arrondi au jour) |
| Indisponibilités | 10 % des créneaux par équipe, 5 % par terrain |
| Autres | 10 % de créneaux limités à un terrain de moins, incompatibilités pour 10 % des équipes, 10 % de créneaux préférés par équipe (S1), repos minimum de 60 min, 3 matchs par jour maximum |

Avec ces valeurs par défaut, le calendrier grandit avec le nombre de matchs. Seul le volume
change, pas la difficulté relative.

**Variantes du solveur.**

- **guidé** : `solve_guided`, celui de l'API (amorçage par journées, MRV, LCV et propagation
  par masques de bits) ;
- **MRV + degree + FC** : le réglage recommandé du backtracking générique (voir [`solver.md`](solver.md)) ;
- **complet** : toutes les options (MRV, degree, LCV, FC, AC-3) ;
- **chronologique** : backtracking sans aucune heuristique.

**Mesures.** Le temps mesuré est le temps total, construction du problème comprise, avec un
**timeout de 10 s**. On relève aussi les nœuds, les retours arrière et le statut (résolu,
timeout ou insoluble). Chaque planning trouvé est validé par le checker indépendant : aucun
planning invalide parmi les 251 trouvés (320 recherches lancées). Le **score souple** est mesuré avant et après
20 000 itérations de recuit simulé (graine fixe), sur le planning du solveur guidé
seulement : le recuit ne dépend pas du solveur qui a produit le planning de départ.

Chaque point correspond à **5 graines**. Les temps sont des médianes calculées sur les
résolutions réussies uniquement ; le taux de succès est donné à part. Les mesures ont été
faites sur un CPU de 20 cœurs, avec 5 résolutions en parallèle (`--jobs 5`) et Python 3.12.

```bash
cd backend
uv sync --group bench          # matplotlib, uniquement pour les graphiques
B="uv run --group bench python -m planning.benchmarks --seeds 5 --timeout 10 --jobs 5 --out ../docs/benchmarks"
$B --sweep teams 8 16 32 64 96 128 --name volume
$B --sweep days 3 4 5 6 8 --teams 32 --name marge
$B --sweep density 0 0.1 0.2 0.3 0.4 0.5 --teams 32 --days 5 --name densite
# Référence CP-SAT (#18, section 4) : 20 s par solveur, recuit limité au même budget
$B --sweep teams 8 16 32 64 --seeds 3 --timeout 20 --anneal-seconds 20 --jobs 2 \
   --variants guidé CP-SAT "CP-SAT optimisé" --name cpsat
$B --sweep days 4 5 --teams 32 --timeout 60 --anneal-iterations 0 --jobs 2 \
   --variants guidé CP-SAT --name cpsat-marge
# Refaire tableaux et graphiques sans relancer : ajouter --from-csv
```

(Sous zsh, remplacer `$B` par `${=B}`.) Les résultats bruts, un CSV avec une ligne par
résolution, sont dans [`benchmarks/`](benchmarks/), à côté des tableaux et des graphiques.

Pour générer un tournoi seul :
`uv run python -m planning.generator --teams 64 --density 0.2 --seed 3 -o t.json`.

## 1. Volume : de 8 à 128 équipes

![Volume](benchmarks/volume.png)

| Équipes | Matchs | Places | guidé | MRV + degree + FC | complet | chronologique |
|--:|--:|--:|--:|--:|--:|--:|
| 8 | 28 | 48 | 8 ms | 10 ms | 111 ms | 3 ms |
| 16 | 56 | 96 | 49 ms | 48 ms | 963 ms | 15 ms |
| 32 | 112 | 192 | 270 ms | 248 ms | 6,00 s | 103 ms |
| 64 | 224 | 384 | 1,92 s | 1,68 s | timeout (5/5) | 922 ms |
| 96 | 336 | 576 | 6,82 s | 5,89 s | timeout (5/5) | 3,70 s |
| 128 | 448 | 768 | timeout (5/5) | timeout (5/5) | timeout (5/5) | timeout (5/5) |

Hors 10 s, en mesure isolée à 128 équipes (graine 0) : guidé **19,2 s** (448 nœuds,
0 retour arrière), chronologique **10,1 s**.

Tableau complet, avec nœuds et scores : [`benchmarks/volume.md`](benchmarks/volume.md).

**Lecture.**

- **Croissance polynomiale d'ordre ~3.** Quand le nombre d'équipes double, le temps est
  multiplié par 7 à 8 : 0,27 s → 1,92 s → 19 s pour 32 → 64 → 128 équipes. Il n'y a pas
  d'explosion combinatoire : à cette marge, les heuristiques placent chaque match du premier
  coup (**nœuds = matchs, 0 retour arrière**). Le coût vient de **chaque nœud**. Il y a n
  matchs, des domaines de taille ∝ n (les places grandissent avec les matchs), et LCV / MRV
  recalculent l'impact d'une valeur sur tous les matchs voisins. On obtient bien du n³. Le
  profilage à 64 équipes le confirme : près de la moitié du temps passe dans le calcul
  d'impact de LCV et un quart dans la construction des domaines initiaux.
- **Le chronologique est le plus rapide sur ces instances faciles.** Il essaie beaucoup plus
  de nœuds (47 000 à 96 équipes), mais chacun coûte presque rien. Quand la marge est
  confortable, la première valeur libre convient presque toujours. Les sections 2 et 3
  montrent ce que ça donne quand le problème se resserre.
- **La variante complète ne passe pas 64 équipes.** LCV et AC-3 coûtent cher à chaque nœud et
  ne servent à rien quand on ne recule jamais : 6 s dès 32 équipes, puis timeout avec un seul
  nœud exploré.
- **Le timeout n'est pas toujours tenu.** À 128 équipes, MRV + degree + FC rend la main après
  **12,8 s** au lieu de 10 s : la construction des domaines initiaux ne vérifie pas le délai.
- **Score souple.** Il grandit à peu près linéairement avec le nombre de matchs, puisque
  chaque match peut rater une préférence. Le recuit, à 20 000 itérations fixes, le baisse de
  30 % (8 équipes) à 45 % (16 équipes). Il gagne moins sur les gros tournois : à budget
  d'itérations égal, chaque match est moins souvent visité (−35 % à 96 équipes, en 4,4 s au
  plus).

## 2. Marge : 32 équipes, de 3 à 8 jours

![Marge](benchmarks/marge.png)

| Jours | Places / match | guidé | MRV + degree + FC | complet | chronologique |
|--:|--:|--:|--:|--:|--:|
| 3 | 0,86 | insoluble, prouvé (pré-vérification) | idem | idem | idem |
| 4 | 1,14 | **0/5** (timeout) | 0/5 | 0/5 | 0/5 |
| 5 | 1,43 | 5/5 — 221 ms | 4/5 — 205 ms | 5/5 — 3,85 s | 5/5 — 91 ms |
| 6 | 1,71 | 5/5 — 267 ms | 5/5 — 249 ms | 5/5 — 6,01 s | 5/5 — 101 ms |
| 8 | 2,29 | 5/5 — 375 ms | 5/5 — 349 ms | 0/5 | 5/5 — 130 ms |

**Lecture.**

- **La difficulté dépend de la marge, pas seulement du volume.** Avec le même nombre de
  matchs, on passe brutalement de « tout est résolu en 0,2 s » (5 jours) à « rien n'est
  résolu en 10 s » (4 jours). À 4 jours, toutes les variantes se mettent à reculer :
  20 000 à 58 000 retours arrière en 10 s. Aucune ne trouve de planning, et aucune ne
  prouve qu'il n'y en a pas. C'est la transition de phase classique des CSP : les instances
  les plus dures sont à la frontière entre soluble et insoluble.
- **3 jours** : la pré-vérification prouve en quelques millisecondes qu'il y a moins de
  places que de matchs, sans lancer la recherche.
- **Trop de marge coûte aussi.** Le temps augmente avec le nombre de places, parce que les
  domaines sont plus grands. À 8 jours, la variante complète ne finit même plus son
  prétraitement en 10 s (moins de 70 nœuds explorés).

## 3. Densité d'indisponibilités : 32 équipes sur 5 jours

![Densité](benchmarks/densite.png)

| Indisponibilités | guidé | MRV + degree + FC | complet | chronologique |
|--:|--:|--:|--:|--:|
| 0 % | 5/5 — 209 ms | 5/5 — 212 ms | 5/5 — 5,29 s | 5/5 — 68 ms |
| 10 % | 5/5 — 220 ms | 4/5 — 202 ms | 5/5 — 3,80 s | 5/5 — 89 ms |
| 20 % | 5/5 — 250 ms | 5/5 — 165 ms | 5/5 — 2,71 s | 4/5 — 78 ms |
| 30 % | 5/5 — 182 ms | 4/5 — 134 ms | 5/5 — 1,90 s | **2/5** — 2,26 s |
| 40 % | 5/5 — 162 ms | 5/5 — 108 ms | 5/5 — 1,20 s | **2/5** — 103 ms |
| 50 % | 5/5 — 140 ms | 5/5 — 84 ms | 5/5 — 690 ms | **1/5** — 50 ms |

**Lecture.**

- **Le chronologique s'effondre dès 30 % d'indisponibilités.** Sa première valeur libre ne
  convient plus et il recule à l'aveugle : 420 000 nœuds et 6 000 retours arrière en
  médiane à 30 %, puis 1 réussite sur 5 à 50 %. C'est ce qui justifie les heuristiques,
  même si elles coûtent plus cher sur les instances faciles.
- **Le solveur guidé réussit 30/30**, comme la variante complète, mais 10 fois plus vite.
  Le générique MRV + degree + FC échoue sur
  2 instances (10 % et 30 %, graines 3 et 2) : sans retour arrière intelligent, un mauvais
  choix précoce lui coûte 90 000 retours arrière. L'amorçage par journées du solveur guidé
  évite ce piège.
- **Plus d'indisponibilités rend les heuristiques plus rapides.** Les domaines sont plus
  petits, donc chaque nœud coûte moins (complet : 5,3 s → 0,7 s). Le score souple après
  recuit remonte en revanche (417 → 565) : il reste moins de liberté pour satisfaire les
  préférences.

## 4. Référence industrielle : OR-Tools CP-SAT (#18)

`planning/cpsat.py` modélise **le même problème** avec CP-SAT. Le modèle est écrit d'après
[`constraints.md`](constraints.md), sans réutiliser notre solveur :
- un booléen `x[match, créneau, terrain]` par case autorisée par H3, H4 et H10 ;
- « exactement une case par match » ;
- H1, H2, H5, H6, H7, H8 et H9 en contraintes linéaires ;
- un objectif **égal au score** S1–S6, avec les mêmes poids et les mêmes arrondis. Un test
  vérifie que la valeur de l'objectif est égale à `scoring.score` sur la solution.

Les plannings de CP-SAT passent par le même checker que les nôtres : tous sont valides.
Des tests Hypothesis comparent aussi CP-SAT à l'oracle exhaustif sur de petits tournois.

Trois variantes sont comparées :
- **guidé** : notre solveur de production. On mesure le temps du premier planning, puis le
  score après un recuit simulé de **20 s au plus**, qui s'arrête aussi s'il stagne, comme
  dans l'API.
- **CP-SAT** : faisabilité seule, contraintes dures uniquement.
- **CP-SAT optimisé** : minimisation du score pendant 20 s. CP-SAT donne aussi une **borne
  inférieure prouvée** : aucun planning ne peut faire mieux. Si le score atteint la borne,
  l'optimum est prouvé.

CP-SAT tourne avec 8 threads (`--cpsat-workers`), notre solveur avec un seul.

```bash
uv run python -m planning.cpsat ../datasets/medium.json --seconds 10   # face à face sur un fichier
```

### 4.1 Volume : 8 à 64 équipes, 20 s par solveur

![CP-SAT](benchmarks/cpsat.png)

| Équipes | Matchs | 1re solution guidé | 1re solution CP-SAT | Score guidé + recuit | Score CP-SAT optimisé | Borne CP-SAT |
|--:|--:|--:|--:|--:|--:|--:|
| 8 | 28 | 8 ms | 75 ms | **125** | 125 (optimum prouvé 3/3) | 125 |
| 16 | 56 | 52 ms | 319 ms | 190 | **188** (optimum prouvé 3/3) | 188 |
| 32 | 112 | 294 ms | 2,09 s | **357** | 358 (20 s, non prouvé) | 344 |
| 64 | 224 | 2,13 s | 5,47 s | **732** | aucune solution en 20 s | — |

Médianes sur 3 graines. Détail par graine : [`benchmarks/cpsat.md`](benchmarks/cpsat.md) et
[`benchmarks/cpsat.csv`](benchmarks/cpsat.csv).

Sur les jeux de données du dépôt (`python -m planning.cpsat`, 10 s), le recuit atteint
l'optimum prouvé par CP-SAT :
- `small` : 12 = 12 ;
- `medium` : 36 = 36 ;
- `large` : 2, égal à la borne de CP-SAT après 60 s.

Sur `large`, CP-SAT met lui-même 18 s pour trouver une première solution de l'objectif
complet, puis 60 s pour descendre à 3.

### 4.2 Marge serrée : 32 équipes, 4 et 5 jours, 60 s

| Jours | Places / match | guidé | CP-SAT (8 threads) | CP-SAT (1 thread) |
|--:|--:|--:|--:|--:|
| 4 | 1,14 | **0/5**, timeout à 60 s (≈ 300 000 retours arrière) | **5/5**, 1,17 s | 3/3 testées, ≈ 4,5 s |
| 5 | 1,43 | 5/5, 239 ms | 5/5, 1,58 s | — |

Détail : [`benchmarks/cpsat-marge.md`](benchmarks/cpsat-marge.md).

### Analyse : où notre solveur tient la route, où il décroche

- **Premier planning, cas courants : notre solveur est 2,5 à 10 fois plus rapide.** Le
  solveur guidé place chaque match sans reculer : 112 nœuds pour 112 matchs, 0 retour
  arrière. CP-SAT paie d'abord la construction et le prétraitement de son modèle
  (11 000 booléens à 32 équipes), avant même de chercher.
- **Qualité : le recuit tient la comparaison avec un solveur exact.**
  - À 8 équipes, il atteint l'optimum prouvé sur les 3 graines.
  - À 16 équipes, il reste à 2 points au plus de l'optimum (1 %).
  - À 32 équipes, il fait mieux que CP-SAT optimisé en 20 s (357 contre 358 en médiane) et
    reste à moins de 4 % de la borne prouvée.
  - À 64 équipes, CP-SAT optimisé ne produit plus rien en 20 s. Le modèle de S5 (attentes
    entre matchs consécutifs) ajoute une variable par paire de créneaux d'un même jour et
    par équipe, ce qui alourdit l'objectif. Le recuit, lui, rend un planning à 732.

  CP-SAT apporte ce que le recuit ne peut pas donner : **une borne**. Grâce à elle, on sait
  maintenant que nos scores sont optimaux ou presque, alors qu'avant on pouvait seulement
  dire « le recuit ne trouve pas mieux ».
- **Marge serrée : notre solveur décroche nettement.** À 1,14 place par match, il échouait
  déjà en 10 s (section 2). Avec 60 s, il échoue toujours, après 200 000 à 300 000 retours
  arrière. CP-SAT résout ces 5 instances en 1,2 s, et en ≈ 4,5 s sur un seul thread.

  Ce n'est donc pas une question de parallélisme : CP-SAT ne recule presque pas (0 à 2
  conflits). Sa propagation voit des contraintes **globales** :
  - « exactement un » par match ;
  - les capacités par créneau ;
  - les cliques équipe × créneaux trop proches pour le repos ;
  - la relaxation linéaire de l'ensemble.

  Notre forward checking raisonne match par match : il ne voit qu'une partie de ces
  contraintes. Et notre backtracking chronologique, sans apprentissage de clauses, reprend
  les mêmes erreurs dans d'autres branches.

  Ces instances étaient classées « inconnu » dans la section 2 ; elles sont donc toutes
  solubles.
- **Pistes, par ordre de rendement probable :**
  1. un raisonnement de capacité par jour et par équipe dans la propagation : les matchs
     restants d'une équipe tiennent-ils dans les créneaux encore compatibles avec le repos ?
     La coupe actuelle n'en est qu'une version faible ;
  2. des redémarrages avec une graine d'ordre différente, pour sortir d'un mauvais choix
     précoce ;
  3. en dernier recours, **déléguer à CP-SAT** quand notre solveur dépasse son budget. Les
     deux renvoient le même format de planning et passent par le même checker.

## Conclusions

1. **Jusqu'à 96 équipes (336 matchs), le solveur de production génère un planning valide en
   moins de 7 s**, sur 100 % des instances à marge normale. À 128 équipes (448 matchs), il
   lui faut ~19 s, soit plus que le timeout de 10 s par défaut de l'API.
2. Le temps suit **~n³** : il est dominé par le coût de chaque nœud (LCV, MRV, construction
   des domaines), pas par le nombre de nœuds. Pour aller plus loin, il faudrait rendre le
   calcul d'impact de LCV incrémental, ou le limiter aux matchs qui partagent une équipe. Il
   faudrait aussi vérifier le timeout pendant la construction des domaines.
3. **La marge compte plus que le volume.** Près de 1,1 place par match, aucune variante ne
   conclut en 10 s. Dans l'interface, c'est le cas « UNKNOWN » : on conseille alors
   d'ajouter des créneaux ou un terrain.
4. **Les heuristiques ne rendent pas service partout.** Sur les instances faciles, le
   chronologique est 2 à 3 fois plus rapide. Mais il est le seul à s'effondrer quand le
   problème se resserre (1/5 à 50 % d'indisponibilités). Le solveur guidé est le seul à
   réussir toutes les instances solubles de ces trois balayages, hors 128 équipes.
5. **Face à CP-SAT (section 4)** :
   - notre solveur trouve un premier planning plus vite sur les cas courants ;
   - son recuit atteint ou frôle l'optimum prouvé ;
   - il ne sait pas conclure quand la marge est serrée, là où CP-SAT résout en 1 s des
     instances qu'on croyait peut-être insolubles.
