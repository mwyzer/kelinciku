"""KPI keberhasilan bisnis (BRD §6) dihitung dari audit_log, e-sign, dispatch Teams, IoT, dan FEFO."""
import datetime
import statistics
from typing import Any, Dict, List, Optional

from app.db.connection import get_db

WIB = datetime.timezone(datetime.timedelta(hours=7), "WIB")
MANAGER_ROLES = ("head_sales", "brand_manager", "head_marketing", "head_finance", "warehouse_lead")
DISPATCH_DEADLINE = datetime.time(7, 15)


def now_wib() -> datetime.datetime:
    return datetime.datetime.now(WIB)


def _parse(ts: Optional[str]) -> Optional[datetime.datetime]:
    if not ts:
        return None
    raw = str(ts).strip()
    if raw.endswith(" WIB"):
        raw = raw[:-4]  # format modul IoT: "YYYY-MM-DD HH:MM:SS WIB"
    try:
        dt = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00").replace(" ", "T", 1))
    except ValueError:
        return None
    # Timestamp tanpa zona di modul lama dianggap WIB.
    return dt if dt.tzinfo else dt.replace(tzinfo=WIB)


def ensure_tables() -> None:
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS agent_dispatch_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        recipient_email TEXT NOT NULL,
        trigger TEXT NOT NULL,          -- SCHEDULED atau MANUAL
        scheduled_for TEXT,
        sent_at TEXT NOT NULL,
        status TEXT NOT NULL,
        error TEXT
    );
    """)
    conn.commit()
    conn.close()


def log_dispatch(recipient_email: str, trigger: str, status: str,
                 scheduled_for: Optional[str] = None, error: Optional[str] = None) -> None:
    ensure_tables()
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO agent_dispatch_log (recipient_email, trigger, scheduled_for, sent_at, status, error) VALUES (?, ?, ?, ?, ?, ?)",
        (recipient_email, trigger, scheduled_for, now_wib().isoformat(), status, error),
    )
    conn.commit()
    conn.close()


def _query(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]
    except Exception:
        return []  # tabel modul belum dibuat
    finally:
        conn.close()


def _metric(name: str, value: Optional[float], target: float, unit: str, lower_is_better: bool,
            sample: int, source: str) -> Dict[str, Any]:
    met = None if value is None else (value <= target if lower_is_better else value >= target)
    return {"name": name, "value": None if value is None else round(value, 2), "target": target,
            "unit": unit, "lower_is_better": lower_is_better, "met": met,
            "sample_size": sample, "source": source}


def adoption(as_of: datetime.datetime) -> Dict[str, Any]:
    """≥80% manajer login minimal 3 hari berbeda dalam 7 hari terakhir."""
    managers = {r["email"] for r in _query(
        f"SELECT email FROM user_scope WHERE role IN ({','.join('?' * len(MANAGER_ROLES))})", MANAGER_ROLES)}
    since = (as_of - datetime.timedelta(days=7)).astimezone(datetime.timezone.utc).isoformat()
    rows = _query("SELECT actor_email, ts FROM audit_log WHERE path = '/api/v1/auth/login' AND status_code = 200 AND ts >= ?",
                  (since,))
    days: Dict[str, set] = {}
    for r in rows:
        dt = _parse(r["ts"])
        if dt and r["actor_email"] in managers:
            days.setdefault(r["actor_email"], set()).add(dt.astimezone(WIB).date())
    active = sum(1 for d in days.values() if len(d) >= 3)
    value = (active / len(managers) * 100) if managers else None
    return _metric("Adopsi manajer (login ≥3 hari/minggu)", value, 80, "%", False, len(managers), "audit_log")


def approval_time(since: datetime.datetime) -> Dict[str, Any]:
    rows = _query("SELECT created_at, completed_at FROM esign_documents WHERE status = 'COMPLETED' AND completed_at IS NOT NULL")
    hours = []
    for r in rows:
        c, d = _parse(r["created_at"]), _parse(r["completed_at"])
        if c and d and d >= since:
            hours.append((d - c).total_seconds() / 3600)
    value = statistics.median(hours) if hours else None
    return _metric("Median waktu approval e-sign", value, 4, "jam", True, len(hours), "esign_documents")


def dispatch_on_time(since: datetime.datetime) -> Dict[str, Any]:
    ensure_tables()
    rows = _query("SELECT sent_at, status FROM agent_dispatch_log WHERE trigger = 'SCHEDULED'")
    total = ok = 0
    for r in rows:
        dt = _parse(r["sent_at"])
        if not dt or dt < since:
            continue
        total += 1
        if r["status"] in ("DELIVERED_TO_WEBHOOK", "QUEUED_FOR_DELIVERY") and dt.astimezone(WIB).time() <= DISPATCH_DEADLINE:
            ok += 1
    value = (ok / total * 100) if total else None
    return _metric("Insight Teams terkirim sebelum 07.15 WIB", value, 95, "%", False, total, "agent_dispatch_log")


def iot_notify_latency(since: datetime.datetime) -> Dict[str, Any]:
    """BR-06: notifikasi gangguan mesin diterima < 2 menit (alert dibuat -> terkirim ke Teams)."""
    rows = _query("SELECT triggered_at, notified_teams_at FROM iot_alerts WHERE notified_teams_at IS NOT NULL")
    minutes = []
    for r in rows:
        t, n = _parse(r["triggered_at"]), _parse(r["notified_teams_at"])
        if t and n and t >= since:
            minutes.append((n - t).total_seconds() / 60)
    value = statistics.median(minutes) if minutes else None
    m = _metric("Median latensi notifikasi alert mesin ke Teams", value, 2, "menit", True, len(minutes), "iot_alerts.notified_teams_at")
    return m


def iot_ack_time(since: datetime.datetime) -> Dict[str, Any]:
    rows = _query("SELECT triggered_at, acknowledged_at FROM iot_alerts WHERE acknowledged_at IS NOT NULL")
    minutes = []
    for r in rows:
        t, a = _parse(r["triggered_at"]), _parse(r["acknowledged_at"])
        if t and a and t >= since:
            minutes.append((a - t).total_seconds() / 60)
    value = statistics.median(minutes) if minutes else None
    return _metric("Median waktu acknowledge alert mesin", value, 10, "menit", True, len(minutes), "iot_alerts")


def fefo_usage(since: datetime.datetime) -> Dict[str, Any]:
    rows = _query("SELECT reserved_at, qty_carton FROM fefo_reservation")
    picks = [r for r in rows if (_parse(r["reserved_at"]) or since) >= since]
    m = _metric("Picking via reservasi FEFO", float(len(picks)), 1, "transaksi", False, len(picks), "fefo_reservation")
    m["qty_carton"] = sum(int(r["qty_carton"]) for r in picks)
    return m


def summary(days: int = 30) -> Dict[str, Any]:
    as_of = now_wib()
    since = as_of - datetime.timedelta(days=days)
    metrics = [adoption(as_of), approval_time(since), dispatch_on_time(since), iot_notify_latency(since), iot_ack_time(since), fefo_usage(since)]
    return {"as_of": as_of.isoformat(), "window_days": days, "metrics": metrics}
