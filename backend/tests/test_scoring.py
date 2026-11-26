"""Contraintes souples et score : exemples de docs/constraints.md, poids, comparaison, API."""

from datetime import date, time
from pathlib import Path

from fastapi.testclient import TestClient

from planning.checker import validate
from planning.constraints.catalog import SoftConstraintId as S
from planning.domain import (
    Assignment,
    Match,
    Schedule,
    Slot,
    Team,
    Tournament,
    Venue,
    generate_matches,
    load_tournament,
)
from planning.main import create_app
from planning.planner import plan
from planning.scoring import ConstraintScore, ScoreReport, score
from planning.solver import to_schedule
from tests.test_persistence import wait_for_result

DATASETS = Path(__file__).resolve().parents[2] / "datasets"
HOURS = [9, 10, 11, 12, 13, 14, 15, 16, 17]


def _tournament(fields: int = 1, days: int = 2, **team_extra: list[str]) -> Tournament:
    """6 équipes (15 matchs), créneaux d'1 h de 9 h à 17 h sur `days` jours."""
    return Tournament(
        name="score",
        teams=[
            Team(id=t, name=t, preferred_slots=team_extra.get(t, []))
            for t in ["LOU", "AIG", "REQ", "LIO", "OUR", "TIG"]
        ],
        fields=[Venue(id=f"T{i + 1}", name=f"Terrain {i + 1}") for i in range(fields)],
        slots=[
            Slot(
                id=f"J{d + 1}-{h}h",
                day=date(2026, 12, 5 + d),
                start=time(h),
                duration_minutes=60,
            )
            for d in range(days)
            for h in HOURS
        ],
    )


def _schedule(placements: dict[str, tuple[str, str]]) -> Schedule:
    return Schedule(
        assignments=[
            Assignment(match_id=m, slot_id=s, field_id=f) for m, (s, f) in placements.items()
        ]
    )


def _spread(matches: list[Match], fields: int = 1) -> dict[str, tuple[str, str]]:
    """Un match par créneau, dans l'ordre (sans fin de journée tant qu'il y a de la place)."""
    slots = [f"J{d}-{h}h" for d in (1, 2) for h in HOURS[:-1]]
    return {m.id: (slots[i], "T1") for i, m in enumerate(matches)}


def _get(report: ScoreReport, cid: S) -> ConstraintScore:
    return next(c for c in report.constraints if c.id is cid)


def test_s1_preferred_slots_counts_matches_outside_preferences() -> None:
    base = _tournament()
    matches = generate_matches(base)
    placements = _spread(matches)
    lou = [m.id for m in matches if "LOU" in m.teams]
    assert len(lou) == 5
    preferred = [placements[m][0] for m in lou[:2]]
    t = _tournament(LOU=preferred)
    s1 = _get(score(t, _schedule(placements), matches), S.PREFERRED_SLOTS)
    assert s1.penalty == 3  # 2 de ses 5 matchs sur ses créneaux préférés
    assert s1.details[0].subject == "LOU"
    assert set(s1.details[0].matches) == set(lou[2:])


def test_s2_field_balance_is_the_total_gap_to_the_mean() -> None:
    t = _tournament(fields=2)
    matches = generate_matches(t)
    placements = {
        m.id: (slot, "T1" if i < 11 else "T2")
        for i, (m, (slot, _)) in enumerate(zip(matches, _spread(matches).values(), strict=True))
    }
    s2 = _get(score(t, _schedule(placements), matches), S.FIELD_BALANCE)
    assert s2.penalty == 7  # |11 - 7,5| + |4 - 7,5|
    assert {d.subject: d.penalty for d in s2.details} == {"T1": 3.5, "T2": 3.5}


def test_s3_counts_matches_on_the_last_slot_of_each_day() -> None:
    t = _tournament(fields=3)
    matches = generate_matches(t)
    placements = _spread(matches)
    for i, m in enumerate(matches[:3]):
        placements[m.id] = ("J1-17h", f"T{i + 1}")
    s3 = _get(score(t, _schedule(placements), matches), S.AVOID_LATE_SLOTS)
    assert s3.penalty == 3
    assert s3.details[0].subject == "J1-17h"


def test_s4_spread_penalises_days_above_the_even_share() -> None:
    t = _tournament()
    matches = generate_matches(t)
    lou = [m for m in matches if "LOU" in m.teams]
    others = [m for m in matches if "LOU" not in m.teams]
    day1 = [f"J1-{h}h" for h in HOURS]
    day2 = [f"J2-{h}h" for h in HOURS]
    placements = {m.id: (day1[i * 2], "T1") for i, m in enumerate(lou[:4])}  # 9, 11, 13, 15 h
    placements[lou[4].id] = (day2[0], "T1")
    free = [s for s in day1 if s not in {v[0] for v in placements.values()}] + day2[1:]
    placements |= {m.id: (free[i], "T1") for i, m in enumerate(others)}
    s4 = _get(score(t, _schedule(placements), matches), S.SPREAD_OVER_DAYS)
    lou_detail = [d for d in s4.details if d.subject == "LOU"]
    assert [d.penalty for d in lou_detail] == [1]  # 5 matchs / 2 jours → 3 max ; 4 le samedi


def test_s5_long_wait_counts_each_started_hour_beyond_three() -> None:
    t = _tournament()
    matches = generate_matches(t)
    lou = [m for m in matches if "LOU" in m.teams]
    placements = {lou[0].id: ("J1-9h", "T1"), lou[1].id: ("J1-15h", "T1")}  # fin 10 h → 15 h
    s5 = _get(score(t, _schedule(placements), matches), S.LONG_WAIT)
    detail = next(d for d in s5.details if d.subject == "LOU")
    assert detail.penalty == 2  # 5 h d'attente
    assert "5 h d'attente" in detail.message
    # 3 h 30 d'attente : une heure entamée au-delà de 3 h.
    t2 = t.model_copy(
        update={
            "slots": [
                *t.slots,
                Slot(id="X", day=date(2026, 12, 5), start=time(13, 30), duration_minutes=60),
            ]
        }
    )
    placements = {lou[0].id: ("J1-9h", "T1"), lou[1].id: ("X", "T1")}
    assert _get(score(t2, _schedule(placements), matches), S.LONG_WAIT).penalty == 1


def test_total_is_the_weighted_sum_and_zero_weight_disables() -> None:
    t = load_tournament(DATASETS / "small.json")
    report = plan(t)
    assert report.result is not None and report.result.assignment is not None
    schedule = to_schedule(report.result.assignment)
    base = score(t, schedule, report.matches)
    assert base.total == sum(c.weight * c.penalty for c in base.constraints)
    assert [c.weight for c in base.constraints] == list(t.effective_weights.values())

    muted = t.model_copy(update={"weights": {cid: 0 for cid in S}})
    report_muted = score(muted, schedule, report.matches)
    assert report_muted.total == 0
    # Pénalités toujours calculées et expliquées : seul le coût est nul.
    assert [c.penalty for c in report_muted.constraints] == [c.penalty for c in base.constraints]


def test_two_valid_schedules_are_compared_and_the_difference_is_explained() -> None:
    t = _tournament(fields=2, days=2)
    matches = generate_matches(t)
    # A : un seul terrain, en partant de 17 h. B : les deux terrains, en partant de 9 h.
    a = _valid_greedy(t, matches, prefer_late=True, balanced=False)
    b = _valid_greedy(t, matches, prefer_late=False, balanced=True)
    for placements in (a, b):
        assert validate(t, _schedule(placements), matches) == []
    sa, sb = score(t, _schedule(a), matches), score(t, _schedule(b), matches)
    assert sb.total < sa.total
    better = {c.id: _get(sa, c.id).cost - c.cost for c in sb.constraints}
    assert better[S.FIELD_BALANCE] > 0 and better[S.AVOID_LATE_SLOTS] > 0
    assert sum(better.values()) == sa.total - sb.total


def _valid_greedy(
    t: Tournament, matches: list[Match], *, prefer_late: bool, balanced: bool
) -> dict[str, tuple[str, str]]:
    """Placement glouton valide (pas deux matchs d'une équipe sur le même créneau)."""
    slots = [s.id for s in sorted(t.slots, key=lambda s: s.start, reverse=prefer_late)]
    fields = [f.id for f in t.fields] if balanced else [t.fields[0].id]
    placements: dict[str, tuple[str, str]] = {}
    busy: dict[str, set[str]] = {}
    used: set[tuple[str, str]] = set()
    for i, m in enumerate(matches):
        for slot in slots:
            if busy.get(slot, set()) & set(m.teams):
                continue
            order = fields[i % len(fields) :] + fields[: i % len(fields)]
            free = [f for f in order if (slot, f) not in used]
            if free:
                placements[m.id] = (slot, free[0])
                used.add((slot, free[0]))
                busy.setdefault(slot, set()).update(m.teams)
                break
    assert len(placements) == len(matches)
    return placements


def test_jobs_and_score_endpoint_return_the_score(tmp_path: Path) -> None:
    t = load_tournament(DATASETS / "small.json")
    with TestClient(create_app(database_path=tmp_path / "db.sqlite")) as client:
        job = client.post(
            "/api/schedules", json={"tournament": t.model_dump(mode="json", by_alias=True)}
        ).json()
        view = wait_for_result(client, job["job_id"])
        assert view["status"] == "solved"
        assert view["score"]["total"] == sum(c["cost"] for c in view["score"]["constraints"])
        assert [c["id"] for c in view["score"]["constraints"]] == [cid.value for cid in S]

        body = {
            "tournament": t.model_dump(mode="json", by_alias=True),
            "schedule": view["schedule"],
        }
        scored = client.post("/api/schedules/score", json=body).json()
        assert scored["violations"] == []
        assert scored["score"] == view["score"]

        # Un planning cassé est signalé, et quand même scoré.
        broken = {**body, "schedule": {"assignments": view["schedule"]["assignments"][1:]}}
        scored = client.post("/api/schedules/score", json=broken).json()
        assert scored["violations"]
        assert "total" in scored["score"]
