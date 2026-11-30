"""Test auth token, otorisasi per peran, audit log append-only, dan link e-sign bertanda tangan."""
import os
import sqlite3

import pytest

os.environ["AUTH_LOGIN_PASSWORD"] = "rahasia-test"
os.environ["AUTH_TOKEN_SECRET"] = "secret-test"
os.environ["IOT_INGEST_KEY"] = "device-key-test"
os.environ["IOT_MONITOR_ENABLED"] = "false"
for k in ("DB_TYPE", "DATABASE_URL", "POSTGRES_HOST"):
    os.environ.pop(k, None)

from fastapi.testclient import TestClient  # noqa: E402

from app.db import connection, seed  # noqa: E402


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    db = tmp_path_factory.mktemp("db") / "test.db"
    connection.DB_PATH = db
    seed.DB_PATH = db
    seed.init_db()
    from app.main import app
    from app.services import wms_service
    wms_service.init_enhanced_wms_tables()
    with TestClient(app) as c:
        yield c


def _login(client, email):
    r = client.post("/api/v1/auth/login", json={"email": email, "password": "rahasia-test"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_login_wrong_password(client):
    r = client.post("/api/v1/auth/login", json={"email": "admin@duakelinci.id", "password": "salah"})
    assert r.status_code == 401


def test_spoofed_header_rejected(client):
    r = client.get("/api/v1/auth/me", headers={"X-User-Email": "admin@duakelinci.id"})
    assert r.status_code == 401


def test_tampered_token_rejected(client):
    h = _login(client, "budi.santoso@duakelinci.id")
    h["Authorization"] = h["Authorization"][:-2] + "xx"
    assert client.get("/api/v1/auth/me", headers=h).status_code == 401


def test_token_identifies_user(client):
    r = client.get("/api/v1/auth/me", headers=_login(client, "budi.santoso@duakelinci.id"))
    assert r.status_code == 200 and r.json()["email"] == "budi.santoso@duakelinci.id"


def test_unauthenticated_endpoints_now_closed(client):
    assert client.get("/api/v1/master/products").status_code == 401
    assert client.get("/api/v1/wms/transactions").status_code == 401
    assert client.post("/api/v1/wms/qad/trigger-sync").status_code == 401


def test_role_enforced(client):
    salesman = _login(client, "budi.santoso@duakelinci.id")
    assert client.get("/api/v1/wms/transactions", headers=salesman).status_code == 403
    assert client.delete("/api/v1/master/products/X", headers=salesman).status_code == 403
    wh = _login(client, "bambang.warehouse@duakelinci.id")
    assert client.get("/api/v1/wms/transactions", headers=wh).status_code == 200


def test_iot_ingest_requires_device_key(client):
    assert client.post("/api/v1/iot/telemetry/ingest", json={}).status_code == 401


def test_esign_link_requires_valid_sig(client):
    r = client.get("/api/v1/esign/email-action",
                   params={"doc_id": "D1", "email": "a@b.c", "action": "APPROVE", "sig": "palsu"})
    assert r.status_code == 403
    from app.security import esign_action_sig, verify_esign_action
    sig = esign_action_sig("D1", "a@b.c", "APPROVE")
    assert verify_esign_action(sig, "D1", "a@b.c", "APPROVE")
    assert not verify_esign_action(sig, "D1", "a@b.c", "REJECT")


def test_audit_log_written_and_append_only(client):
    salesman = _login(client, "budi.santoso@duakelinci.id")
    client.delete("/api/v1/master/products/X", headers=salesman)
    conn = sqlite3.connect(str(connection.DB_PATH))
    row = conn.execute(
        "SELECT actor_email, status_code FROM audit_log WHERE path = '/api/v1/master/products/X' ORDER BY id DESC"
    ).fetchone()
    assert row == ("budi.santoso@duakelinci.id", 403)
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE audit_log SET actor_email = 'x'")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM audit_log")
    conn.close()


def test_login_recorded_with_email_and_kpi_role_check(client):
    client.post("/api/v1/auth/login", json={"email": "admin@duakelinci.id", "password": "salah"})
    head = _login(client, "head.sales@duakelinci.id")
    conn = sqlite3.connect(str(connection.DB_PATH))
    rows = conn.execute("SELECT actor_email, status_code FROM audit_log WHERE path = '/api/v1/auth/login'").fetchall()
    conn.close()
    assert ("admin@duakelinci.id", 401) in rows and ("head.sales@duakelinci.id", 200) in rows
    assert ("anonymous", 200) not in rows
    assert client.get("/api/v1/kpi/summary", headers=head).status_code == 200
    salesman = _login(client, "budi.santoso@duakelinci.id")
    assert client.get("/api/v1/kpi/summary", headers=salesman).status_code == 403


def test_hr_leave_approval_scoped_by_region(client):
    salesman = _login(client, "budi.santoso@duakelinci.id")  # REGION Jabodetabek
    r = client.post("/api/v1/hr/leave/requests", headers=salesman,
                    json={"leave_type": "ANNUAL", "start_date": "2027-01-04", "end_date": "2027-01-05"})
    assert r.status_code == 200, r.text
    req_id = r.json()["id"]
    assert client.get("/api/v1/hr/leave/pending", headers=salesman).status_code == 403
    jabar = _login(client, "hr.jabar@duakelinci.id")  # head_sales REGION Jawa Barat
    assert all(x["id"] != req_id for x in client.get("/api/v1/hr/leave/pending", headers=jabar).json())
    assert client.post(f"/api/v1/hr/leave/requests/{req_id}/decision", headers=jabar,
                       json={"decision": "APPROVE"}).status_code == 403
    jkt = _login(client, "hr.jabodetabek@duakelinci.id")
    d = client.post(f"/api/v1/hr/leave/requests/{req_id}/decision", headers=jkt, json={"decision": "APPROVE"})
    assert d.status_code == 200 and d.json()["status"] == "APPROVED"
    csv_resp = client.get("/api/v1/hr/attendance/recap", params={"month": "2027-01", "format": "csv"}, headers=jkt)
    assert csv_resp.status_code == 200 and "budi.santoso@duakelinci.id" in csv_resp.text


def test_hr_check_in_outside_geofence_returns_400(client):
    h = _login(client, "budi.santoso@duakelinci.id")
    r = client.post("/api/v1/hr/attendance/check-in", headers=h, json={"latitude": 0, "longitude": 0})
    assert r.status_code == 400 and "batas" in r.json()["detail"]
