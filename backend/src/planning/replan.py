"""Re-planification (#16) : ce qui a changé entre le planning précédent et le nouveau.

Le nouveau planning est généré avec l'ancien comme référence (voir `planner.plan`) : le
solveur essaie d'abord l'ancienne place de chaque match, puis le recuit minimise S6. Ce
module calcule le diff affiché à l'utilisateur : matchs déplacés (créneau ou seulement
terrain), matchs inchangés, et matchs qui n'existaient pas dans l'ancien planning.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from planning.domain.models import Assignment, Match, Schedule


class MatchChange(BaseModel):
    match_id: str
    kind: Literal["slot", "field", "added"] = Field(
        description="`slot` : nouveau créneau ; `field` : même créneau, autre terrain ; "
        "`added` : match absent du planning précédent."
    )
    before: Assignment | None = None
    after: Assignment


class ScheduleChanges(BaseModel):
    """Différences entre le planning de référence et le nouveau planning."""

    unchanged: int = Field(description="Matchs restés exactement à la même place.")
    moved: list[MatchChange] = Field(
        default=[], description="Matchs déplacés ou ajoutés, dans l'ordre des identifiants."
    )
    removed: list[str] = Field(
        default=[], description="Matchs du planning précédent qui n'existent plus."
    )


def diff_schedules(before: Schedule, after: Schedule, matches: list[Match]) -> ScheduleChanges:
    old = {a.match_id: a for a in before.assignments}
    known = {m.id for m in matches}
    unchanged = 0
    moved: list[MatchChange] = []
    for a in sorted(after.assignments, key=lambda x: x.match_id):
        previous = old.get(a.match_id)
        if previous is None:
            moved.append(MatchChange(match_id=a.match_id, kind="added", after=a))
        elif previous.slot_id != a.slot_id:
            moved.append(MatchChange(match_id=a.match_id, kind="slot", before=previous, after=a))
        elif previous.field_id != a.field_id:
            moved.append(MatchChange(match_id=a.match_id, kind="field", before=previous, after=a))
        else:
            unchanged += 1
    placed = {a.match_id for a in after.assignments}
    removed = sorted(m for m in old if m not in placed and m not in known)
    return ScheduleChanges(unchanged=unchanged, moved=moved, removed=removed)
