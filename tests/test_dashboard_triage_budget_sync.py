"""Regression tests ensuring Dashboard KPIs, Exam Pacing, and Daily Rhythm align with Triage 3.0 budget (default 350)."""

from datetime import date
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.anki_backlog_triage import get_triage_rep_quota
from app.db.repository import get_or_set_daily_baseline_due


@pytest.fixture
def client():
    return TestClient(app)


def test_triage_rep_quota_caps_large_backlog_at_350():
    """Fallback & default budget cap raw 2105 backlog at 350."""
    q = get_triage_rep_quota(raw_due=2105, reps_done=0, rep_budget=None, use_live_triage=False)
    assert q["raw_due"] == 2105
    assert q["rep_target"] == 350
    assert q["rep_open"] == 350
    assert q["rep_budget_applied"] == 350
    assert q["is_capped"] is True


def test_triage_rep_quota_midday_and_goal_reached():
    """Mid-day progress counts down cleanly to 0 when 350 goal is reached."""
    q_mid = get_triage_rep_quota(raw_due=1985, reps_done=120, rep_budget=350, use_live_triage=False)
    assert q_mid["rep_target"] == 350
    assert q_mid["rep_open"] == 230

    q_done = get_triage_rep_quota(raw_due=1755, reps_done=350, rep_budget=350, use_live_triage=False)
    assert q_done["rep_target"] == 350
    assert q_done["rep_open"] == 0
    assert q_done["is_capped"] is True

    q_over = get_triage_rep_quota(raw_due=1725, reps_done=380, rep_budget=350, use_live_triage=False)
    assert q_over["rep_target"] == 350
    assert q_over["rep_open"] == 0


def test_triage_rep_quota_small_backlog_and_custom_budgets():
    """Backlog smaller than 350 is not inflated; custom budgets and Alle (9999) work."""
    q_small = get_triage_rep_quota(raw_due=140, reps_done=20, rep_budget=350, use_live_triage=False)
    assert q_small["rep_target"] == 160
    assert q_small["rep_open"] == 140
    assert q_small["is_capped"] is False

    q_custom = get_triage_rep_quota(raw_due=2105, reps_done=0, rep_budget=500, use_live_triage=False)
    assert q_custom["rep_target"] == 500
    assert q_custom["rep_open"] == 500

    q_all = get_triage_rep_quota(raw_due=2105, reps_done=0, rep_budget=9999, use_live_triage=False)
    assert q_all["rep_target"] == 2105
    assert q_all["rep_open"] == 2105
    assert q_all["rep_budget_applied"] is None
    assert q_all["is_capped"] is False


def test_triage_rep_quota_respects_a1_vortag_overflow():
    """When yesterday's new A1 cards exceed 350, all A1 cards stay mandatory above 350."""
    fake_triage_start = {
        "connected": True,
        "total_due_today": 2105,
        "already_repeated_today": 0,
        "effective_today_target": 410,
        "remaining_budget_today": 350,
        "budget_accumulated_cards": 410,
        "a1_overflow_cards": 60,
    }
    with patch("app.services.anki_backlog_triage.calculate_backlog_triage", return_value=fake_triage_start):
        q = get_triage_rep_quota(raw_due=2105, reps_done=0, rep_budget=350, use_live_triage=True)
    assert q["from_triage"] is True
    assert q["rep_target"] == 410
    assert q["rep_open"] == 410
    assert q["a1_overflow"] == 60

    # After finishing 350 cards, 60 A1 overflow cards MUST still remain open
    fake_triage_after_350 = {
        "connected": True,
        "total_due_today": 1755,
        "already_repeated_today": 350,
        "effective_today_target": 410,
        "remaining_budget_today": 0,
        "budget_accumulated_cards": 60,
        "a1_overflow_cards": 60,
    }
    with patch("app.services.anki_backlog_triage.calculate_backlog_triage", return_value=fake_triage_after_350):
        q2 = get_triage_rep_quota(raw_due=1755, reps_done=350, rep_budget=350, use_live_triage=True)
    assert q2["rep_target"] == 410
    assert q2["rep_open"] == 60
    assert q2["a1_overflow"] == 60


def test_triage_rep_quota_respects_smart_mode_goal_reached():
    """When Triage reports remaining_budget_today == 0 and no A1 overflow, rep_open is 0."""
    fake_triage_done = {
        "connected": True,
        "total_due_today": 1755,
        "already_repeated_today": 350,
        "effective_today_target": 350,
        "remaining_budget_today": 0,
        "budget_accumulated_cards": 350,  # preview list when done
        "a1_overflow_cards": 0,
    }
    with patch("app.services.anki_backlog_triage.calculate_backlog_triage", return_value=fake_triage_done):
        q = get_triage_rep_quota(raw_due=1755, reps_done=350, rep_budget=350, use_live_triage=True)
    assert q["rep_target"] == 350
    assert q["rep_open"] == 0


def test_daily_baseline_heals_stale_uncapped_2105_to_350(tmp_path):
    """get_or_set_daily_baseline_due clamps previously stored 2105 down to 350 when max_cap=350."""
    test_date = "2027-07-19"
    test_user = "test_triage_cap_user"
    snap_file = tmp_path / "cached_daily_baselines.json"
    try:
        with patch("app.db.repository._get_baselines_snapshot_path", return_value=snap_file):
            # Simulate stale uncapped baseline
            b1 = get_or_set_daily_baseline_due(test_date, current_due=2105, reviewed_reps=0, user_id=test_user)
            assert b1 == 2105

            # Now apply Triage cap 350 -> must heal down to 350
            b2 = get_or_set_daily_baseline_due(test_date, current_due=350, reviewed_reps=0, user_id=test_user, max_cap=350)
            assert b2 == 350

            # If student actually reviewed 380 cards, baseline preserves actual reviewed count (380)
            b3 = get_or_set_daily_baseline_due(test_date, current_due=0, reviewed_reps=380, user_id=test_user, max_cap=350)
            assert b3 == 380
    finally:
        from app.db.database import get_db_connection
        with get_db_connection() as conn:
            conn.execute(
                "DELETE FROM rhythm_daily_baselines WHERE user_id = ? AND source_date = ?",
                (test_user, test_date),
            )


def test_api_exam_pacing_and_daily_rhythm_align_with_triage_350(client):
    """Both /exam/pacing and /daily-rhythm cap huge 2105 backlog at Triage 350 by default."""
    fake_desktop = {
        "due_today_count": 2105,
        "repetition_cards_count": 0,
        "new_cards_count": 0,
        "first_review_time": None,
        "last_review_time": None,
    }
    fake_triage_350 = {
        "connected": True,
        "total_due_today": 2105,
        "already_repeated_today": 0,
        "effective_today_target": 350,
        "remaining_budget_today": 350,
        "budget_accumulated_cards": 350,
        "a1_overflow_cards": 0,
    }
    fake_triage_450 = dict(fake_triage_350, effective_today_target=450, remaining_budget_today=450, budget_accumulated_cards=450)

    today_str = date.today().isoformat()

    with patch("app.services.anki_desktop_sync.get_cached_desktop_sync_state", return_value=fake_desktop), \
         patch("app.services.anki_desktop_sync.read_live_anki_desktop_state", return_value=fake_desktop), \
         patch("app.services.anki_backlog_triage.calculate_backlog_triage", return_value=fake_triage_350):
        resp_p = client.get(f"/api/v1/schedule/exam/pacing?target_date={today_str}")
        assert resp_p.status_code == 200
        p = resp_p.json()
        assert p["due_reviews_today"] == 350
        assert p["raw_due_reviews_today"] == 2105
        assert p["triage_rep_target"] == 350
        assert p["rep_budget_applied"] == 350
        assert p["total_daily_cards_needed"] == p["daily_target_cards"] + 350
        assert "2105 Wiederholungen" not in p["advice"]

        resp_r = client.get(f"/api/v1/schedule/daily-rhythm?target_date={today_str}")
        assert resp_r.status_code == 200
        r = resp_r.json()
        b1 = next(b for b in r["blocks"] if "morning_reps" in b.get("id", ""))
        assert "(350 Karten)" in b1["title"]
        assert "2105" not in b1["title"]
        assert r["raw_due_today"] == 2105
        assert r["triage_rep_target"] == 350

    with patch("app.services.anki_desktop_sync.get_cached_desktop_sync_state", return_value=fake_desktop), \
         patch("app.services.anki_desktop_sync.read_live_anki_desktop_state", return_value=fake_desktop), \
         patch("app.services.anki_backlog_triage.calculate_backlog_triage", return_value=fake_triage_450):
        resp_p450 = client.get(f"/api/v1/schedule/exam/pacing?target_date={today_str}&rep_budget=450")
        assert resp_p450.status_code == 200
        assert resp_p450.json()["due_reviews_today"] == 450

        resp_r450 = client.get(f"/api/v1/schedule/daily-rhythm?target_date={today_str}&rep_budget=450")
        assert resp_r450.status_code == 200
        b1_450 = next(b for b in resp_r450.json()["blocks"] if "morning_reps" in b.get("id", ""))
        assert "(450 Karten)" in b1_450["title"]

    # Restore today's default 350 baseline cleanly
    get_or_set_daily_baseline_due(today_str, current_due=350, reviewed_reps=0, max_cap=350)
