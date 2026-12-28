"""Scheduler tests."""
from __future__ import annotations

from datetime import datetime, timezone

from backend.automation.scheduler import compute_next


def test_interval():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    nxt = compute_next({"type": "interval", "minutes": 30}, now)
    assert nxt == now.replace(minute=30)


def test_daily_next_day():
    now = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    nxt = compute_next({"type": "daily", "hour": 9, "minute": 0}, now)
    assert nxt.day == 2


def test_daily_same_day():
    now = datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc)
    nxt = compute_next({"type": "daily", "hour": 9, "minute": 0}, now)
    assert nxt.hour == 9


def test_create_toggle_delete_job(services):
    j = services.scheduler.create_job("test", "scan", {"type": "interval", "minutes": 60}, {"path": "/x"}, enabled=False)
    assert j["enabled"] is False
    services.scheduler.toggle_job(j["id"], True)
    jobs = services.scheduler.list_jobs()
    assert any(job["id"] == j["id"] and job["enabled"] for job in jobs)
    assert services.scheduler.delete_job(j["id"]) is True