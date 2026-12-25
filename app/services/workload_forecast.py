import os
import json
import sqlite3
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
from app.services.anki_desktop_sync import find_local_anki_collection, clean_deck_name
from app.services.semester_config import get_active_semester_profile, expand_vacation_dates
from app.db.repository import get_db_connection

WORKLOAD_FORECAST_SNAPSHOT_PATH = Path(__file__).resolve().parent.parent / "data" / "cached_workload_forecast.json"

def _apply_forecast_budget_rollover(result: Dict[str, Any], daily_budget: Optional[int] = 350):
    days_list = result.get("days", [])
    if not days_list:
        return result
    vac_map = expand_vacation_dates(get_active_semester_profile())
    budget = int(daily_budget) if (daily_budget is not None and int(daily_budget) > 0) else 350
    carryover = 0
    cleared_day_idx = None
    cleared_date_str = None
    vac_names_in_window: List[str] = []

    for idx, d in enumerate(days_list):
        d_iso = str(d.get("date") or "")
        vac_name = vac_map.get(d_iso)
        d["is_vacation"] = bool(vac_name)
        d["vacation_name"] = vac_name
        if vac_name and vac_name not in vac_names_in_window:
            vac_names_in_window.append(vac_name)

        native = d.get("native_due", d.get("total_due", 0))
        d["native_due"] = native
        pool = native + carryover
        eff_day_budget = 0 if vac_name else budget
        planned = min(pool, eff_day_budget)
        d["carryover_in"] = carryover
        d["planned_due"] = planned
        carryover = max(0, pool - planned)
        d["carryover_out"] = carryover
        if idx > 0 and (not vac_name) and carryover == 0 and cleared_day_idx is None:
            cleared_day_idx = idx
            cleared_date_str = d.get("formatted_date")

    result["daily_budget"] = budget
    result["vacation_names_in_window"] = vac_names_in_window
    result["backlog_cleared_in_days"] = cleared_day_idx
    result["backlog_cleared_date"] = cleared_date_str
    today_native = days_list[0].get("native_due", 0)
    today_vac = days_list[0].get("vacation_name")
    vac_note = f" (inkl. ✈️ {', '.join(vac_names_in_window)} mit 0 Karten/Tag eingerechnet)" if vac_names_in_window else ""
    if today_vac:
        result["smoothing_advice"] = (
            f"✈️ Urlaubs-Modus ({today_vac}): Heute 0 Karten geplant! Fällige Karten verschieben sich automatisch bis nach deiner Rückkehr."
        )
    elif today_native > budget:
        pct = round((budget / max(1, today_native)) * 100.0, 1)
        deferred = today_native - budget
        if cleared_date_str:
            result["smoothing_advice"] = (
                f"⚖️ Automatische Verteilung ({budget} Karten/Tag{vac_note}): Heute machst du {budget} von {today_native} Karten ({pct}%). "
                f"Die restlichen {deferred} Karten verschieben sich automatisch – am {cleared_date_str} ist der gesamte Stau auf 0 abgebaut!"
            )
        else:
            result["smoothing_advice"] = (
                f"⚖️ Automatische Verteilung ({budget} Karten/Tag{vac_note}): Heute machst du {budget} von {today_native} Karten ({pct}%). "
                f"Die restlichen {deferred} Karten werden gleichmäßig auf die Folgetage verschoben."
            )
    elif vac_names_in_window:
        result["smoothing_advice"] = f"✈️ {', '.join(vac_names_in_window)} ist als lernfreie Pause im 14-Tage-Radar berücksichtigt."
    return result


def get_workload_forecast(col_path=None, days_ahead: int = 14, daily_budget: Optional[int] = 350) -> Dict[str, Any]:
    """
    Computes a 14-day forward-looking workload forecast from Anki's review queue.
    Identifies workload spikes and simulates automatic carryover distribution based on daily_budget.
    """
    target_path = Path(col_path) if col_path else find_local_anki_collection()
    now = datetime.now()
    today = date.today()

    is_cloud = (os.environ.get("APPDATA") is None)
    if is_cloud or not target_path or not target_path.exists():
        cached = get_cached_workload_forecast()
        if cached:
            cached_dates = {d.get("date") for d in cached.get("days", []) if isinstance(d, dict)}
            if today.isoformat() in cached_dates or (today + timedelta(days=1)).isoformat() in cached_dates:
                if "native_due" in (cached.get("days", [{}])[0] if cached.get("days") else {}):
                    _apply_forecast_budget_rollover(cached, daily_budget if daily_budget is not None else 350)
                return cached
            if not target_path or not target_path.exists():
                if "native_due" in (cached.get("days", [{}])[0] if cached.get("days") else {}):
                    _apply_forecast_budget_rollover(cached, daily_budget if daily_budget is not None else 350)
                return cached
        if not target_path or not target_path.exists():
            return {
                "connected": False,
                "days_ahead": days_ahead,
                "days": [],
                "max_day_cards": 0,
                "average_daily_due": 0.0,
                "has_spike": False,
                "spike_days": [],
                "smoothing_advice": "Keine Anki-Datenbank für Prognose gefunden.",
            }

    from app.db.anki_db import open_anki_db_readonly, NORM_CARDS_SQL
    with open_anki_db_readonly(target_path) as conn:
        cur = conn.cursor()
        crt = cur.execute("SELECT crt FROM col").fetchone()[0]
        curr_day = int((now.timestamp() - crt) // 86400)
        end_day = curr_day + days_ahead

        from app.services.anki_backlog_triage import parse_curriculum_deck
        decks = {}
        valid_curr_dids = set()
        for did, dname in cur.execute("SELECT id, name FROM decks").fetchall():
            decks[did] = clean_deck_name(dname)
            tb, prof = parse_curriculum_deck(dname)
            if tb and prof:
                valid_curr_dids.add(did)

        # Fetch daily due sums and deck breakdown for the next N days.
        # Group any overdue cards (due <= curr_day) and active learning cards (queue=1) into today's bucket.
        sql_due = f"""
        SELECT CASE WHEN c.due <= ? THEN ? ELSE c.due END as effective_due,
               c.did,
               COUNT(*) as card_count
        FROM {NORM_CARDS_SQL} c
        WHERE ((c.queue = 2 AND c.due <= ?) OR c.queue = 1 OR (c.queue = 3 AND c.due <= ?)) AND c.queue != -1
        GROUP BY effective_due, c.did
        ORDER BY effective_due ASC, card_count DESC
        """
        raw_rows = cur.execute(sql_due, (curr_day, curr_day, end_day, end_day)).fetchall()
        if valid_curr_dids:
            rows = [r for r in raw_rows if r[1] in valid_curr_dids]
        else:
            rows = raw_rows

    day_data: Dict[int, Dict[str, Any]] = {}
    for offset in range(days_ahead + 1):
        target_due = curr_day + offset
        d_date = today + timedelta(days=offset)
        day_name = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"][d_date.weekday()]
        day_data[target_due] = {
            "due_index": target_due,
            "day_offset": offset,
            "date": d_date.isoformat(),
            "formatted_date": f"{day_name} {d_date.strftime('%d.%m')}",
            "day_name": day_name,
            "total_due": 0,
            "native_due": 0,
            "planned_due": 0,
            "carryover_in": 0,
            "carryover_out": 0,
            "deck_breakdown": [],
            "workload_level": "low",
            "level_color": "#3fb950",
            "is_spike": False,
        }

    for due_val, did, count in rows:
        if due_val in day_data:
            day_data[due_val]["total_due"] += count
            day_data[due_val]["native_due"] += count
            dname = decks.get(did, f"Deck {did}")
            day_data[due_val]["deck_breakdown"].append({
                "deck_name": dname,
                "count": count
            })

    days_list = list(day_data.values())
    total_cards = sum(d["total_due"] for d in days_list)
    avg_cards = round(total_cards / len(days_list), 1) if days_list else 0.0
    max_cards = max((d["total_due"] for d in days_list), default=0)

    spike_days = []
    for d in days_list:
        cnt = d["total_due"]
        if cnt >= 350:
            d["workload_level"] = "extreme"
            d["level_color"] = "#f85149"
            d["is_spike"] = True
            spike_days.append(d["formatted_date"])
        elif cnt >= 200:
            d["workload_level"] = "high"
            d["level_color"] = "#d29922"
            d["is_spike"] = True
            spike_days.append(d["formatted_date"])
        elif cnt >= 80:
            d["workload_level"] = "moderate"
            d["level_color"] = "#58a6ff"
        else:
            d["workload_level"] = "low"
            d["level_color"] = "#3fb950"

    has_spike = len(spike_days) > 0
    if has_spike:
        smoothing_advice = f"⚠️ Belastungsspitzen erkannt an: {', '.join(spike_days[:3])}. Ziehe an schwächeren Tagen vorab jeweils 20–30 Wiederholungen vor."
    elif avg_cards > 150:
        smoothing_advice = "Stetig hohes Lernpensum. Plane tägliche Morgen-Sessions (30–45 Min.) fest ein."
    else:
        smoothing_advice = "Sehr stabiler, gleichmäßiger Workload für die nächsten 14 Tage."

    result = {
        "connected": True,
        "timestamp": now.isoformat(),
        "days_ahead": days_ahead,
        "days": days_list,
        "total_due_14d": total_cards,
        "max_day_cards": max_cards,
        "average_daily_due": avg_cards,
        "has_spike": has_spike,
        "spike_days": spike_days,
        "smoothing_advice": smoothing_advice,
    }

    _apply_forecast_budget_rollover(result, daily_budget=daily_budget)

    cache_workload_forecast(result)
    return result

def cache_workload_forecast(data: Dict[str, Any]):
    try:
        json_str = json.dumps(data, ensure_ascii=False)
        # 1. Database table cache
        try:
            with get_db_connection() as conn:
                cur = conn.cursor()
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS anki_workload_forecast_cache (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        data_json TEXT NOT NULL,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                """)
                cur.execute("""
                    INSERT INTO anki_workload_forecast_cache (id, data_json, updated_at)
                    VALUES (1, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(id) DO UPDATE SET
                        data_json = excluded.data_json,
                        updated_at = CURRENT_TIMESTAMP;
                """, (json_str,))
        except Exception:
            pass

        # 2. File-system snapshot (deployed to Render)
        try:
            WORKLOAD_FORECAST_SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
            WORKLOAD_FORECAST_SNAPSHOT_PATH.write_text(json_str, encoding="utf-8")
        except Exception:
            pass
    except Exception:
        pass

def get_cached_workload_forecast() -> Optional[Dict[str, Any]]:
    # 1. Check DB first
    try:
        with get_db_connection() as conn:
            cur = conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS anki_workload_forecast_cache (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    data_json TEXT NOT NULL,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            row = cur.execute("SELECT data_json FROM anki_workload_forecast_cache WHERE id = 1").fetchone()
            if row and row[0]:
                data = json.loads(row[0])
                today_iso = date.today().isoformat()
                cached_dates = {d.get("date") for d in data.get("days", []) if isinstance(d, dict)}
                if today_iso in cached_dates or (date.today() + timedelta(days=1)).isoformat() in cached_dates:
                    return data
    except Exception:
        pass

    # 2. Fall back to bundled JSON snapshot file
    try:
        if WORKLOAD_FORECAST_SNAPSHOT_PATH.exists():
            content = WORKLOAD_FORECAST_SNAPSHOT_PATH.read_text(encoding="utf-8")
            if content.strip():
                return json.loads(content)
    except Exception:
        pass

    return None
