"""Représentation générique d'un CSP : variables, domaines, contraintes.

Rien ici ne connaît le tournoi : une variable est un identifiant (`str`), une valeur est un
couple `(créneau, terrain)`. La traduction tournoi → CSP est dans `solver/tournament.py`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import ChainMap
from collections.abc import Container, Iterable, Iterator, Mapping
from dataclasses import dataclass, field

from planning.constraints.catalog import HardConstraintId

Variable = str
Value = tuple[str, str]
"""(slot_id, field_id)"""

Assignment = Mapping[Variable, Value]
"""Affectation, éventuellement partielle : seules les variables déjà placées y figurent."""


class Constraint(ABC):
    """Une contrainte dure portant sur un sous-ensemble de variables (sa *portée*).

    Contrat de `is_satisfied` sur une affectation **partielle** : renvoyer `False` seulement si
    la contrainte est déjà violée de façon certaine (aucun prolongement ne peut la réparer).
    L'affectation peut contenir des variables hors de la portée : elles sont ignorées.
    """

    id: HardConstraintId

    def __init__(self, variables: Iterable[Variable], label: str) -> None:
        self.variables: tuple[Variable, ...] = tuple(variables)
        self.label = label

    @abstractmethod
    def is_satisfied(self, assignment: Assignment) -> bool: ...

    def is_consistent(self, var: Variable, value: Value, assignment: Assignment) -> bool:
        """La contrainte reste-t-elle satisfaite si l'on ajoute `var = value` ?

        Version par défaut : on re-vérifie la portée entière sur une vue de l'affectation
        (sans la copier). Les sous-classes peuvent la spécialiser pour aller plus vite.
        """
        return self.is_satisfied(ChainMap({var: value}, dict(assignment)))

    def supports(self, x: Variable, a: Value, y: Variable, b: Value) -> bool:
        """Le couple `x = a, y = b`, seul, est-il compatible avec la contrainte ?

        Utilisé par AC-3 (projection binaire de la contrainte). Doit rester **sûr** :
        `False` seulement si aucune solution ne peut contenir ces deux valeurs.
        Les sous-classes le spécialisent en O(1).
        """
        return self.is_satisfied({x: a, y: b})

    def removed(
        self, other: Variable, domain: list[Value], assignment: Assignment, var: Variable
    ) -> list[Value]:
        """Forward checking : valeurs de `domain` (celui de `other`, non affectée) que la
        contrainte interdit, sachant `assignment` qui contient déjà `var`, juste placée.
        On peut supposer que `domain` a déjà été filtré pour les affectations précédentes
        (invariant du forward checking) : seul l'effet de `var` reste à retirer.

        Version par défaut : `is_consistent` valeur par valeur. Les contraintes globales
        (portée = tous les matchs) la spécialisent pour ne pas coûter O(n) par valeur.
        """
        return [b for b in domain if not self.is_consistent(other, b, assignment)]

    def prune(
        self,
        var: Variable,
        assignment: Assignment,
        domains: Mapping[Variable, list[Value]],
        unassigned: Container[Variable],
    ) -> Iterator[tuple[Variable, list[Value]]]:
        """`removed` sur toute la portée : couples (voisine non affectée, valeurs retirées).

        Les contraintes de comptage globales le spécialisent pour ne compter qu'une fois.
        """
        for u in self.variables:
            if u != var and u in unassigned:
                removed = self.removed(u, domains[u], assignment, var)
                if removed:
                    yield u, removed

    def may_prune_pairs(self) -> bool:
        """`False` si `supports` est toujours vrai : AC-3 peut alors ignorer la contrainte."""
        return True

    def __repr__(self) -> str:
        return f"<{self.id} {self.label}>"


class UnaryConstraint(Constraint):
    """Contrainte qui ne regarde qu'une variable à la fois.

    Elle est appliquée une seule fois avant la recherche en retirant les valeurs interdites
    des domaines (« cohérence de nœud »), au lieu d'être re-testée à chaque nœud.
    """

    @abstractmethod
    def allows(self, var: Variable, value: Value) -> bool: ...

    def is_satisfied(self, assignment: Assignment) -> bool:
        return all(self.allows(v, assignment[v]) for v in self.variables if v in assignment)


@dataclass
class Problem:
    variables: list[Variable]
    domains: dict[Variable, list[Value]]
    constraints: list[Constraint]
    constraints_of: dict[Variable, list[Constraint]] = field(init=False)

    def __post_init__(self) -> None:
        missing = [v for v in self.variables if v not in self.domains]
        if missing:
            raise ValueError(f"variables sans domaine : {missing}")
        scope = set(self.variables)
        self.constraints_of = {v: [] for v in self.variables}
        for c in self.constraints:
            for v in c.variables:
                if v not in scope:
                    raise ValueError(f"{c!r} porte sur une variable inconnue : {v!r}")
                self.constraints_of[v].append(c)
        self.nary_of: dict[Variable, list[Constraint]] = {
            v: [c for c in cs if not isinstance(c, UnaryConstraint)]
            for v, cs in self.constraints_of.items()
        }
        """Contraintes non unaires de chaque variable (les seules testées pendant la recherche)."""

    def node_consistent_domains(self) -> dict[Variable, list[Value]]:
        """Domaines privés des valeurs interdites par les contraintes unaires."""
        unary = [c for c in self.constraints if isinstance(c, UnaryConstraint)]
        return {
            var: [
                val for val in dom if all(c.allows(var, val) for c in unary if var in c.variables)
            ]
            for var, dom in self.domains.items()
        }

    def is_consistent(self, var: Variable, value: Value, assignment: Assignment) -> bool:
        """Teste uniquement les contraintes n-aires qui portent sur `var` (vérif. incrémentale)."""
        return all(c.is_consistent(var, value, assignment) for c in self.nary_of[var])
