"""Modul HR (EP-06): cuti dengan saldo otomatis, presensi GPS + foto dengan geofence, rekap bulanan.

FR-HR-02: pengajuan & approval cuti, saldo dipotong saat disetujui, pengajuan ditolak bila melebihi
          sisa saldo (dihitung termasuk pengajuan yang masih PENDING).
FR-HR-03 / AC-HR-01: check-in/out ditolak bila di luar radius lokasi kerja (default 100 m).
FR-HR-04: rekap absensi bulanan + export CSV.
"""
import base64
import binascii
import datetime
import hashlib
import os
import pathlib
from typing import Any, Dict, List, Optional

from app.db.connection import get_db
from app.services.sales_route_service import calculate_haversine_distance

WIB = datetime.timezone(datetime.timedelta(hours=7), "WIB")
DEFAULT_RADIUS_M = 100
MAX_PHOTO_BYTES = 2 * 1024 * 1024
LEAVE_TYPES = {"ANNUAL": 12, "SICK": None, "UNPAID": None}  # None = tanpa batas saldo
PHOTO_DIR = pathlib.Path(os.getenv("HR_PHOTO_DIR", str(pathlib.Path(__file__).resolve().parents[2] / "data" / "attendance_photos")))

SEED_LOCATIONS = [
    ("LOC-PATI-HO", "Kantor Pusat & Pabrik Pati", -6.7559, 111.0380, DEFAULT_RADIUS_M),
    ("LOC-BDG-DEPO", "Depo Bandung", -6.9147, 107.6098, DEFAULT_RADIUS_M),
    ("LOC-SBY-DEPO", "Depo Surabaya", -7.2575, 112.7521, DEFAULT_RADIUS_M),
    ("LOC-JKT-DEPO", "Depo Jakarta", -6.2088, 106.8456, DEFAULT_RADIUS_M),
]


class HrError(ValueError):
    """Kesalahan validasi bisnis HR (dipetakan ke HTTP 400)."""


def _now() -> datetime.datetime:
    return datetime.datetime.now(WIB)


def init_hr_tables() -> None:
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS hr_work_locations (
        location_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        latitude REAL NOT NULL,
        longitude REAL NOT NULL,
        radius_m INTEGER NOT NULL DEFAULT 100,
        is_active INTEGER NOT NULL DEFAULT 1
    );
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS hr_leave_balances (
        email TEXT NOT NULL,
        year INTEGER NOT NULL,
        leave_type TEXT NOT NULL,
        entitled_days REAL NOT NULL,
        used_days REAL NOT NULL DEFAULT 0,
        PRIMARY KEY (email, year, leave_type)
    );
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS hr_leave_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT NOT NULL,
        leave_type TEXT NOT NULL,
        start_date TEXT NOT NULL,
        end_date TEXT NOT NULL,
        days REAL NOT NULL,
        reason TEXT,
        status TEXT NOT NULL,           -- PENDING, APPROVED, REJECTED, CANCELLED
        approver_email TEXT,
        decision_note TEXT,
        created_at TEXT NOT NULL,
        decided_at TEXT
    );
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS hr_attendance (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT NOT NULL,
        work_date TEXT NOT NULL,
        location_id TEXT NOT NULL,
        check_in_at TEXT NOT NULL,
        check_in_lat REAL NOT NULL,
        check_in_lng REAL NOT NULL,
        check_in_distance_m REAL NOT NULL,
        check_in_photo_sha256 TEXT NOT NULL,
        check_out_at TEXT,
        check_out_lat REAL,
        check_out_lng REAL,
        check_out_distance_m REAL,
        check_out_photo_sha256 TEXT,
        UNIQUE (email, work_date)
    );
    """)
    cur.execute("SELECT COUNT(*) AS c FROM hr_work_locations")
    if cur.fetchone()["c"] == 0:
        cur.executemany(
            "INSERT INTO hr_work_locations (location_id, name, latitude, longitude, radius_m) VALUES (?, ?, ?, ?, ?)",
            SEED_LOCATIONS,
        )
    conn.commit()
    conn.close()


# --- LOKASI KERJA ---
def list_locations() -> List[Dict[str, Any]]:
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM hr_work_locations WHERE is_active = 1 ORDER BY name")
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def upsert_location(payload: Dict[str, Any]) -> Dict[str, Any]:
    try:
        loc = (str(payload["location_id"]), str(payload["name"]), float(payload["latitude"]),
               float(payload["longitude"]), int(payload.get("radius_m", DEFAULT_RADIUS_M)))
    except (KeyError, TypeError, ValueError):
        raise HrError("location_id, name, latitude, longitude wajib diisi dengan benar.")
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM hr_work_locations WHERE location_id = ?", (loc[0],))
    cur.execute("INSERT INTO hr_work_locations (location_id, name, latitude, longitude, radius_m) VALUES (?, ?, ?, ?, ?)", loc)
    conn.commit()
    conn.close()
    return {"location_id": loc[0], "name": loc[1], "latitude": loc[2], "longitude": loc[3], "radius_m": loc[4]}


def nearest_location(lat: float, lng: float) -> Optional[Dict[str, Any]]:
    best = None
    for loc in list_locations():
        d = calculate_haversine_distance(lat, lng, loc["latitude"], loc["longitude"])
        if best is None or d < best["distance_m"]:
            best = {**loc, "distance_m": round(d, 1)}
    return best


# --- CUTI ---
def working_days(start: datetime.date, end: datetime.date) -> int:
    days = 0
    d = start
    while d <= end:
        if d.weekday() < 5:
            days += 1
        d += datetime.timedelta(days=1)
    return days


def _ensure_balance(cur, email: str, year: int, leave_type: str) -> Optional[Dict[str, Any]]:
    entitled = LEAVE_TYPES.get(leave_type)
    if entitled is None:
        return None
    cur.execute("SELECT * FROM hr_leave_balances WHERE email = ? AND year = ? AND leave_type = ?", (email, year, leave_type))
    row = cur.fetchone()
    if not row:
        cur.execute("INSERT INTO hr_leave_balances (email, year, leave_type, entitled_days) VALUES (?, ?, ?, ?)",
                    (email, year, leave_type, entitled))
        cur.execute("SELECT * FROM hr_leave_balances WHERE email = ? AND year = ? AND leave_type = ?", (email, year, leave_type))
        row = cur.fetchone()
    return dict(row)


def _pending_days(cur, email: str, year: int, leave_type: str, exclude_id: Optional[int] = None) -> float:
    cur.execute(
        "SELECT COALESCE(SUM(days), 0) AS d FROM hr_leave_requests WHERE email = ? AND leave_type = ? "
        "AND status = 'PENDING' AND substr(start_date, 1, 4) = ? AND id != ?",
        (email, leave_type, str(year), exclude_id or -1),
    )
    return float(cur.fetchone()["d"])


def get_balance(email: str, year: Optional[int] = None) -> Dict[str, Any]:
    year = year or _now().year
    conn = get_db()
    cur = conn.cursor()
    out = []
    for lt, entitled in LEAVE_TYPES.items():
        if entitled is None:
            continue
        b = _ensure_balance(cur, email, year, lt)
        pending = _pending_days(cur, email, year, lt)
        out.append({"leave_type": lt, "entitled_days": b["entitled_days"], "used_days": b["used_days"],
                    "pending_days": pending, "remaining_days": b["entitled_days"] - b["used_days"] - pending})
    conn.commit()
    conn.close()
    return {"email": email, "year": year, "balances": out}


def submit_leave(email: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    leave_type = str(payload.get("leave_type", "ANNUAL")).upper()
    if leave_type not in LEAVE_TYPES:
        raise HrError(f"Jenis cuti tidak dikenal: {leave_type}.")
    try:
        start = datetime.date.fromisoformat(str(payload["start_date"]))
        end = datetime.date.fromisoformat(str(payload["end_date"]))
    except (KeyError, ValueError):
        raise HrError("start_date dan end_date wajib berformat YYYY-MM-DD.")
    if end < start:
        raise HrError("end_date tidak boleh sebelum start_date.")
    if start.year != end.year:
        raise HrError("Pengajuan cuti lintas tahun harus dipisah per tahun.")
    days = working_days(start, end)
    if days == 0:
        raise HrError("Rentang tanggal tidak memuat hari kerja.")

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "SELECT id FROM hr_leave_requests WHERE email = ? AND status IN ('PENDING', 'APPROVED') "
        "AND start_date <= ? AND end_date >= ?",
        (email, end.isoformat(), start.isoformat()),
    )
    if cur.fetchone():
        conn.close()
        raise HrError("Sudah ada pengajuan cuti pada rentang tanggal tersebut.")
    bal = _ensure_balance(cur, email, start.year, leave_type)
    if bal is not None:
        remaining = bal["entitled_days"] - bal["used_days"] - _pending_days(cur, email, start.year, leave_type)
        if days > remaining:
            conn.commit()
            conn.close()
            raise HrError(f"Saldo cuti tidak cukup: butuh {days} hari, sisa {remaining:g} hari.")
    now = _now().isoformat(timespec="seconds")
    cur.execute(
        "INSERT INTO hr_leave_requests (email, leave_type, start_date, end_date, days, reason, status, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?)",
        (email, leave_type, start.isoformat(), end.isoformat(), days, payload.get("reason"), now),
    )
    cur.execute("SELECT * FROM hr_leave_requests WHERE email = ? AND created_at = ? ORDER BY id DESC", (email, now))
    row = dict(cur.fetchone())
    conn.commit()
    conn.close()
    return row


def list_leaves(email: Optional[str] = None, status: Optional[str] = None,
                exclude_email: Optional[str] = None) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM hr_leave_requests WHERE 1=1"
    params: List[Any] = []
    if email:
        sql += " AND email = ?"
        params.append(email)
    if exclude_email:
        sql += " AND email != ?"
        params.append(exclude_email)
    if status:
        sql += " AND status = ?"
        params.append(status.upper())
    conn = get_db()
    cur = conn.cursor()
    cur.execute(sql + " ORDER BY created_at DESC", params)
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def decide_leave(request_id: int, approver_email: str, approve: bool, note: Optional[str] = None) -> Dict[str, Any]:
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM hr_leave_requests WHERE id = ?", (request_id,))
    row = cur.fetchone()
    if not row:
        conn.close()
        raise HrError("Pengajuan cuti tidak ditemukan.")
    req = dict(row)
    if req["status"] != "PENDING":
        conn.close()
        raise HrError(f"Pengajuan sudah berstatus {req['status']}.")
    if req["email"] == approver_email:
        conn.close()
        raise HrError("Tidak dapat menyetujui pengajuan cuti sendiri.")
    status = "APPROVED" if approve else "REJECTED"
    if approve:
        year = int(req["start_date"][:4])
        bal = _ensure_balance(cur, req["email"], year, req["leave_type"])
        if bal is not None:
            if req["days"] > bal["entitled_days"] - bal["used_days"]:
                conn.close()
                raise HrError("Saldo cuti karyawan tidak lagi mencukupi.")
            cur.execute("UPDATE hr_leave_balances SET used_days = used_days + ? WHERE email = ? AND year = ? AND leave_type = ?",
                        (req["days"], req["email"], year, req["leave_type"]))
    now = _now().isoformat(timespec="seconds")
    cur.execute("UPDATE hr_leave_requests SET status = ?, approver_email = ?, decision_note = ?, decided_at = ? WHERE id = ?",
                (status, approver_email, note, now, request_id))
    conn.commit()
    conn.close()
    return {**req, "status": status, "approver_email": approver_email, "decision_note": note, "decided_at": now}


# --- PRESENSI ---
def _store_photo(photo_b64: Optional[str], email: str, kind: str) -> str:
    if not photo_b64:
        raise HrError("Foto wajib dilampirkan.")
    data = photo_b64.split(",", 1)[1] if photo_b64.startswith("data:") else photo_b64
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise HrError("Format foto tidak valid (harus base64).")
    if len(raw) > MAX_PHOTO_BYTES:
        raise HrError("Ukuran foto maksimal 2 MB.")
    if not (raw.startswith(b"\xff\xd8") or raw.startswith(b"\x89PNG") or raw[8:12] == b"WEBP"):
        raise HrError("Foto harus berformat JPEG, PNG, atau WEBP.")
    digest = hashlib.sha256(raw).hexdigest()
    PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() else "_" for c in email)
    (PHOTO_DIR / f"{_now().strftime('%Y%m%d%H%M%S')}_{safe}_{kind}_{digest[:12]}.img").write_bytes(raw)
    return digest


def _validate_position(payload: Dict[str, Any]) -> Dict[str, Any]:
    try:
        lat, lng = float(payload["latitude"]), float(payload["longitude"])
    except (KeyError, TypeError, ValueError):
        raise HrError("Koordinat GPS (latitude, longitude) wajib diisi.")
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise HrError("Koordinat GPS tidak valid.")
    loc = nearest_location(lat, lng)
    if not loc:
        raise HrError("Belum ada lokasi kerja terdaftar.")
    if loc["distance_m"] > loc["radius_m"]:
        raise HrError(f"Anda berada {loc['distance_m']:.0f} m dari {loc['name']} (batas {loc['radius_m']} m). "
                      "Presensi hanya bisa dilakukan di lokasi kerja.")
    return {"lat": lat, "lng": lng, "location": loc}


def check_in(email: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    pos = _validate_position(payload)
    now = _now()
    today = now.date().isoformat()
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id FROM hr_attendance WHERE email = ? AND work_date = ?", (email, today))
    if cur.fetchone():
        conn.close()
        raise HrError("Anda sudah check-in hari ini.")
    conn.close()
    digest = _store_photo(payload.get("photo_base64"), email, "in")
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO hr_attendance (email, work_date, location_id, check_in_at, check_in_lat, check_in_lng, "
        "check_in_distance_m, check_in_photo_sha256) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (email, today, pos["location"]["location_id"], now.isoformat(timespec="seconds"),
         pos["lat"], pos["lng"], pos["location"]["distance_m"], digest),
    )
    conn.commit()
    conn.close()
    return {"success": True, "work_date": today, "check_in_at": now.isoformat(timespec="seconds"),
            "location": pos["location"]["name"], "distance_m": pos["location"]["distance_m"], "photo_sha256": digest}


def check_out(email: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    pos = _validate_position(payload)
    now = _now()
    today = now.date().isoformat()
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM hr_attendance WHERE email = ? AND work_date = ?", (email, today))
    row = cur.fetchone()
    conn.close()
    if not row:
        raise HrError("Belum check-in hari ini.")
    if row["check_out_at"]:
        raise HrError("Anda sudah check-out hari ini.")
    digest = _store_photo(payload.get("photo_base64"), email, "out")
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "UPDATE hr_attendance SET check_out_at = ?, check_out_lat = ?, check_out_lng = ?, check_out_distance_m = ?, "
        "check_out_photo_sha256 = ? WHERE id = ?",
        (now.isoformat(timespec="seconds"), pos["lat"], pos["lng"], pos["location"]["distance_m"], digest, row["id"]),
    )
    conn.commit()
    conn.close()
    return {"success": True, "work_date": today, "check_out_at": now.isoformat(timespec="seconds"),
            "location": pos["location"]["name"], "distance_m": pos["location"]["distance_m"]}


def list_attendance(email: Optional[str] = None, month: Optional[str] = None) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM hr_attendance WHERE 1=1"
    params: List[Any] = []
    if email:
        sql += " AND email = ?"
        params.append(email)
    if month:
        sql += " AND substr(work_date, 1, 7) = ?"
        params.append(month)
    conn = get_db()
    cur = conn.cursor()
    cur.execute(sql + " ORDER BY work_date DESC, email", params)
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def _hours(r: Dict[str, Any]) -> float:
    if not r.get("check_out_at"):
        return 0.0
    a = datetime.datetime.fromisoformat(r["check_in_at"])
    b = datetime.datetime.fromisoformat(r["check_out_at"])
    return max((b - a).total_seconds() / 3600, 0.0)


def monthly_recap(month: str) -> List[Dict[str, Any]]:
    """FR-HR-04: rekap per karyawan untuk bulan YYYY-MM."""
    try:
        first = datetime.date.fromisoformat(f"{month}-01")
    except ValueError:
        raise HrError("month wajib berformat YYYY-MM.")
    nxt = (first.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
    last = nxt - datetime.timedelta(days=1)
    workdays = working_days(first, last)
    per: Dict[str, Dict[str, Any]] = {}
    for r in list_attendance(month=month):
        p = per.setdefault(r["email"], {"email": r["email"], "days_present": 0, "days_incomplete": 0, "total_hours": 0.0})
        p["days_present"] += 1
        if not r.get("check_out_at"):
            p["days_incomplete"] += 1
        p["total_hours"] += _hours(r)
    leave_days: Dict[str, float] = {}
    for lr in list_leaves(status="APPROVED"):
        s = max(datetime.date.fromisoformat(lr["start_date"]), first)
        e = min(datetime.date.fromisoformat(lr["end_date"]), last)
        if s <= e:
            leave_days[lr["email"]] = leave_days.get(lr["email"], 0) + working_days(s, e)
    out = []
    for email in sorted(set(per) | set(leave_days)):
        p = per.get(email, {"email": email, "days_present": 0, "days_incomplete": 0, "total_hours": 0.0})
        p["leave_days"] = leave_days.get(email, 0)
        p["working_days_in_month"] = workdays
        p["total_hours"] = round(p["total_hours"], 2)
        out.append(p)
    return out
