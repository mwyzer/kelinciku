"""Test anti-IDOR (kunjungan sales), idempotency (Idempotency-Key, transfer stok), header keamanan, rate limit login."""
import os
import uuid

import pytest

os.environ["AUTH_LOGIN_PASSWORD"] = "rahasia-test"
os.environ["AUTH_TOKEN_SECRET"] = "secret-test"
os.environ["IOT_INGEST_KEY"] = "device-key-test"
os.environ["IOT_MONITOR_ENABLED"] = "false"
for k in ("DB_TYPE", "DATABASE_URL", "POSTGRES_HOST"):
    os.environ.pop(k, None)

from fastapi.testclient import TestClient  # noqa: E402

from app.db import connection, seed  # noqa: E402

BUDI, EKO, HEAD, WH = ("budi.santoso@duakelinci.id", "eko.prasetyo@duakelinci.id",
                       "head.sales@duakelinci.id", "bambang.warehouse@duakelinci.id")


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    db = tmp_path_factory.mktemp("db") / "idor.db"
    connection.DB_PATH = db
    seed.DB_PATH = db
    seed.init_db()
    from app.main import app
    from app.services import wms_service
    wms_service.init_enhanced_wms_tables()
    with TestClient(app) as c:
        yield c


def _h(client, email):
    r = client.post("/api/v1/auth/login", json={"email": email, "password": "rahasia-test"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _check_in(client, h, **extra):
    r = client.post("/api/v1/ops/visits/check-in", headers=h,
                    json={"outlet_id": "OUT-1", "outlet_name": "Toko A", "latitude": -6.2, "longitude": 106.8, **extra})
    assert r.status_code == 200, r.text
    return r.json()["visit_id"]


def test_check_in_identity_comes_from_token(client):
    budi = _h(client, BUDI)
    vid = _check_in(client, budi, salesman_email=EKO)  # coba menyamar sebagai Eko
    visits = client.get("/api/v1/ops/visits", headers=budi).json()
    assert any(v["id"] == vid and v["salesman_email"] == BUDI for v in visits)


def test_salesman_cannot_list_others(client):
    eko = _h(client, EKO)
    _check_in(client, eko)
    rows = client.get(f"/api/v1/ops/visits?salesman_email={EKO}", headers=_h(client, BUDI)).json()
    assert rows and all(v["salesman_email"] == BUDI for v in rows)
    # manajer tetap boleh melihat semua
    all_rows = client.get("/api/v1/ops/visits", headers=_h(client, HEAD)).json()
    assert {BUDI, EKO} <= {v["salesman_email"] for v in all_rows}


def test_salesman_cannot_complete_others_visit(client):
    vid = _check_in(client, _h(client, EKO))
    r = client.post(f"/api/v1/ops/visits/{vid}/complete", headers=_h(client, BUDI), json={"notes": "hack"})
    assert r.status_code == 404
    ok = client.post(f"/api/v1/ops/visits/{vid}/complete", headers=_h(client, EKO), json={"order_amount_idr": 1000})
    assert ok.status_code == 200 and ok.json()["status"] == "COMPLETED"
    again = client.post(f"/api/v1/ops/visits/{vid}/complete", headers=_h(client, EKO), json={"order_amount_idr": 9})
    assert again.json().get("already_completed") is True


def _stock(warehouse, sku):
    conn = connection.get_db()
    row = conn.execute("SELECT qty_on_hand_carton FROM fact_stock WHERE date='2026-10-31' AND warehouse_id=? AND sku=?",
                       (warehouse, sku)).fetchone()
    conn.close()
    return row[0] if row else None


def test_transfer_receive_is_idempotent(client):
    h = _h(client, WH)
    src, sku = "WH-TEST-SRC", "SKU-IDEM"
    conn = connection.get_db()
    try:
        conn.execute("INSERT INTO fact_stock (date, entity_code, region, branch, warehouse_id, warehouse_name, brand, sku, "
                     "batch_no, expiry_date, qty_on_hand_carton, qty_in_transit_carton, qty_reserved_carton, "
                     "min_stock_carton, cost_per_carton_idr, stock_value_idr) VALUES ('2026-10-31','DK','R','B',?,'Src',"
                     "'Dua Kelinci',?,'B1','2027-12-31',100,0,0,0,0,0)", (src, sku))
        conn.commit()
    finally:
        conn.close()
    t = client.post("/api/v1/ops/transfers", headers=h,
                    json={"from_warehouse_id": src, "to_warehouse_id": "WH-NONE", "sku": sku, "qty_carton": 7}).json()
    before = _stock(src, sku)
    r1 = client.post(f"/api/v1/ops/transfers/{t['transfer_no']}/receive", headers=h)
    r2 = client.post(f"/api/v1/ops/transfers/{t['transfer_no']}/receive", headers=h)
    assert r1.status_code == r2.status_code == 200
    assert r2.json().get("already_received") is True
    assert _stock(src, sku) == before - 7  # dipotong sekali saja
    assert client.post("/api/v1/ops/transfers/TRF-TIDAK-ADA/receive", headers=h).status_code == 404


def test_idempotency_key_replays_response(client):
    h = {**_h(client, BUDI), "Idempotency-Key": str(uuid.uuid4())}
    body = {"outlet_id": "OUT-9", "outlet_name": "Toko Z", "latitude": -6.2, "longitude": 106.8}
    r1 = client.post("/api/v1/ops/visits/check-in", headers=h, json=body)
    r2 = client.post("/api/v1/ops/visits/check-in", headers=h, json=body)
    assert r1.status_code == r2.status_code == 200
    assert r1.json()["visit_id"] == r2.json()["visit_id"]
    assert r2.headers.get("Idempotent-Replayed") == "true"
    r3 = client.post("/api/v1/ops/visits/check-in", headers=h, json={**body, "outlet_id": "OUT-10"})
    assert r3.status_code == 422


def test_idempotency_key_scoped_per_user(client):
    key = str(uuid.uuid4())
    body = {"outlet_id": "OUT-7", "outlet_name": "Toko Y", "latitude": -6.2, "longitude": 106.8}
    a = client.post("/api/v1/ops/visits/check-in", headers={**_h(client, BUDI), "Idempotency-Key": key}, json=body)
    b = client.post("/api/v1/ops/visits/check-in", headers={**_h(client, EKO), "Idempotency-Key": key}, json=body)
    assert a.json()["visit_id"] != b.json()["visit_id"]  # key user lain tidak bocor/terpakai ulang
    assert "Idempotent-Replayed" not in b.headers


def test_security_headers(client):
    r = client.get("/api/v1/auth/me")
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["Cache-Control"] == "no-store"


def test_login_rate_limited(client):
    from app.hardening import login_limiter
    email = "hr.jatim@duakelinci.id"
    for _ in range(login_limiter.limit):
        assert client.post("/api/v1/auth/login", json={"email": email, "password": "x"}).status_code == 401
    r = client.post("/api/v1/auth/login", json={"email": email, "password": "rahasia-test"})
    assert r.status_code == 429 and "Retry-After" in r.headers
    login_limiter.reset("testclient", email)
