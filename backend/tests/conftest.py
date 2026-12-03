"""Profils Hypothesis. Choix par la variable d'environnement `HYPOTHESIS_PROFILE`.

- `default` (local) : 100 exemples par propriété ;
- `ci` : 200 exemples, rejouables en cas d'échec (`print_blob`) ;
- `thorough` : 2 000 exemples, pour une vérification longue avant une soutenance.

Les propriétés sur des tournois moyens (générateur des benchmarks) coûtent ~100 fois plus
cher qu'un petit tournoi : elles prennent `MEDIUM_EXAMPLES`, soit un quart du profil.
"""

import os

from hypothesis import HealthCheck, settings

for name, examples in {"default": 100, "ci": 200, "thorough": 2000}.items():
    settings.register_profile(
        name,
        max_examples=examples,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow],
        print_blob=name == "ci",
    )
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "default"))

MEDIUM_EXAMPLES = max(10, settings().max_examples // 4)
