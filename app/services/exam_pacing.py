"""Service for calculating exam-oriented study pacing, daily card targets, and progress tracking."""

import math
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from app.db.repository import (
    delete_exam,
    get_daily_progress_for_date,
    get_exams,
    get_latest_ankiweb_stats,
    get_pacing_config,
    get_total_cards_completed_all_time,
    save_daily_progress,
    save_exam,
    save_pacing_config,
)
from app.services.semester_config import (
    SEMESTER_START_DATE,
    DEFAULT_DAILY_REP_BUDGET,
    get_active_semester_profile,
    expand_vacation_dates,
    get_vacation_phase_status,
)



WEEKDAY_NAMES_DE = [
    "Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"
]


def calculate_exam_pacing(
    target_date: Optional[date] = None,
    user_id: str = "student",
    rep_budget: Optional[int] = None,
    focus_mode: str = "smart",
    r_threshold: float = 0.80,
) -> Dict[str, Any]:
    """
    Calculate dynamic study pacing up to the first exam deadline.
    Considers configured rest days (e.g. Sundays), spontaneous joker dates,
    and a 14-day pure revision buffer before exam day.
    """
    curr_date = target_date if target_date is not None else date.today()

    # 1. Fetch exams
    exams_raw = get_exams(user_id=user_id)
    if not exams_raw:
        # Seed default exams if missing
        save_exam("Medizin 2. SJ – Prüfung 1", "2027-01-19", 8729, "Erste Modulprüfung 2. Studienjahr UZH", user_id)
        save_exam("Medizin 2. SJ – Prüfung 2", "2027-01-21", 8729, "Zweite Modulprüfung 2. Studienjahr UZH", user_id)
        exams_raw = get_exams(user_id=user_id)

    formatted_exams: List[Dict[str, Any]] = []
    next_exam: Optional[Dict[str, Any]] = None

    for ex in exams_raw:
        try:
            ex_date = datetime.strptime(ex["exam_date"], "%Y-%m-%d").date()
        except ValueError:
            continue
        days_left = (ex_date - curr_date).days
        item = {
            "id": ex["id"],
            "subject_name": ex["subject_name"],
            "exam_date": ex["exam_date"],
            "target_cards": ex.get("target_cards", 8729),
            "days_left": days_left,
            "notes": ex.get("notes"),
        }
        formatted_exams.append(item)
        if days_left >= 0 and (next_exam is None or days_left < next_exam["days_left"]):
            next_exam = item

    if not next_exam and formatted_exams:
        next_exam = formatted_exams[0]

    # Target exam date
    if next_exam:
        exam_target_date = datetime.strptime(next_exam["exam_date"], "%Y-%m-%d").date()
    else:
        exam_target_date = date(2027, 1, 19)

    calendar_days_to_exam = max(0, (exam_target_date - curr_date).days)

    # 2. Fetch user pacing configuration + semester profile vacations (e.g. Budapest 29.12.–03.01.)
    cfg = get_pacing_config(user_id=user_id)
    sem_prof = get_active_semester_profile(user_id=user_id)
    vacation_map = expand_vacation_dates(profile=sem_prof)
    vacation_status = get_vacation_phase_status(ref_date=curr_date, profile=sem_prof)
    try:
        sem_start_dt = datetime.strptime(sem_prof.get("semester_start_date") or "2026-09-14", "%Y-%m-%d").date()
    except Exception:
        sem_start_dt = SEMESTER_START_DATE

    free_weekdays = set(cfg.get("free_weekdays", [6]))  # 6 = Sunday
    joker_dates = set(cfg.get("joker_dates", []))
    all_free_dates = joker_dates | set(vacation_map.keys())
    revision_buffer_days = int(cfg.get("revision_buffer_days", 14))
    total_curriculum_cards = int(cfg.get("total_curriculum_cards", 8729))

    revision_start_date = max(curr_date, exam_target_date - timedelta(days=revision_buffer_days))

    # 3. Calculate remaining active learning days (before revision buffer starts)
    learning_days_remaining = 0
    scan_day = curr_date
    while scan_day < revision_start_date:
        is_free_weekday = scan_day.weekday() in free_weekdays
        is_free_date = scan_day.isoformat() in all_free_dates
        if not is_free_weekday and not is_free_date:
            learning_days_remaining += 1
        scan_day += timedelta(days=1)

    # Safety floor
    if learning_days_remaining == 0 and calendar_days_to_exam > 0:
        learning_days_remaining = max(1, calendar_days_to_exam)

    # 4. Check if today is a rest day or vacation day
    curr_date_str = curr_date.isoformat()
    is_vacation_day = curr_date_str in vacation_map
    is_joker_day = curr_date_str in joker_dates
    is_weekday_free = curr_date.weekday() in free_weekdays
    is_revision_phase = curr_date >= revision_start_date and curr_date <= exam_target_date
    is_pre_trip_freeze = (vacation_status.get("mode") == "pre_trip")

    is_rest_day = is_vacation_day or is_joker_day or is_weekday_free
    rest_day_reason: Optional[str] = None
    if is_vacation_day:
        rest_day_reason = f"✈️ Abwesenheit / Urlaub: {vacation_map[curr_date_str]} (0 Karten geplant)"
    elif is_joker_day:
        rest_day_reason = "Joker-Tag aktiv (Spontane Pause)"
    elif is_weekday_free:
        day_name = WEEKDAY_NAMES_DE[curr_date.weekday()]
        rest_day_reason = f"Regulärer Ruhetag ({day_name})"
    elif is_revision_phase:
        rest_day_reason = "14-Tage Revisionsphase (Reines Wiederholen, keine neuen Karten)"

    # 5. Semester Timeline & Cumulative Backlog Metrics
    # Total active learning days across the whole semester (before revision buffer)
    total_semester_learning_days = 0
    s_day = sem_start_dt
    while s_day < revision_start_date:
        if s_day.weekday() not in free_weekdays and s_day.isoformat() not in all_free_dates:
            total_semester_learning_days += 1
        s_day += timedelta(days=1)
    total_semester_learning_days = max(1, total_semester_learning_days)
    base_daily_quota = math.ceil(total_curriculum_cards / total_semester_learning_days)

    # Active learning days strictly elapsed before curr_date
    elapsed_learning_days = 0
    e_day = sem_start_dt
    while e_day < curr_date:
        if e_day.weekday() not in free_weekdays and e_day.isoformat() not in all_free_dates:
            elapsed_learning_days += 1
        e_day += timedelta(days=1)

    # All-time card progress metrics (including today)
    total_cards_completed = get_total_cards_completed_all_time(user_id=user_id)
    if user_id == "student":
        try:
            from app.services.curriculum_roadmap_service import get_actual_curriculum_cards_learned
            actual_curr_learned = get_actual_curriculum_cards_learned()
            if actual_curr_learned > 0:
                total_cards_completed = max(total_cards_completed, actual_curr_learned)
        except Exception:
            pass
    remaining_curriculum_cards = max(0, total_curriculum_cards - total_cards_completed)

    # Today's actual logged cards (auto-synchronized with Anki Desktop - ONLY NEW CARDS)
    cards_completed_today = 0
    today_log = get_daily_progress_for_date(curr_date, user_id=user_id)
    if today_log and today_log.get("source") == "manual":
        cards_completed_today = today_log.get("cards_completed", 0)
    else:
        try:
            if user_id == "student":
                from app.services.anki_desktop_sync import read_live_anki_desktop_state
                sync_res = read_live_anki_desktop_state(target_date_str=curr_date.isoformat())
                if sync_res and sync_res.get("connected"):
                    auto_cnt = sync_res.get("new_cards_count", sync_res.get("today_reviewed_count", 0))
                    if auto_cnt is not None:
                        cards_completed_today = auto_cnt
        except Exception:
            pass

    if cards_completed_today == 0 and today_log:
        cards_completed_today = today_log.get("cards_completed", 0)

    # Cards completed strictly before curr_date
    from app.db.repository import get_db_connection
    cards_completed_prior = 0
    try:
        with get_db_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT COALESCE(SUM(cards_completed), 0) FROM daily_progress_logs WHERE user_id = ? AND log_date < ?",
                (user_id, curr_date.isoformat())
            )
            cards_completed_prior = cur.fetchone()[0] or 0
    except Exception:
        cards_completed_prior = 0

    if user_id == "student":
        cards_completed_prior = max(0, total_cards_completed - cards_completed_today)

    expected_cards_prior = elapsed_learning_days * base_daily_quota
    prior_backlog = max(0, expected_cards_prior - cards_completed_prior)

    # Remaining cards to complete across remaining learning days
    remaining_curriculum_cards_for_quota = max(0, total_curriculum_cards - cards_completed_prior)

    # Calculate daily target (0 new cards recommended on Pre-Trip Shield days 48h before a trip!)
    if is_rest_day or is_revision_phase or is_pre_trip_freeze:
        daily_target_cards = 0
    else:
        daily_target_cards = math.ceil(remaining_curriculum_cards_for_quota / max(1, learning_days_remaining))
        try:
            from app.services.curriculum_roadmap_service import generate_curriculum_roadmap
            rdm = generate_curriculum_roadmap(target_date=curr_date, sync_active_day=False, user_id=user_id)
            date_iso = curr_date.isoformat()
            for d in rdm.get("schedule", []):
                if d.get("date") == date_iso:
                    if not d.get("is_rest_day") and d.get("target_cards", 0) > 0:
                        daily_target_cards = d["target_cards"]
                    break
        except Exception:
            pass

    if is_rest_day:
        cumulative_backlog = max(0, prior_backlog - cards_completed_today)
        effective_rem_days = max(1, learning_days_remaining)
        backlog_spread_per_day = math.ceil(cumulative_backlog / effective_rem_days) if (cumulative_backlog > 0 and effective_rem_days > 0) else 0
    else:
        # On an active learning day:
        # Today's baseline is base_daily_quota.
        # Any cards completed today beyond base_daily_quota directly reduce the cumulative backlog!
        if cards_completed_today > base_daily_quota:
            surplus_today = cards_completed_today - base_daily_quota
            cumulative_backlog = max(0, prior_backlog - surplus_today)
        else:
            cumulative_backlog = prior_backlog

        # If today's target is already completed, the spread applies to the remaining days after today
        if cards_completed_today >= daily_target_cards and daily_target_cards > 0:
            effective_rem_days = max(1, learning_days_remaining - 1)
        else:
            effective_rem_days = max(1, learning_days_remaining)

        backlog_spread_per_day = math.ceil(cumulative_backlog / effective_rem_days) if (cumulative_backlog > 0 and effective_rem_days > 0) else 0

    # Detailed backlog explanation
    if is_rest_day:
        backlog_explanation = f"Eingeplanter Ruhetag: {rest_day_reason}"
    elif cumulative_backlog > 0:
        theoretical_target = base_daily_quota + backlog_spread_per_day
        evaluated_days = elapsed_learning_days + 1 if (cards_completed_today >= daily_target_cards and daily_target_cards > 0) else elapsed_learning_days
        if daily_target_cards != theoretical_target:
            backlog_explanation = (
                f"⚖️ +{backlog_spread_per_day} Karten/Tag Richtwert aus kumulativem Rückstand "
                f"({cumulative_backlog} Karten Rückstand aus {evaluated_days} Tagen über {effective_rem_days} verbleibende Lerntage verteilt: "
                f"Soll-Schnitt {base_daily_quota} + {backlog_spread_per_day} = {theoretical_target} Karten/Tag; "
                f"heute didaktisch zugeteilt: {daily_target_cards} neue Karten aus ganzen Vorlesungs-Decks)."
            )
        else:
            backlog_explanation = (
                f"⚖️ +{backlog_spread_per_day} Karten/Tag aus kumulativem Rückstand "
                f"({cumulative_backlog} Karten Rückstand aus {evaluated_days} Tagen über {effective_rem_days} verbleibende Lerntage verteilt: "
                f"Basis {base_daily_quota} + {backlog_spread_per_day} = {daily_target_cards} neue Karten heute)."
            )
    elif cards_completed_prior > expected_cards_prior:
        surplus = cards_completed_prior - expected_cards_prior
        backlog_explanation = (
            f"🎉 {surplus} Karten Vorsprung erarbeitet! Dein Tagespensum ist entlastet "
            f"({daily_target_cards} statt Basis {base_daily_quota} neue Karten heute)."
        )
    else:
        backlog_explanation = f"Standard-Tagesziel von {daily_target_cards} neuen Karten (Voll im Soll)."

    cards_remaining_today = max(0, daily_target_cards - cards_completed_today)

    if daily_target_cards > 0:
        completion_percentage_today = round(min(100.0, (cards_completed_today / daily_target_cards) * 100), 1)
    else:
        completion_percentage_today = 100.0 if (is_rest_day or cards_completed_today > 0) else 0.0

    overall_progress_percentage = round(
        min(100.0, (total_cards_completed / total_curriculum_cards) * 100), 1
    ) if total_curriculum_cards > 0 else 0.0

    # Scenarios: 7d, 6d (Sonntag frei), 5d (Wochenende frei)
    days_to_buffer = max(1, (revision_start_date - curr_date).days)
    pace_7d = math.ceil(remaining_curriculum_cards / days_to_buffer)
    pace_6d = math.ceil(remaining_curriculum_cards / max(1, math.floor(days_to_buffer * 6 / 7)))
    pace_5d = math.ceil(remaining_curriculum_cards / max(1, math.floor(days_to_buffer * 5 / 7)))

    # Readiness calculation incorporating retention rate
    anki_stats = get_latest_ankiweb_stats() or {}
    # Exam readiness: based on curriculum completed scaled by retention quality
    if overall_progress_percentage <= 0.0:
        exam_readiness_score = 0.0
    else:
        retention = anki_stats.get("retention_rate", 85.0) / 100.0
        retention_quality = min(1.0, max(0.5, retention))
        exam_readiness_score = round(overall_progress_percentage * retention_quality, 1)

    # 6. Real Anki Due Reviews & Weakness Metrics (aligned with Triage 3.0 daily budget, default 350)
    raw_due_reviews = 0
    reps_done_today = 0
    weakness_summary = None
    try:
        from app.services.anki_desktop_sync import get_cached_desktop_sync_state
        cached_sync = get_cached_desktop_sync_state(target_date_str=curr_date_str)
        if cached_sync and cached_sync.get("due_today_count") is not None:
            raw_due_reviews = int(cached_sync.get("due_today_count", 0))
            reps_done_today = int(cached_sync.get("repetition_cards_count", 0) or 0)
    except Exception:
        pass

    if raw_due_reviews == 0:
        try:
            from app.services.anki_weakness_service import get_anki_due_and_weaknesses
            anki_info = get_anki_due_and_weaknesses()
            raw_due_reviews = anki_info.get("due_reviews_count", 0)
        except Exception:
            raw_due_reviews = 0

    try:
        from app.services.anki_backlog_triage import get_triage_rep_quota
        rep_quota = get_triage_rep_quota(
            raw_due=raw_due_reviews,
            reps_done=reps_done_today,
            rep_budget=rep_budget,
            focus_mode=focus_mode,
            r_threshold=r_threshold,
            use_live_triage=(curr_date == date.today()),
        )
        due_reviews = rep_quota["rep_open"]
        triage_rep_target = rep_quota["rep_target"]
        rep_budget_applied = rep_quota["rep_budget_applied"]
    except Exception:
        eff_b = None if (rep_budget is not None and rep_budget >= 9000) else (
            max(10, int(rep_budget)) if rep_budget is not None else DEFAULT_DAILY_REP_BUDGET
        )
        triage_rep_target = min(eff_b, raw_due_reviews + reps_done_today) if eff_b is not None else (raw_due_reviews + reps_done_today)
        due_reviews = min(raw_due_reviews, max(0, triage_rep_target - reps_done_today))
        rep_budget_applied = eff_b

    try:
        from app.services.anki_weakness_service import get_anki_due_and_weaknesses
        anki_info = get_anki_due_and_weaknesses()
        weaks = anki_info.get("weakness_topics", [])
        if weaks:
            top_w = weaks[0]
            weakness_summary = f"⚠️ Schwachstelle: {top_w['deck_name']} ({top_w['fail_rate']}% Fehler)"
    except Exception:
        pass

    if is_vacation_day:
        triage_rep_target = 0
        due_reviews = 0
    total_daily_cards_needed = daily_target_cards + triage_rep_target

    # Dynamic Tailored Advice reflecting actual backlog or surplus
    if is_vacation_day:
        advice = vacation_status.get("advice") or f"✈️ {rest_day_reason}. Geniesse deine freie Zeit!"
    elif is_pre_trip_freeze:
        advice = vacation_status.get("advice") or "🛡️ Pre-Trip-Schutz: Heute 0 neue Karten – nur junge Wiederholungen stabilisieren!"
    elif is_rest_day:
        advice = f"Genieße deine Pause! {rest_day_reason}. Deine tägliche Pacing-Kurve hat diesen Ruhetag bereits eingerechnet."
    elif cards_completed_today >= daily_target_cards and daily_target_cards > 0:
        advice = f"🎉 Exzellent! Du hast {cards_completed_today} neue Karten in Anki gemeistert (Tagesziel von {daily_target_cards} zu {round(cards_completed_today/daily_target_cards*100)}% erfüllt). Voll auf Kurs!"
    elif cards_completed_today > 0:
        advice = f"🟢 Live aus Anki: {cards_completed_today} neue Karten erledigt – noch {cards_remaining_today} Karten bis zum Tagesziel ({daily_target_cards} Karten)."
    elif cumulative_backlog > 0:
        advice = (
            f"Heutiges Soll: {daily_target_cards} neue Karten + {due_reviews} Wiederholungen ({total_daily_cards_needed} gesamt). "
            f"Inklusive +{backlog_spread_per_day}/Tag Aufhol-Richtwert ({cumulative_backlog} Karten Rückstand bis Pufferstart)."
        )
    elif cards_completed_prior > expected_cards_prior:
        surplus = cards_completed_prior - expected_cards_prior
        advice = (
            f"Heutiges Soll: {daily_target_cards} neue Karten + {due_reviews} Wiederholungen ({total_daily_cards_needed} gesamt). "
            f"🎉 {surplus} Karten Vorsprung auf den Semesterplan!"
        )
    else:
        advice = f"Heutiges Soll: {daily_target_cards} neue Karten + {due_reviews} Wiederholungen ({total_daily_cards_needed} gesamt). Exakt im Plan für den 19.01.2027!"

    return {
        "target_date": curr_date_str,
        "is_rest_day": is_rest_day,
        "is_vacation_day": is_vacation_day,
        "is_pre_trip_freeze": is_pre_trip_freeze,
        "vacation_status": vacation_status,
        "rest_day_reason": rest_day_reason,
        "next_exam": next_exam,
        "all_exams": formatted_exams,
        "calendar_days_to_exam": calendar_days_to_exam,
        "learning_days_remaining": learning_days_remaining,
        "total_semester_learning_days": total_semester_learning_days,
        "revision_buffer_days": revision_buffer_days,
        "revision_start_date": revision_start_date.isoformat(),
        "total_curriculum_cards": total_curriculum_cards,
        "total_cards_completed": total_cards_completed,
        "remaining_curriculum_cards": remaining_curriculum_cards,
        "daily_target_cards": daily_target_cards,
        "due_reviews_today": due_reviews,
        "raw_due_reviews_today": raw_due_reviews,
        "triage_rep_target": triage_rep_target,
        "rep_budget_applied": rep_budget_applied,
        "total_daily_cards_needed": total_daily_cards_needed,
        "weakness_summary": weakness_summary,
        "cards_completed_today": cards_completed_today,
        "cards_remaining_today": cards_remaining_today,
        "completion_percentage_today": completion_percentage_today,
        "overall_progress_percentage": overall_progress_percentage,
        "exam_readiness_score": exam_readiness_score,
        "pacing_scenarios": {
            "7_days_week": pace_7d,
            "6_days_week": pace_6d,
            "5_days_week": pace_5d,
        },
        "base_daily_quota": base_daily_quota,
        "cumulative_backlog": cumulative_backlog,
        "backlog_spread_per_day": backlog_spread_per_day,
        "backlog_explanation": backlog_explanation,
        "elapsed_learning_days": elapsed_learning_days,
        "cards_completed_prior": cards_completed_prior,
        "expected_cards_prior": expected_cards_prior,
        "advice": advice,
    }


def log_progress(
    cards_completed: int,
    minutes_spent: int = 0,
    target_date: Optional[date] = None,
    source: str = "manual",
    notes: Optional[str] = None,
    user_id: str = "student",
) -> Dict[str, Any]:
    """Record completed cards for a day and return updated pacing summary."""
    curr_date = target_date if target_date is not None else date.today()
    save_daily_progress(
        target_date=curr_date,
        cards_completed=cards_completed,
        minutes_spent=minutes_spent,
        source=source,
        notes=notes,
        user_id=user_id,
    )
    return calculate_exam_pacing(target_date=curr_date, user_id=user_id)


def toggle_joker_day(date_str: str, user_id: str = "student") -> Dict[str, Any]:
    """Toggle a specific calendar date as a spontaneous rest/joker day."""
    cfg = get_pacing_config(user_id=user_id)
    jokers = set(cfg.get("joker_dates", []))
    if date_str in jokers:
        jokers.remove(date_str)
    else:
        jokers.add(date_str)
    
    save_pacing_config(joker_dates=sorted(list(jokers)), user_id=user_id)
    try:
        t_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        t_date = date.today()
    return calculate_exam_pacing(target_date=t_date, user_id=user_id)


def update_pacing_preferences(
    free_weekdays: Optional[List[int]] = None,
    joker_dates: Optional[List[str]] = None,
    revision_buffer_days: Optional[int] = None,
    total_curriculum_cards: Optional[int] = None,
    user_id: str = "student",
) -> Dict[str, Any]:
    """Update general pacing preferences (e.g. change free day from Sunday to Saturday)."""
    save_pacing_config(
        free_weekdays=free_weekdays,
        joker_dates=joker_dates,
        revision_buffer_days=revision_buffer_days,
        total_curriculum_cards=total_curriculum_cards,
        user_id=user_id,
    )
    return calculate_exam_pacing(user_id=user_id)
