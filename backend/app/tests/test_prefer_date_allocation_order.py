"""Prefer clicked day first; surplus backfills from oldest due."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from backend.app.services.payment_service import _order_schedules_for_allocation


def _sched(day: str):
    return SimpleNamespace(schedule_date=date.fromisoformat(day), id=day)


def test_order_without_prefer_keeps_input_order():
    rows = [_sched("2025-09-05"), _sched("2025-09-03"), _sched("2025-09-04")]
    ordered = _order_schedules_for_allocation(rows, None)
    assert [s.schedule_date.isoformat() for s in ordered] == [
        "2025-09-05",
        "2025-09-03",
        "2025-09-04",
    ]


def test_order_moves_prefer_first_keeps_rest():
    # Client sends: prefer/priority days then oldest-due backfill order.
    rows = [
        _sched("2025-09-07"),
        _sched("2025-09-01"),
        _sched("2025-09-02"),
        _sched("2025-09-04"),
    ]
    ordered = _order_schedules_for_allocation(rows, date(2025, 9, 7))
    assert [s.schedule_date.isoformat() for s in ordered] == [
        "2025-09-07",
        "2025-09-01",
        "2025-09-02",
        "2025-09-04",
    ]


def test_order_prefers_day_with_only_anchor_and_arrears():
    rows = [_sched("2025-09-05"), _sched("2025-09-03")]
    ordered = _order_schedules_for_allocation(rows, date(2025, 9, 5))
    assert [s.schedule_date.isoformat() for s in ordered] == [
        "2025-09-05",
        "2025-09-03",
    ]


def test_order_multi_select_priority_before_backfill():
    # prefer 6, priority 5, backfill 3 — client already ordered.
    rows = [_sched("2025-09-06"), _sched("2025-09-05"), _sched("2025-09-03")]
    ordered = _order_schedules_for_allocation(rows, date(2025, 9, 6))
    assert [s.schedule_date.isoformat() for s in ordered] == [
        "2025-09-06",
        "2025-09-05",
        "2025-09-03",
    ]


def test_order_unknown_prefer_keeps_input_order():
    rows = [_sched("2025-09-03"), _sched("2025-09-05")]
    ordered = _order_schedules_for_allocation(rows, date(2025, 9, 10))
    assert [s.schedule_date.isoformat() for s in ordered] == [
        "2025-09-03",
        "2025-09-05",
    ]
