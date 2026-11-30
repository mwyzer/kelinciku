"""Autentikasi token, otorisasi per peran, dan audit log append-only (US-10, US-31).

Token = base64url(payload JSON).base64url(HMAC-SHA256). Ini pengganti sementara sampai SSO
Microsoft Entra ID terpasang; get_current_user tinggal diganti validasi token Entra.
"""
import base64
import datetime
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Callable, Dict, Optional

from fastapi import Depends, Header, HTTPException, Request

from app.services import dwh_service

_SECRET = os.getenv("AUTH_TOKEN_SECRET") or ""
if not _SECRET:
    # Tanpa secret tetap jalan untuk dev, tapi token hilang setiap restart.
    _SECRET = secrets.token_hex(32)
    print("[auth] AUTH_TOKEN_SECRET belum diset; memakai secret acak sementara.")
TOKEN_TTL_SECONDS = int(float(os.getenv("AUTH_TOKEN_TTL_HOURS", "12")) * 3600)
ESIGN_LINK_TTL_SECONDS = 7 * 24 * 3600

# Grup peran sesuai user_scope.role. admin selalu lolos.
ADMIN = "admin"
SALES_ROLES = ("head_sales", "brand_manager", "salesman")
WAREHOUSE_ROLES = ("warehouse_lead",)
HOD_ROLES = ("head_sales", "head_marketing", "head_finance", "warehouse_lead")


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sign(data: str) -> str:
    return _b64e(hmac.new(_SECRET.encode(), data.encode(), hashlib.sha256).digest())


def sign_payload(payload: Dict[str, Any], ttl_seconds: int) -> str:
    body = dict(payload, exp=int(time.time()) + ttl_seconds)
    data = _b64e(json.dumps(body, separators=(",", ":"), sort_keys=True).encode())
    return f"{data}.{_sign(data)}"


def verify_payload(token: str) -> Optional[Dict[str, Any]]:
    try:
        data, sig = token.split(".", 1)
        if not hmac.compare_digest(sig, _sign(data)):
            return None
        body = json.loads(_b64d(data))
        if int(body.get("exp", 0)) < time.time():
            return None
        return body
    except Exception:
        return None


def issue_token(email: str) -> str:
    return sign_payload({"sub": email, "typ": "session"}, TOKEN_TTL_SECONDS)


def esign_action_sig(doc_id: str, email: str, action: str) -> str:
    return sign_payload({"doc": doc_id, "sub": email, "act": action.upper(), "typ": "esign"},
                        ESIGN_LINK_TTL_SECONDS)


def verify_esign_action(sig: str, doc_id: str, email: str, action: str) -> bool:
    body = verify_payload(sig or "")
    return bool(body and body.get("typ") == "esign" and body.get("doc") == doc_id
                and body.get("sub") == email and body.get("act") == action.upper())


def _email_from_authorization(authorization: Optional[str]) -> Optional[str]:
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    body = verify_payload(authorization[7:].strip())
    if not body or body.get("typ") != "session":
        return None
    return body.get("sub")


def get_current_user(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    if not authorization:
        raise HTTPException(status_code=401, detail="Login diperlukan (Authorization: Bearer <token>).")
    email = _email_from_authorization(authorization)
    if not email:
        raise HTTPException(status_code=401, detail="Token tidak valid atau kedaluwarsa. Silakan login ulang.")
    user = dwh_service.get_user_scope(email)
    if not user:
        raise HTTPException(status_code=403, detail=f"User {email} tidak terdaftar di user_scope.")
    return user


def require_roles(*roles: str) -> Callable[..., Dict[str, Any]]:
    allowed = set(roles) | {ADMIN}

    def _dep(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
        if user.get("role") not in allowed:
            raise HTTPException(status_code=403, detail=f"Peran '{user.get('role')}' tidak berwenang untuk aksi ini.")
        return user

    return _dep


def require_device_key(x_device_key: Optional[str] = Header(None, alias="X-Device-Key")) -> None:
    expected = os.getenv("IOT_INGEST_KEY", "")
    if not expected:
        raise HTTPException(status_code=503, detail="IOT_INGEST_KEY belum diset di server.")
    if not x_device_key or not hmac.compare_digest(x_device_key.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="X-Device-Key tidak valid.")


# --- AUDIT LOG (append-only) ---
def init_audit_log() -> None:
    conn = dwh_service.get_db()
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        actor_email TEXT NOT NULL,
        method TEXT NOT NULL,
        path TEXT NOT NULL,
        status_code INTEGER NOT NULL,
        ip_address TEXT,
        duration_ms INTEGER
    );
    """)
    if type(conn).__name__ != "PostgresConnectionWrapper":
        cur.execute("""CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
                       BEGIN SELECT RAISE(ABORT, 'audit_log bersifat append-only'); END;""")
        cur.execute("""CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
                       BEGIN SELECT RAISE(ABORT, 'audit_log bersifat append-only'); END;""")
    conn.commit()
    conn.close()


def write_audit(actor: str, method: str, path: str, status: int, ip: Optional[str], duration_ms: int) -> None:
    try:
        conn = dwh_service.get_db()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO audit_log (ts, actor_email, method, path, status_code, ip_address, duration_ms) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (datetime.datetime.now(datetime.timezone.utc).isoformat(), actor, method, path, status, ip, duration_ms),
        )
        conn.commit()
        conn.close()
    except Exception as ex:
        print(f"[audit] gagal menulis audit log: {ex}")


async def audit_middleware(request: Request, call_next):
    """Catat semua request yang mengubah data (non-GET) di /api/v1."""
    started = time.time()
    response = await call_next(request)
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/v1"):
        actor = _email_from_authorization(request.headers.get("authorization")) or "anonymous"
        if request.url.path.startswith(("/api/v1/iot/telemetry/ingest", "/api/v1/auth/login")):
            return response  # telemetri bervolume tinggi; login sudah dicatat oleh endpoint dengan email
        write_audit(actor, request.method, request.url.path, response.status_code,
                    request.client.host if request.client else None, int((time.time() - started) * 1000))
    return response
