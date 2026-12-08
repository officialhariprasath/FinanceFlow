"""Prefer clicked / payment_date day first; surplus to earlier dues."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from backend.app.services.payment_service import _order_schedules_for_allocation


def _sched(day: str):
    return SimpleNamespace(schedule_date=date.fromisoformat(day), id=day)


def test_order_without_prefer_is_chronological():
    rows = [_sched("2025-09-05"), _sched("2025-09-03"), _sched("2025-09-04")]
    ordered = _order_schedules_for_allocation(rows, None)
    assert [s.schedule_date.isoformat() for s in ordered] == [
        "2025-09-03",
        "2025-09-04",
        "2025-09-05",
    ]


def test_order_prefers_clicked_day_then_earlier():
    rows = [_sched("2025-09-03"), _sched("2025-09-04"), _sched("2025-09-05")]
    ordered = _order_schedules_for_allocation(rows, date(2025, 9, 5))
    assert [s.schedule_date.isoformat() for s in ordered] == [
        "2025-09-05",
        "2025-09-04",
        "2025-09-03",
    ]


def test_order_prefers_day_with_only_anchor_and_arrears():
    """₹200 on day 5 with day 3 selected → allocate day 5 first, then day 3."""
    rows = [_sched("2025-09-03"), _sched("2025-09-05")]
    ordered = _order_schedules_for_allocation(rows, date(2025, 9, 5))
    assert [s.schedule_date.isoformat() for s in ordered] == [
        "2025-09-05",
        "2025-09-03",
    ]


def test_order_multi_select_fills_chosen_days_before_arrears():
    """Select days 5+6 with surplus day 3 → pay 6, then 5, then 3."""
    rows = [_sched("2025-09-03"), _sched("2025-09-05"), _sched("2025-09-06")]
    ordered = _order_schedules_for_allocation(rows, date(2025, 9, 6))
    assert [s.schedule_date.isoformat() for s in ordered] == [
        "2025-09-06",
        "2025-09-05",
        "2025-09-03",
    ]


def test_order_unknown_prefer_falls_back_to_chronological():
    rows = [_sched("2025-09-03"), _sched("2025-09-05")]
    ordered = _order_schedules_for_allocation(rows, date(2025, 9, 10))
    assert [s.schedule_date.isoformat() for s in ordered] == [
        "2025-09-03",
        "2025-09-05",
    ]
