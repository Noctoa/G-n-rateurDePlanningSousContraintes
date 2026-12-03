# Datasets

Tournois d'exemple au format JSON, validés par [`tournament.schema.json`](tournament.schema.json)
(généré depuis le modèle Pydantic : `cd backend && uv run python -m planning.export_schema ../datasets/tournament.schema.json`).

| Fichier | Équipes | Matchs | Places (créneaux × terrains) | Rôle |
|---|---|---|---|---|
| `small.json` | 6 | 15 | 12 × 2 = 24 | Cas simple, avec indisponibilités, préférences et une incompatibilité |
| `medium.json` | 16 (2 poules de 8) | 56 | 24 × 4 = 96 | Volume moyen, quotas min/max sur certains créneaux |
| `large.json` | 32 (4 poules de 8) | 112 | 32 × 5 = 160 | Gros volume : indisponibilités, incompatibilités, quotas, 3 matchs/jour max — hors de portée du backtracking sans heuristiques |
| `finals.json` | 16 (2 poules de 8) | 56 + 4 | 29 × 4 = 116 | `medium` + une **journée des finales** : demi-finales croisées, finale, petite finale (H11) |
| `unsolvable.json` | 6 | 15 | 6 × 2 = 12 | **Volontairement insoluble** : pas assez de places |

## Format (résumé)

```jsonc
{
  "$schema": "./tournament.schema.json",
  "name": "…",
  "format": "round_robin",            // ou "double_round_robin" (aller-retour)
  "teams":  [{ "id": "LIO", "name": "Lions", "pool": "A",
               "unavailable_slots": ["J1-09h"],   // dur
               "preferred_slots": ["J2-14h"] }],  // souple
  "fields": [{ "id": "T1", "name": "Terrain 1", "unavailable_slots": [] }],
  "slots":  [{ "id": "J1-09h", "day": "2026-12-05", "start": "09:00",
               "duration_minutes": 60, "min_matches": 0, "max_matches": 2 }],
  "incompatibilities": [{ "teams": ["LIO", "AIG"], "reason": "même entraîneur" }],
  "rules": { "min_rest_minutes": 60, "max_matches_per_team_per_day": 3 },
  "knockout": { "qualifiers_per_pool": 2, "third_place": true },  // facultatif
  "results": [{ "match_id": "M001", "home_score": 2, "away_score": 1 }]  // scores saisis
}
```

Les matchs ne sont pas saisis : ils sont générés à partir des équipes (méthode du cercle, par poule).
Avec `knockout`, les matchs `KO-SF1`, `KO-F`… suivent ; leurs équipes sont des marqueurs
(`?KO-F-1`) tant que les `results` ne permettent pas de les connaître.
