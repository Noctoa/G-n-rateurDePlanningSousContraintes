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
