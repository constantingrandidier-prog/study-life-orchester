"""Centralized & Universal Semester Configuration for StudyLife Orchestrator.

Single source of truth for:
- Persistent, user-editable Semester Profile (Root Anki Deck, Semester Start, Exam Dates, Ignored Keywords)
- Multi-day Vacation / Absence Blocks (e.g., Budapest 29.12.2026 – 03.01.2027) with Pre-Trip Shield & Re-Entry Autopilot
- Automatic 3-Phase Semester Autopilot (Semester-Aufbau -> Pre-Trip/Vacation/Re-Entry -> Prüfungs-Endspurt 'Bombenfest')
- Generic Anki Deck Hierarchy Discovery & Parsing so ANY new semester works on Day 1 without code changes.
"""

import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

# Default Semester & Exam Timeline Constants (preserved for 100% backward compatibility)
SEMESTER_START_DATE = date(2026, 9, 14)
SEMESTER_START_TS = int(datetime(2026, 9, 14, 0, 0, 0).timestamp() * 1000)
TARGET_EXAM_DATE = date(2027, 1, 19)
SECONDARY_EXAM_DATE = date(2027, 1, 21)
DEFAULT_REVISION_BUFFER_DAYS = 14
DEFAULT_DAILY_REP_BUDGET = 350

SEMESTER_PROFILE_SNAPSHOT_PATH = Path(__file__).resolve().parent.parent / "data" / "cached_semester_profile.json"

DEFAULT_VACATION_BLOCKS: List[Dict[str, str]] = [
    {
        "id": "budapest_2026",
        "name": "Budapest",
        "start_date": "2026-12-29",
        "end_date": "2027-01-03",
    }
]

DEFAULT_IGNORED_KEYWORDS: List[str] = ["mündlich", "muendlich", "wenger", "sommer"]

# Lecturers excluded from Anki repetition triage & due counts in default 3rd semester
IGNORED_DOZENTEN: Set[str] = {"wenger", "sommer"}

# Specific Anki deck path substrings that identify ignored professor decks in raw SQL/strings
IGNORED_DECK_PATH_PATTERNS: Tuple[str, ...] = (
    "atmung_physiologie_wenger",
    "::sommer",
    ":: sommer",
    "\x1fsommer",
    "4 sommer",
    "/ sommer",
    "wenger ::",
)


def _default_profile_dict(user_id: str = "student") -> Dict[str, Any]:
    return {
        "user_id": user_id,
        "semester_label": "3. Semester (2. SJ HS 2026)",
        "root_deck_prefix": "2. SJ - 1",
        "semester_start_date": "2026-09-14",
        "primary_exam_date": "2027-01-19",
        "primary_exam_name": "Modulprüfung 1",
        "secondary_exam_date": "2027-01-21",
        "secondary_exam_name": "Modulprüfung 2",
        "ignored_keywords": list(DEFAULT_IGNORED_KEYWORDS),
        "vacation_blocks": [dict(b) for b in DEFAULT_VACATION_BLOCKS] if user_id == "student" else [],
        "deck_cap_per_day": 45,
        "zone_b_min_share_pct": 35,
    }


def _parse_iso_date(val: Optional[str], fallback: Optional[date] = None) -> Optional[date]:
    if not val:
        return fallback
    try:
        return datetime.strptime(str(val).strip()[:10], "%Y-%m-%d").date()
    except Exception:
        return fallback


def _normalize_vacation_blocks(raw_blocks: Any) -> List[Dict[str, str]]:
    if isinstance(raw_blocks, str):
        try:
            raw_blocks = json.loads(raw_blocks)
        except Exception:
            raw_blocks = []
    if not isinstance(raw_blocks, list):
        return []
    cleaned: List[Dict[str, str]] = []
    for idx, item in enumerate(raw_blocks):
        if not isinstance(item, dict):
            continue
        s_dt = _parse_iso_date(item.get("start_date"))
        e_dt = _parse_iso_date(item.get("end_date"))
        if not s_dt or not e_dt:
            continue
        if e_dt < s_dt:
            s_dt, e_dt = e_dt, s_dt
        name = str(item.get("name") or "Abwesenheit").strip() or "Abwesenheit"
        bid = str(item.get("id") or f"vac_{s_dt.isoformat()}_{idx}").strip()
        cleaned.append({
            "id": bid,
            "name": name,
            "start_date": s_dt.isoformat(),
            "end_date": e_dt.isoformat(),
        })
    cleaned.sort(key=lambda b: b["start_date"])
    return cleaned


def _normalize_ignored_keywords(raw_kw: Any) -> List[str]:
    if isinstance(raw_kw, str):
        txt = raw_kw.strip()
        if txt.startswith("["):
            try:
                raw_kw = json.loads(txt)
            except Exception:
                raw_kw = [x.strip() for x in txt.split(",")]
        else:
            raw_kw = [x.strip() for x in txt.split(",")]
    if not isinstance(raw_kw, (list, tuple, set)):
        return []
    out: List[str] = []
    for k in raw_kw:
        s = str(k or "").strip().lower()
        if s and s not in out:
            out.append(s)
    return out


def get_active_semester_profile(user_id: str = "student") -> Dict[str, Any]:
    """
    Loads the active Semester Profile from SQLite (with cloud JSON snapshot fallback).
    Guarantees a normalized dictionary with `vacation_blocks` and `ignored_keywords`.
    """
    base = _default_profile_dict(user_id=user_id)
    loaded_from_db = False
    try:
        from app.db.database import get_db_connection
        with get_db_connection() as conn:
            cur = conn.cursor()
            row = cur.execute(
                "SELECT * FROM semester_profile WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if row:
                d = dict(row)
                base["semester_label"] = str(d.get("semester_label") or base["semester_label"]).strip()
                base["root_deck_prefix"] = str(d.get("root_deck_prefix") or base["root_deck_prefix"]).strip()
                base["semester_start_date"] = str(d.get("semester_start_date") or base["semester_start_date"]).strip()
                base["primary_exam_date"] = str(d.get("primary_exam_date") or base["primary_exam_date"]).strip()
                base["primary_exam_name"] = str(d.get("primary_exam_name") or base["primary_exam_name"]).strip()
                sec_dt = d.get("secondary_exam_date")
                base["secondary_exam_date"] = str(sec_dt).strip() if sec_dt else ""
                base["secondary_exam_name"] = str(d.get("secondary_exam_name") or "").strip()
                if d.get("ignored_keywords_json") is not None:
                    base["ignored_keywords"] = _normalize_ignored_keywords(d.get("ignored_keywords_json"))
                if d.get("vacation_blocks_json") is not None:
                    base["vacation_blocks"] = _normalize_vacation_blocks(d.get("vacation_blocks_json"))
                base["deck_cap_per_day"] = max(0, int(d.get("deck_cap_per_day", 45) or 0))
                base["zone_b_min_share_pct"] = max(0, min(80, int(d.get("zone_b_min_share_pct", 35) or 0)))
                loaded_from_db = True
    except Exception:
        pass

    # Cloud snapshot fallback for the main 'student' profile if DB table wasn't populated or on stateless container
    if user_id == "student" and (not loaded_from_db or os.environ.get("APPDATA") is None) and SEMESTER_PROFILE_SNAPSHOT_PATH.exists():
        try:
            snap = json.loads(SEMESTER_PROFILE_SNAPSHOT_PATH.read_text(encoding="utf-8"))
            if isinstance(snap, dict) and snap.get("root_deck_prefix"):
                # Prefer snapshot on cloud unless DB was explicitly updated more recently
                if not loaded_from_db:
                    base.update({
                        "semester_label": str(snap.get("semester_label") or base["semester_label"]),
                        "root_deck_prefix": str(snap.get("root_deck_prefix") or base["root_deck_prefix"]),
                        "semester_start_date": str(snap.get("semester_start_date") or base["semester_start_date"]),
                        "primary_exam_date": str(snap.get("primary_exam_date") or base["primary_exam_date"]),
                        "primary_exam_name": str(snap.get("primary_exam_name") or base["primary_exam_name"]),
                        "secondary_exam_date": str(snap.get("secondary_exam_date") or ""),
                        "secondary_exam_name": str(snap.get("secondary_exam_name") or ""),
                        "ignored_keywords": _normalize_ignored_keywords(snap.get("ignored_keywords", base["ignored_keywords"])),
                        "vacation_blocks": _normalize_vacation_blocks(snap.get("vacation_blocks", base["vacation_blocks"])),
                        "deck_cap_per_day": max(0, int(snap.get("deck_cap_per_day", 45) or 0)),
                        "zone_b_min_share_pct": max(0, min(80, int(snap.get("zone_b_min_share_pct", 35) or 0))),
                    })
        except Exception:
            pass

    return base


def save_active_semester_profile(payload: Dict[str, Any], user_id: str = "student") -> Dict[str, Any]:
    """
    Persists updated Semester Profile to SQLite, syncs `exams` table if exam dates changed,
    and writes `cached_semester_profile.json` for cloud deployment parity.
    """
    curr = get_active_semester_profile(user_id=user_id)

    sem_label = str(payload.get("semester_label", curr["semester_label"]) or curr["semester_label"]).strip()
    root_prefix = str(payload.get("root_deck_prefix", curr["root_deck_prefix"]) or curr["root_deck_prefix"]).strip()
    sem_start = (_parse_iso_date(payload.get("semester_start_date"), _parse_iso_date(curr["semester_start_date"], SEMESTER_START_DATE)) or SEMESTER_START_DATE).isoformat()
    prim_exam = (_parse_iso_date(payload.get("primary_exam_date"), _parse_iso_date(curr["primary_exam_date"], TARGET_EXAM_DATE)) or TARGET_EXAM_DATE).isoformat()
    prim_name = str(payload.get("primary_exam_name", curr["primary_exam_name"]) or "Modulprüfung 1").strip()

    raw_sec = payload.get("secondary_exam_date", curr.get("secondary_exam_date", ""))
    sec_parsed = _parse_iso_date(raw_sec) if raw_sec else None
    sec_exam = sec_parsed.isoformat() if sec_parsed else ""
    sec_name = str(payload.get("secondary_exam_name", curr.get("secondary_exam_name", "Modulprüfung 2")) or "").strip()

    ignored_kw = (
        _normalize_ignored_keywords(payload["ignored_keywords"])
        if "ignored_keywords" in payload
        else curr["ignored_keywords"]
    )
    vac_blocks = (
        _normalize_vacation_blocks(payload["vacation_blocks"])
        if "vacation_blocks" in payload
        else curr["vacation_blocks"]
    )
    deck_cap = max(0, int(payload.get("deck_cap_per_day", curr.get("deck_cap_per_day", 45)) or 0))
    zone_b_pct = max(0, min(80, int(payload.get("zone_b_min_share_pct", curr.get("zone_b_min_share_pct", 35)) or 0)))

    from app.db.database import get_db_connection
    with get_db_connection() as conn:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS semester_profile (
                user_id TEXT PRIMARY KEY NOT NULL DEFAULT 'student',
                semester_label TEXT NOT NULL,
                root_deck_prefix TEXT NOT NULL,
                semester_start_date TEXT NOT NULL,
                primary_exam_date TEXT NOT NULL,
                primary_exam_name TEXT NOT NULL DEFAULT 'Modulprüfung 1',
                secondary_exam_date TEXT DEFAULT '',
                secondary_exam_name TEXT DEFAULT '',
                ignored_keywords_json TEXT NOT NULL DEFAULT '[]',
                vacation_blocks_json TEXT NOT NULL DEFAULT '[]',
                deck_cap_per_day INTEGER NOT NULL DEFAULT 45,
                zone_b_min_share_pct INTEGER NOT NULL DEFAULT 35,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        cur.execute("""
            INSERT INTO semester_profile (
                user_id, semester_label, root_deck_prefix, semester_start_date,
                primary_exam_date, primary_exam_name, secondary_exam_date, secondary_exam_name,
                ignored_keywords_json, vacation_blocks_json, deck_cap_per_day, zone_b_min_share_pct, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id) DO UPDATE SET
                semester_label = excluded.semester_label,
                root_deck_prefix = excluded.root_deck_prefix,
                semester_start_date = excluded.semester_start_date,
                primary_exam_date = excluded.primary_exam_date,
                primary_exam_name = excluded.primary_exam_name,
                secondary_exam_date = excluded.secondary_exam_date,
                secondary_exam_name = excluded.secondary_exam_name,
                ignored_keywords_json = excluded.ignored_keywords_json,
                vacation_blocks_json = excluded.vacation_blocks_json,
                deck_cap_per_day = excluded.deck_cap_per_day,
                zone_b_min_share_pct = excluded.zone_b_min_share_pct,
                updated_at = CURRENT_TIMESTAMP;
        """, (
            user_id, sem_label, root_prefix, sem_start,
            prim_exam, prim_name, sec_exam, sec_name,
            json.dumps(ignored_kw, ensure_ascii=False),
            json.dumps(vac_blocks, ensure_ascii=False),
            deck_cap, zone_b_pct,
        ))

        # Keep `exams` table synchronized with primary & secondary exam dates
        cur.execute("DELETE FROM exams WHERE user_id = ?", (user_id,))
        cur.execute(
            "INSERT INTO exams (user_id, subject_name, exam_date, target_cards, notes) VALUES (?, ?, ?, 8729, ?)",
            (user_id, prim_name or "Prüfung 1", prim_exam, sem_label),
        )
        if sec_exam:
            cur.execute(
                "INSERT INTO exams (user_id, subject_name, exam_date, target_cards, notes) VALUES (?, ?, ?, 8729, ?)",
                (user_id, sec_name or "Prüfung 2", sec_exam, sem_label),
            )

    updated = get_active_semester_profile(user_id=user_id)
    if user_id == "student":
        try:
            SEMESTER_PROFILE_SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
            SEMESTER_PROFILE_SNAPSHOT_PATH.write_text(
                json.dumps(updated, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    return updated


def expand_vacation_dates(profile: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """Returns `{ 'YYYY-MM-DD': 'Vacation Name' }` for every calendar day inside configured vacation blocks."""
    prof = profile if isinstance(profile, dict) else get_active_semester_profile()
    out: Dict[str, str] = {}
    for blk in prof.get("vacation_blocks") or []:
        s_dt = _parse_iso_date(blk.get("start_date"))
        e_dt = _parse_iso_date(blk.get("end_date"))
        if not s_dt or not e_dt or e_dt < s_dt:
            continue
        # Cap accidental multi-year typo ranges at 90 days
        max_end = min(e_dt, s_dt + timedelta(days=90))
        cur = s_dt
        name = str(blk.get("name") or "Abwesenheit")
        while cur <= max_end:
            out[cur.isoformat()] = name
            cur += timedelta(days=1)
    return out


def get_vacation_phase_status(ref_date: Optional[date] = None, profile: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Evaluates whether `ref_date` falls into:
      - `in_trip`: inside a configured vacation block (0 cards planned)
      - `pre_trip`: 1–2 days before a vacation block of >=2 days (0 new cards + stabilize young cards across trip!)
      - `re_entry`: 1–2 days after returning from a vacation block of >=3 days (gentle Deck-Cap re-entry)
      - `upcoming`: a vacation block starts within the next 14 days (informational)
      - `none`: no active/imminent vacation block
    """
    d = ref_date or date.today()
    prof = profile if isinstance(profile, dict) else get_active_semester_profile()
    blocks = _normalize_vacation_blocks(prof.get("vacation_blocks") or [])

    for blk in blocks:
        s_dt = _parse_iso_date(blk["start_date"])
        e_dt = _parse_iso_date(blk["end_date"])
        if not s_dt or not e_dt:
            continue
        trip_len = (e_dt - s_dt).days + 1
        return_dt = e_dt + timedelta(days=1)
        if s_dt <= d <= e_dt:
            days_left = (e_dt - d).days + 1
            return {
                "mode": "in_trip",
                "is_vacation_day": True,
                "recommend_zero_new_cards": True,
                "trip_name": blk["name"],
                "start_date": s_dt.isoformat(),
                "end_date": e_dt.isoformat(),
                "return_date": return_dt.isoformat(),
                "trip_days": trip_len,
                "days_until_return": days_left,
                "headline": f"✈️ {blk['name']} ({s_dt.strftime('%d.%m.')}–{e_dt.strftime('%d.%m.')}): Lernfreie Pause!",
                "advice": f"Geniesse {blk['name']}! Alle Tage bis {e_dt.strftime('%d.%m.')} sind mit 0 Karten eingeplant – Weiterstart am {return_dt.strftime('%d.%m.')}.",
            }
        days_before = (s_dt - d).days
        if 1 <= days_before <= 2 and trip_len >= 2:
            days_to_return = (return_dt - d).days
            return {
                "mode": "pre_trip",
                "is_vacation_day": False,
                "recommend_zero_new_cards": True,
                "trip_name": blk["name"],
                "start_date": s_dt.isoformat(),
                "end_date": e_dt.isoformat(),
                "return_date": return_dt.isoformat(),
                "trip_days": trip_len,
                "days_until_start": days_before,
                "days_until_return": days_to_return,
                "headline": f"🛡️ Pre-{blk['name']}-Schutz ({days_before}d vor Abreise am {s_dt.strftime('%d.%m.')})",
                "advice": (
                    f"Wichtig vor {trip_len} freien Tagen in {blk['name']}: Heute 0 neue Karten lernen (frische 1d-Karten würden bis "
                    f"{return_dt.strftime('%d.%m.')} auf ~25% Recall abstürzen)! Stattdessen A1/A2-Karten auf stabile >{trip_len + 2}d-Intervalle festigen."
                ),
            }
        days_after = (d - e_dt).days
        if 1 <= days_after <= 2 and trip_len >= 3:
            return {
                "mode": "re_entry",
                "is_vacation_day": False,
                "recommend_zero_new_cards": False,
                "trip_name": blk["name"],
                "start_date": s_dt.isoformat(),
                "end_date": e_dt.isoformat(),
                "return_date": return_dt.isoformat(),
                "trip_days": trip_len,
                "days_since_return": days_after,
                "days_until_return": 0,
                "headline": f"🛬 Re-Entry nach {blk['name']} (Tag {days_after}/2)",
                "advice": (
                    f"Willkommen zurück aus {blk['name']}! Triage baut den Fälligkeits-Stau jetzt geordnet mit Deck-Cap ab "
                    f"(gefährdetste Karten mit niedrigstem Recall zuerst)."
                ),
            }

    # Check if an upcoming trip is within the next 14 days
    for blk in blocks:
        s_dt = _parse_iso_date(blk["start_date"])
        e_dt = _parse_iso_date(blk["end_date"])
        if s_dt and e_dt and 3 <= (s_dt - d).days <= 14:
            days_before = (s_dt - d).days
            trip_len = (e_dt - s_dt).days + 1
            pre_shield_dt = s_dt - timedelta(days=2)
            return {
                "mode": "upcoming",
                "is_vacation_day": False,
                "recommend_zero_new_cards": False,
                "trip_name": blk["name"],
                "start_date": s_dt.isoformat(),
                "end_date": e_dt.isoformat(),
                "return_date": (e_dt + timedelta(days=1)).isoformat(),
                "trip_days": trip_len,
                "days_until_start": days_before,
                "days_until_return": (e_dt + timedelta(days=1) - d).days,
                "headline": f"✈️ {blk['name']} ({s_dt.strftime('%d.%m.')}–{e_dt.strftime('%d.%m.')}) fest eingeplant",
                "advice": (
                    f"{trip_len} freie Tage sind im 14-Tage-Radar & Pacing berücksichtigt. "
                    f"Ab {pre_shield_dt.strftime('%d.%m.')} schaltet der Pre-Trip-Schutz automatisch auf 0 neue Karten & Stabilisierung."
                ),
            }

    return {
        "mode": "none",
        "is_vacation_day": False,
        "recommend_zero_new_cards": False,
        "trip_name": None,
        "days_until_return": 0,
        "headline": None,
        "advice": None,
    }


def get_autopilot_semester_phase(ref_date: Optional[date] = None, profile: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Determines the active Triage 4.0 Autopilot phase automatically from calendar + exam dates + vacations:
      1. `vacation_in_trip`
      2. `pre_trip_shield`
      3. `post_trip_reentry`
      4. `exam_bombenfest` (<= 28 days before next exam)
      5. `semester_aufbau` (> 28 days before next exam — clean Day-1 mode for every new semester!)
    """
    d = ref_date or date.today()
    prof = profile if isinstance(profile, dict) else get_active_semester_profile()
    vac = get_vacation_phase_status(ref_date=d, profile=prof)

    p_dt = _parse_iso_date(prof.get("primary_exam_date"), TARGET_EXAM_DATE)
    s_dt = _parse_iso_date(prof.get("secondary_exam_date"))
    upcoming_exams = []
    if p_dt and (p_dt - d).days >= 0:
        upcoming_exams.append((p_dt, prof.get("primary_exam_name") or "Prüfung 1"))
    if s_dt and (s_dt - d).days >= 0:
        upcoming_exams.append((s_dt, prof.get("secondary_exam_name") or "Prüfung 2"))
    upcoming_exams.sort(key=lambda x: x[0])

    next_exam_dt = upcoming_exams[0][0] if upcoming_exams else p_dt
    next_exam_name = upcoming_exams[0][1] if upcoming_exams else (prof.get("primary_exam_name") or "Prüfung")
    days_to_exam = (next_exam_dt - d).days if next_exam_dt else 999

    if vac["mode"] == "in_trip":
        phase_id = "vacation_in_trip"
        badge = f"✈️ Urlaub: {vac['trip_name']}"
        recommended_r = 0.80
        recommended_sort = "Aufsteigende Abrufwahrscheinlichkeit (FSRS)"
        summary = vac["advice"]
    elif vac["mode"] == "pre_trip":
        phase_id = "pre_trip_shield"
        badge = f"🛡️ Pre-{vac['trip_name']}-Schutz (0 Neue!)"
        recommended_r = 0.85
        recommended_sort = "Aufsteigende Abrufwahrscheinlichkeit (FSRS)"
        summary = vac["advice"]
    elif vac["mode"] == "re_entry":
        phase_id = "post_trip_reentry"
        badge = f"🛬 Re-Entry nach {vac['trip_name']}"
        recommended_r = 0.80
        recommended_sort = "Aufsteigende Abrufwahrscheinlichkeit (FSRS)"
        summary = vac["advice"]
    elif 0 <= days_to_exam <= 28:
        phase_id = "exam_bombenfest"
        badge = f"🔥 Bombenfest-Endspurt ({days_to_exam}d bis {next_exam_name})"
        recommended_r = 0.85
        recommended_sort = "Aufsteigende Abrufwahrscheinlichkeit (FSRS)"
        summary = (
            f"Prüfungs-Endspurt ({days_to_exam} Tage bis {next_exam_name}): Priorisiert gezielt Karten mit Prüfungstag-Recall <85%, "
            f"schützt High-Yield-Themen vor Verdrängung (Deck-Cap aktiv) + Leech-Knacker & Abend-Anker."
        )
    else:
        phase_id = "semester_aufbau"
        badge = "🌱 Semester-Aufbau (Rückstau-Prävention)"
        recommended_r = 0.85
        recommended_sort = "Aufsteigende Abrufwahrscheinlichkeit (FSRS)"
        summary = (
            "Kontinuierlicher Semester-Modus: Schützt A1 Vortag + A2 Jung ≤5d + FSRS R<85%, "
            "damit das 6–14-Tage-Loch und grosse Rückstaus gar nicht erst entstehen."
        )

    return {
        "phase_id": phase_id,
        "phase_badge": badge,
        "days_to_next_exam": days_to_exam,
        "next_exam_date": next_exam_dt.isoformat() if next_exam_dt else None,
        "next_exam_name": next_exam_name,
        "primary_exam_date": p_dt.isoformat() if p_dt else None,
        "primary_exam_name": prof.get("primary_exam_name") or "Modulprüfung 1",
        "secondary_exam_date": s_dt.isoformat() if s_dt else None,
        "secondary_exam_name": prof.get("secondary_exam_name") or "Modulprüfung 2",
        "recommended_r_threshold": recommended_r,
        "recommended_anki_sort": recommended_sort,
        "summary": summary,
        "vacation": vac,
    }


def discover_anki_root_decks(col_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """
    Scans Anki's `decks` table (read-only) to list top-level and 2nd-level root deck candidates
    so the student can switch to a new semester root deck in 1 click without typing paths.
    """
    try:
        from app.services.anki_desktop_sync import find_local_anki_collection
        from app.db.anki_db import open_anki_db_readonly, NORM_CARDS_SQL

        target = Path(col_path) if col_path else find_local_anki_collection()
        if not target or not target.exists():
            return []

        with open_anki_db_readonly(target) as conn:
            cur = conn.cursor()
            raw_decks = cur.execute("SELECT id, name, kind FROM decks").fetchall()
            counts = dict(
                cur.execute(f"SELECT did, COUNT(*) FROM {NORM_CARDS_SQL} WHERE queue != -1 GROUP BY did").fetchall()
            )

        agg: Dict[str, int] = {}
        for did, name, kind in raw_decks:
            if isinstance(kind, (bytes, bytearray)) and len(kind) > 0 and kind[0] == 0x12:
                continue  # Skip filtered decks
            parts = [p.strip() for p in (name.split("\x1f") if "\x1f" in name else name.split("::")) if p.strip()]
            if not parts or parts[0].lower() in ("standard", "default"):
                continue
            cnt = int(counts.get(did, 0) or 0)
            # Register depth-1 and depth-2 prefixes as selectable semester roots
            p1 = parts[0]
            agg[p1] = agg.get(p1, 0) + cnt
            if len(parts) >= 2:
                p2 = f"{parts[0]}::{parts[1]}"
                agg[p2] = agg.get(p2, 0) + cnt
                # Also offer standalone 2nd-level name if unique/clear (like '2. SJ - 1' inside 'Vorklinik::2. SJ - 1')
                if any(tag in parts[1].lower() for tag in ("sj", "sem", "hs", "fs", "jahr", "modul", "klinik")):
                    agg[parts[1]] = agg.get(parts[1], 0) + cnt

        items = [
            {"prefix": k, "card_count": v}
            for k, v in agg.items()
            if v >= 20
        ]
        items.sort(key=lambda x: (-x["card_count"], x["prefix"]))
        return items[:25]
    except Exception:
        return []


def is_ignored_dozent(prof_name: Optional[str], extra_keywords: Optional[Iterable[str]] = None) -> bool:
    """Return True if the normalized lecturer name matches active ignored keywords."""
    if not prof_name:
        return False
    low = str(prof_name).strip().lower()
    kw_set = set(IGNORED_DOZENTEN) if extra_keywords is None else {str(k).lower() for k in extra_keywords if k}
    if low in kw_set:
        return True
    return any(ig in low for ig in kw_set if ig not in ("mündlich", "muendlich"))


def is_ignored_deck_name(raw_or_clean_deck_name: Optional[str], profile: Optional[Dict[str, Any]] = None) -> bool:
    """
    Return True if an Anki deck name belongs to an ignored keyword/professor.
    Carefully preserves TB Blut/Immunsystem :: Schneider :: ... / Wenger subdecks in 3rd semester.
    """
    if not raw_or_clean_deck_name:
        return False
    low = str(raw_or_clean_deck_name).lower()
    if "schneider" in low:
        return False
    if any(pat in low for pat in IGNORED_DECK_PATH_PATTERNS):
        return True
    if profile and isinstance(profile.get("ignored_keywords"), list):
        for kw in profile["ignored_keywords"]:
            kw_low = str(kw).strip().lower()
            if not kw_low:
                continue
            if kw_low in ("wenger", "sommer"):
                continue  # Handled safely above without hitting Schneider's '/ Wenger' lecture title
            if kw_low in low:
                return True
    return False


def is_ignored_topic_entry(entry: Dict[str, Any]) -> bool:
    """Return True if a topic/professor dictionary entry belongs to an ignored lecturer."""
    if not isinstance(entry, dict):
        return False
    doz = str(entry.get("dozent", "")).strip().lower()
    dname = str(entry.get("deck_name", "")).strip().lower()
    if is_ignored_dozent(doz):
        return True
    if "› wenger" in dname or "› sommer" in dname:
        return True
    if is_ignored_deck_name(dname):
        return True
    return False


def build_anki_deck_clause(
    real_prefixes: Iterable[str],
    tb_clean: str,
    prof_clean: str,
    root_prefix: str = "2. SJ",
) -> str:
    """
    Builds a 100% accurate Anki search deck clause combining the exact Anki deck path prefixes
    (which always match in Anki, even when TB or professor names have special chars like '/', '&', '+')
    and a wildcard fallback.
    """
    clauses: List[str] = []
    for pfx in sorted(set(p for p in (real_prefixes or []) if p)):
        clauses.append(f'deck:"{pfx}*"')
    root_short = (root_prefix or "2. SJ").split("::")[-1].split("-")[0].strip() or "2. SJ"
    fallback = f'deck:"*{root_short}*{tb_clean}*{prof_clean}*"'
    if fallback not in clauses:
        clauses.append(fallback)
    if len(clauses) == 1:
        return clauses[0]
    return f"({' or '.join(clauses)})"
