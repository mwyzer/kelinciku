"""Pengerasan API: Idempotency-Key, header keamanan, dan rate limit login.

- Idempotency: request POST/PUT/PATCH/DELETE dengan header `Idempotency-Key` disimpan
  per (aktor, method, path, key). Retry dengan key + body yang sama mengembalikan respons
  tersimpan tanpa mengeksekusi ulang; key sama dengan body berbeda -> 422.
- Header keamanan standar (nosniff, frame deny, referrer, HSTS bila HTTPS).
- Rate limit login per IP+email (in-memory, cukup untuk single worker).
"""
import collections
import hashlib
import json
import threading
import time
from typing import Deque, Dict, Optional, Tuple

from fastapi import HTTPException, Request
from fastapi.responses import Response

from app.db.connection import get_db

IDEMPOTENT_METHODS = ("POST", "PUT", "PATCH", "DELETE")
IDEMPOTENCY_TTL_SECONDS = 24 * 3600
_SKIP_PREFIXES = ("/api/v1/auth/login", "/api/v1/iot/telemetry/ingest")


def init_idempotency_table() -> None:
    conn = get_db()
    conn.execute("""
    CREATE TABLE IF NOT EXISTS idempotency_keys (
        scope_hash TEXT PRIMARY KEY,
        request_hash TEXT NOT NULL,
        status_code INTEGER,
        response_body TEXT,
        content_type TEXT,
        created_at REAL NOT NULL
    )""")
    conn.commit()
    conn.close()


def _scope_hash(actor: str, method: str, path: str, key: str) -> str:
    return hashlib.sha256(f"{actor}|{method}|{path}|{key}".encode()).hexdigest()


def _lookup(scope: str) -> Optional[dict]:
    conn = get_db()
    row = conn.execute("SELECT * FROM idempotency_keys WHERE scope_hash = ?", (scope,)).fetchone()
    conn.close()
    return dict(row) if row else None


def _claim(scope: str, req_hash: str) -> bool:
    """Klaim key secara atomik (status_code NULL = sedang diproses)."""
    conn = get_db()
    try:
        conn.execute("DELETE FROM idempotency_keys WHERE created_at < ?", (time.time() - IDEMPOTENCY_TTL_SECONDS,))
        conn.execute("INSERT INTO idempotency_keys (scope_hash, request_hash, created_at) VALUES (?, ?, ?)",
                     (scope, req_hash, time.time()))
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        conn.close()


def _finish(scope: str, status: int, body: bytes, ctype: str) -> None:
    conn = get_db()
    if status >= 500:  # gagal server: lepas key agar klien boleh retry
        conn.execute("DELETE FROM idempotency_keys WHERE scope_hash = ?", (scope,))
    else:
        conn.execute("UPDATE idempotency_keys SET status_code = ?, response_body = ?, content_type = ? WHERE scope_hash = ?",
                     (status, body.decode("utf-8", "replace"), ctype, scope))
    conn.commit()
    conn.close()


def _json_error(status: int, detail: str) -> Response:
    return Response(json.dumps({"detail": detail}), status_code=status, media_type="application/json")


async def idempotency_middleware(request: Request, call_next):
    key = request.headers.get("idempotency-key")
    path = request.url.path
    if not key or request.method not in IDEMPOTENT_METHODS or not path.startswith("/api/v1") or path.startswith(_SKIP_PREFIXES):
        return await call_next(request)
    if len(key) > 128:
        return _json_error(400, "Idempotency-Key maksimal 128 karakter.")

    from app.security import _email_from_authorization  # hindari import siklik
    actor = _email_from_authorization(request.headers.get("authorization")) or "anonymous"
    body = await request.body()
    req_hash = hashlib.sha256(body).hexdigest()
    scope = _scope_hash(actor, request.method, path, key)

    if not _claim(scope, req_hash):
        prev = _lookup(scope)
        if not prev:
            return _json_error(409, "Idempotency-Key bentrok, silakan coba lagi.")
        if prev["request_hash"] != req_hash:
            return _json_error(422, "Idempotency-Key sudah dipakai untuk request dengan isi berbeda.")
        if prev["status_code"] is None:
            return _json_error(409, "Request dengan Idempotency-Key ini masih diproses.")
        resp = Response(prev["response_body"] or "", status_code=prev["status_code"],
                        media_type=prev["content_type"] or "application/json")
        resp.headers["Idempotent-Replayed"] = "true"
        return resp

    try:
        response = await call_next(request)
    except Exception:
        _finish(scope, 500, b"", "")
        raise
    chunks = [c async for c in response.body_iterator]
    raw = b"".join(c if isinstance(c, bytes) else c.encode() for c in chunks)
    _finish(scope, response.status_code, raw, response.headers.get("content-type", "application/json"))
    headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
    return Response(raw, status_code=response.status_code, headers=headers)


async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "no-referrer")
    h.setdefault("Permissions-Policy", "camera=(self), geolocation=(self), microphone=()")
    if request.url.path.startswith("/api/"):
        h.setdefault("Cache-Control", "no-store")
    if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
        h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


class LoginRateLimiter:
    """Maksimal `limit` percobaan gagal per (ip, email) dalam `window` detik."""

    def __init__(self, limit: int = 5, window: int = 900):
        self.limit, self.window = limit, window
        self._fails: Dict[Tuple[str, str], Deque[float]] = collections.defaultdict(collections.deque)
        self._lock = threading.Lock()

    def _prune(self, q: Deque[float], now: float) -> None:
        while q and q[0] < now - self.window:
            q.popleft()

    def check(self, ip: Optional[str], email: str) -> None:
        now = time.time()
        with self._lock:
            q = self._fails[(ip or "-", email)]
            self._prune(q, now)
            if len(q) >= self.limit:
                retry = int(q[0] + self.window - now) + 1
                raise HTTPException(status_code=429, detail=f"Terlalu banyak percobaan login. Coba lagi dalam {retry} detik.",
                                    headers={"Retry-After": str(retry)})

    def fail(self, ip: Optional[str], email: str) -> None:
        with self._lock:
            self._fails[(ip or "-", email)].append(time.time())

    def reset(self, ip: Optional[str], email: str) -> None:
        with self._lock:
            self._fails.pop((ip or "-", email), None)


login_limiter = LoginRateLimiter()
