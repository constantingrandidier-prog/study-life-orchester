from datetime import date

from fastapi.testclient import TestClient

from app.main import app
from app.services.anki_backlog_triage import (
    _apply_budget,
    calculate_backlog_triage,
    parse_curriculum_deck,
)
from app.services.exam_pacing import calculate_exam_pacing
from app.services.semester_config import (
    expand_vacation_dates,
    get_active_semester_profile,
    get_autopilot_semester_phase,
    get_vacation_phase_status,
    save_active_semester_profile,
)
from app.services.workload_forecast import _apply_forecast_budget_rollover


def test_budapest_vacation_phases_and_zero_card_rollover():
    prof = get_active_semester_profile(user_id="student")
    vac_dates = expand_vacation_dates(prof)

    # Default student profile must contain Budapest 2026-12-29 .. 2027-01-03 (6 days)
    for iso_d in (
        "2026-12-29",
        "2026-12-30",
        "2026-12-31",
        "2027-01-01",
        "2027-01-02",
        "2027-01-03",
    ):
        assert iso_d in vac_dates, f"Missing Budapest vacation date {iso_d}"
        assert "Budapest" in vac_dates[iso_d]

    # 1) Pre-Trip Shield 48h before departure (27. & 28.12.)
    st_pre = get_vacation_phase_status(date(2026, 12, 28), profile=prof)
    assert st_pre["mode"] == "pre_trip"
    assert st_pre["recommend_zero_new_cards"] is True
    assert st_pre["is_vacation_day"] is False

    # 2) In-Trip during Budapest (30.12.)
    st_in = get_vacation_phase_status(date(2026, 12, 30), profile=prof)
    assert st_in["mode"] == "in_trip"
    assert st_in["is_vacation_day"] is True
    assert st_in["recommend_zero_new_cards"] is True

    # 3) Post-Trip Re-Entry (04.01.)
    st_re = get_vacation_phase_status(date(2027, 1, 4), profile=prof)
    assert st_re["mode"] == "re_entry"
    assert st_re["is_vacation_day"] is False

    # 4) Exam Pacing sets 0 new cards during Budapest & Pre-Trip Shield
    pacing_in_trip = calculate_exam_pacing(target_date=date(2026, 12, 30), user_id="student")
    assert pacing_in_trip["is_vacation_day"] is True
    assert pacing_in_trip["daily_target_cards"] == 0

    pacing_pre_trip = calculate_exam_pacing(target_date=date(2026, 12, 28), user_id="student")
    assert pacing_pre_trip["is_pre_trip_freeze"] is True
    assert pacing_pre_trip["daily_target_cards"] == 0

    # 5) 14-Day Forecast Rollover sets planned_due=0 on Budapest days and carries due cards onto 04.01.+
    raw_fc = {
        "days": [
            {"date": "2026-12-28", "formatted_date": "Mo 28.12", "day_name": "Mo", "total_due": 400, "deck_breakdown": []},
            {"date": "2026-12-29", "formatted_date": "Di 29.12", "day_name": "Di", "total_due": 120, "deck_breakdown": []},
            {"date": "2026-12-30", "formatted_date": "Mi 30.12", "day_name": "Mi", "total_due": 100, "deck_breakdown": []},
            {"date": "2027-01-04", "formatted_date": "Mo 04.01", "day_name": "Mo", "total_due": 80, "deck_breakdown": []},
        ]
    }
    rolled = _apply_forecast_budget_rollover(raw_fc, daily_budget=350)
    d_by_iso = {d["date"]: d for d in rolled["days"]}

    assert d_by_iso["2026-12-28"]["planned_due"] == 350
    assert d_by_iso["2026-12-29"]["is_vacation"] is True
    assert d_by_iso["2026-12-29"]["planned_due"] == 0
    assert d_by_iso["2026-12-30"]["is_vacation"] is True
    assert d_by_iso["2026-12-30"]["planned_due"] == 0
    # Carryover from 28.12 (50) + 29.12 (120) + 30.12 (100) + native 04.01 (80) = 350 on 04.01!
    assert d_by_iso["2027-01-04"]["is_vacation"] is False
    assert d_by_iso["2027-01-04"]["carryover_in"] == 270
    assert d_by_iso["2027-01-04"]["planned_due"] == 350


def test_zone_b_high_yield_guarantee_and_monster_deck_cap():
    """
    Verifies that when A1 + A2 leave 91 cards of a 350-card budget, a single 91-card Zone-C
    anti-starvation monster subdeck NEVER starves Zone-B High-Yield subdecks to 0 cards!
    """
    def _mk_sd(did, tb, prof, sub, y_lvl, due, vort=0, young=0, days_ago=3.0, r_pct=74.0):
        return {
            "did": did,
            "themenblock": tb,
            "dozent": prof,
            "deck_name": f"{tb} › {prof}",
            "subdeck": sub,
            "full_anki_deck": f"2. SJ - 1::{tb}::{prof}::{sub}",
            "has_children": False,
            "yield_level": y_lvl,
            "yield_label": "High-Yield" if y_lvl == "high" else "Med-Yield",
            "all_due": due,
            "vortag_due": vort,
            "young_due": young,
            "smart_due_counts": {"0.78": due, "0.80": due, "0.82": due, "0.85": due},
            "weak_due_counts": {"0.78": due, "0.80": due, "0.82": due, "0.85": due},
            "time_risk_due_counts": {"0.78": 0, "0.80": 0, "0.82": 0, "0.85": 0},
            "avg_r_pct": r_pct,
            "avg_r_map": {"0.78": r_pct, "0.80": r_pct, "0.82": r_pct, "0.85": r_pct},
            "avg_overdue_days": days_ago,
            "avg_overdue_map": {"0.78": days_ago, "0.80": days_ago, "0.82": days_ago, "0.85": days_ago},
            "days_since_last_review": days_ago,
            "fail_rate_pct": 25.0,
            "repeated_today": 0,
            "repeated_yesterday": 0,
        }

    def _mk_topic(tb, prof, y_lvl, sds):
        tot = sum(s["all_due"] for s in sds)
        vort = sum(s["vortag_due"] for s in sds)
        young = sum(s["young_due"] for s in sds)
        max_days = max(s["days_since_last_review"] for s in sds)
        return {
            "themenblock": tb,
            "dozent": prof,
            "deck_name": f"{tb} › {prof}",
            "real_anki_prefixes": [f"2. SJ - 1::{tb}::{prof}"],
            "deck_clause": f'deck:"2. SJ - 1::{tb}::{prof}*"',
            "total_cards": 300,
            "due_today": tot,
            "vortag_due_today": vort,
            "young_due_today": young,
            "learned_yesterday": vort,
            "learned_yesterday_due_today": vort,
            "yesterday_subdecks": [{"subdeck": s["subdeck"], "new_learned": s["vortag_due"], "due_now": s["all_due"]} for s in sds if s["vortag_due"] > 0],
            "yield_level": y_lvl,
            "yield_label": "High-Yield" if y_lvl == "high" else "Med-Yield",
            "smart_due_counts": {"0.78": tot, "0.80": tot, "0.82": tot, "0.85": tot},
            "weak_due_counts": {"0.78": tot, "0.80": tot, "0.82": tot, "0.85": tot},
            "time_risk_due_counts": {"0.78": 0, "0.80": 0, "0.82": 0, "0.85": 0},
            "solid_due_counts": {"0.78": 0, "0.80": 0, "0.82": 0, "0.85": 0},
            "all_avg_retrievability_pct": 74.0,
            "smart_avg_retrievability_map": {"0.78": 74.0, "0.80": 74.0, "0.82": 74.0, "0.85": 74.0},
            "all_avg_overdue_days": max_days,
            "smart_avg_overdue_map": {"0.78": max_days, "0.80": max_days, "0.82": max_days, "0.85": max_days},
            "smart_avg_unseen_map": {"0.78": max_days, "0.80": max_days, "0.82": max_days, "0.85": max_days},
            "days_since_last_review": max_days,
            "raw_days_since_last_review": max_days,
            "fail_rate_pct": 25.0,
            "retention_rate_pct": 75.0,
            "avg_ease_pct": 230.0,
            "repeated_today": 0,
            "repeated_yesterday": 0,
            "due_tomorrow": 20,
            "active_reviews": 200,
            "total_fails": 25,
            "total_reviews": 100,
            "smart_subdecks": sds,
        }

    t_a1 = _mk_topic("TB Endokrinologie", "Hall", "high", [_mk_sd(1, "TB Endokrinologie", "Hall", "Nebenniere", "high", 90, vort=90, days_ago=1.0)])
    t_a2 = _mk_topic("TB Stoffwechsel", "Hersberger", "medium", [_mk_sd(2, "TB Stoffwechsel", "Hersberger", "Lipide", "medium", 169, young=150, days_ago=2.0)])
    t_c_monster = _mk_topic("TB Verdauung", "Borsig", "medium", [_mk_sd(3, "TB Verdauung", "Borsig", "MonsterDeck91", "medium", 91, days_ago=12.0)])
    t_b_hy = _mk_topic("TB Herz-Kreislauf", "Lüscher", "high", [_mk_sd(4, "TB Herz-Kreislauf", "Lüscher", "Herzinsuffizienz", "high", 71, days_ago=5.0)])

    payload = {
        "connected": True,
        "topics": [t_a1, t_a2, t_c_monster, t_b_hy],
        "themenbloecke": [],
    }
    _apply_budget(payload, budget=350, focus_mode="smart", r_threshold=0.85, exam_focus="all")

    zs = payload["zone_summary"]
    assert zs["A1"]["selected_cards"] == 90
    assert zs["A2"]["selected_cards"] == 169
    # Post A1+A2 remaining budget = 91 cards -> Zone B must get >= 32 cards (35% of 91), NEVER 0!
    assert zs["B"]["selected_cards"] >= 32, f"Zone B was starved: {zs['B']}"
    assert zs["C_starvation"]["selected_cards"] <= 59, f"Zone C monster deck was not capped: {zs['C_starvation']}"
    assert payload["budget_accumulated_cards"] == 350


def test_multi_semester_generic_deck_parsing_and_autopilot():
    new_sem_profile = {
        "semester_label": "2. SJ – Frühjahrssemester",
        "root_deck_prefix": "2. SJ - 2",
        "semester_start_date": "2027-02-15",
        "primary_exam_date": "2027-06-22",
        "primary_exam_name": "MP3",
        "secondary_exam_date": "2027-06-24",
        "secondary_exam_name": "MP4",
        "ignored_keywords": ["wahlfach", "altfragen_skip"],
        "vacation_blocks": [],
        "deck_cap_per_day": 45,
        "zone_b_min_share_pct": 35,
    }

    # Generic 2-level, 3-level, and 4-level decks under a brand-new semester root work on Day 1
    assert parse_curriculum_deck("2. SJ - 2::Niere & Elektrolyte::1 Wagner::Glomeruläre Filtration", profile=new_sem_profile) == (
        "Niere & Elektrolyte",
        "Wagner",
    )
    assert parse_curriculum_deck("2. SJ - 2::Pharmakologie::Autonomes Nervensystem", profile=new_sem_profile) == (
        "Pharmakologie",
        "Autonomes Nervensystem",
    )
    assert parse_curriculum_deck("Vorklinik::2. SJ - 2::Neurologie", profile=new_sem_profile) == (
        "Neurologie",
        "Allgemein",
    )
    # Custom ignored keyword filters out excluded deck automatically
    assert parse_curriculum_deck("2. SJ - 2::Wahlfach Sportmedizin::Knie", profile=new_sem_profile) == (None, None)
    # Old semester deck is cleanly ignored once root_deck_prefix switched to 2. SJ - 2
    assert parse_curriculum_deck("2. SJ - 1::TB Atmung::Loffing::Lunge", profile=new_sem_profile) == (None, None)

    # Autopilot switches to `semester_aufbau` >28d before exam and `exam_bombenfest` <=28d before exam
    ap_early = get_autopilot_semester_phase(ref_date=date(2027, 3, 1), profile=new_sem_profile)
    assert ap_early["phase_id"] == "semester_aufbau"
    assert ap_early["recommended_r_threshold"] == 0.85

    ap_final = get_autopilot_semester_phase(ref_date=date(2027, 6, 5), profile=new_sem_profile)
    assert ap_final["phase_id"] == "exam_bombenfest"
    assert ap_final["days_to_next_exam"] == 17


def test_triage_4_0_api_thresholds_exam_focus_and_semester_profile_endpoints():
    client = TestClient(app)

    # 1) GET /semester-profile
    r_prof = client.get("/api/v1/schedule/semester-profile")
    assert r_prof.status_code == 200
    p_json = r_prof.json()
    assert p_json["ok"] is True
    orig_profile = p_json["profile"]
    assert orig_profile["root_deck_prefix"] == "2. SJ - 1"
    assert any("Budapest" in b.get("name", "") for b in orig_profile.get("vacation_blocks", []))

    # 2) POST /semester-profile round-trip (and restore exact original profile!)
    try:
        test_payload = dict(orig_profile, deck_cap_per_day=40)
        r_save = client.post("/api/v1/schedule/semester-profile", json=test_payload)
        assert r_save.status_code == 200
        assert r_save.json()["profile"]["deck_cap_per_day"] == 40
    finally:
        r_restore = client.post("/api/v1/schedule/semester-profile", json=orig_profile)
        assert r_restore.status_code == 200
        assert r_restore.json()["profile"]["deck_cap_per_day"] == orig_profile["deck_cap_per_day"]

    # 3) Triage 4.0 r_threshold=0.85 + Companion Filters + MP1/MP2 exam_focus
    r_t85 = client.get("/api/v1/schedule/anki/backlog-triage?max_capacity=350&focus_mode=smart&r_threshold=0.85")
    assert r_t85.status_code == 200
    t85 = r_t85.json()
    assert t85["triage_version"] == "3.0"
    assert t85["triage_engine"] == "4.0-bombenfest"
    assert abs(t85["r_threshold"] - 0.85) < 1e-6
    assert "FSRS" in t85["recommended_anki_sort"]
    cf = t85["companion_filters"]
    assert "introduced:1" in cf["evening_anchor"]["query"]
    assert cf["evening_anchor"]["reschedule"] is False
    assert "prop:lapses>=5" in cf["leech_clinic"]["query"]
    assert cf["leech_clinic"]["reschedule"] is False
    assert "prop:r<0.70" in cf["acute_rescue"]["query"]

    t_mp1 = calculate_backlog_triage(max_capacity=350, focus_mode="smart", r_threshold=0.85, exam_focus="mp1")
    for sd in t_mp1.get("selected_subdecks", []):
        tb_low = sd["themenblock"].lower()
        assert any(k in tb_low for k in ("blut", "immun", "herz", "kreislauf", "atmung", "lunge"))

    t_mp2 = calculate_backlog_triage(max_capacity=350, focus_mode="smart", r_threshold=0.85, exam_focus="mp2")
    for sd in t_mp2.get("selected_subdecks", []):
        tb_low = sd["themenblock"].lower()
        assert not any(k in tb_low for k in ("blut", "immun", "herz", "kreislauf", "atmung", "lunge"))

    # 4) Daily Rhythm on Budapest vacation date (2026-12-30) has 0 due and 0 new cards
    r_rhy = client.get("/api/v1/schedule/daily-rhythm?target_date=2026-12-30")
    assert r_rhy.status_code == 200
    rhy_data = r_rhy.json()
    assert rhy_data.get("new_cards_target", 0) == 0
    assert rhy_data.get("cards_due_today", 0) == 0
