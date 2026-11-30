"""Test FEFO (US-18): lewati batch kedaluwarsa/ditahan, urut expiry, dan reservasi stok."""
import pytest

from app.db import connection
from app.services import wms_service


@pytest.fixture()
def stock_db(tmp_path, monkeypatch):
    db = tmp_path / "fefo.db"
    monkeypatch.setattr(connection, "DB_PATH", db)
    for k in ("DB_TYPE", "DATABASE_URL", "POSTGRES_HOST"):
        monkeypatch.delenv(k, raising=False)
    conn = connection.get_db()
    conn.execute("""CREATE TABLE fact_stock (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT, warehouse_id TEXT,
                    sku TEXT, batch_no TEXT, expiry_date TEXT, qty_on_hand_carton INTEGER, qty_reserved_carton INTEGER)""")
    rows = [
        ("2026-11-01", "WH", "SKU", "B-EXPIRED", "2026-11-10", 100, 0),
        ("2026-11-01", "WH", "SKU", "B-SOON", "2026-12-05", 30, 0),
        ("2026-11-01", "WH", "SKU", "B-HELD", "2026-12-10", 50, 0),
        ("2026-11-01", "WH", "SKU", "B-LATE", "2027-03-01", 40, 10),
        ("2026-10-01", "WH", "SKU", "B-OLDSNAP", "2026-12-01", 999, 0),
    ]
    conn.executemany("INSERT INTO fact_stock (date, warehouse_id, sku, batch_no, expiry_date, qty_on_hand_carton, "
                     "qty_reserved_carton) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()
    wms_service.hold_batch("WH", "SKU", "B-HELD", "QC", "qc@duakelinci.id")
    return db


def test_skips_expired_and_held_batches(stock_db):
    r = wms_service.get_fefo_picking_recommendation("WH", "SKU", 50, as_of="2026-11-30")
    assert [a["batch_no"] for a in r["fefo_allocations"]] == ["B-SOON", "B-LATE"]
    assert [a["allocated_qty"] for a in r["fefo_allocations"]] == [30, 20]
    reasons = {e["batch_no"]: e["reason"] for e in r["excluded_batches"]}
    assert reasons == {"B-EXPIRED": "EXPIRED", "B-HELD": "ON_HOLD"}
    assert r["fulfilled"] and not r["reserved"]


def test_min_shelf_days_excludes_short_life(stock_db):
    r = wms_service.get_fefo_picking_recommendation("WH", "SKU", 10, as_of="2026-11-30", min_shelf_days=14)
    assert r["fefo_allocations"][0]["batch_no"] == "B-LATE"
    assert any(e["reason"] == "SHORT_SHELF_LIFE" and e["batch_no"] == "B-SOON" for e in r["excluded_batches"])


def test_shortage_reported(stock_db):
    r = wms_service.get_fefo_picking_recommendation("WH", "SKU", 100, as_of="2026-11-30")
    assert r["allocated_qty"] == 60 and r["shortage_qty"] == 40 and not r["fulfilled"]


def test_reserve_prevents_double_allocation(stock_db):
    first = wms_service.get_fefo_picking_recommendation("WH", "SKU", 30, as_of="2026-11-30", reserve=True,
                                                        reserved_by="picker@duakelinci.id")
    assert first["reserved"] and first["fefo_allocations"][0]["batch_no"] == "B-SOON"
    second = wms_service.get_fefo_picking_recommendation("WH", "SKU", 30, as_of="2026-11-30")
    assert [a["batch_no"] for a in second["fefo_allocations"]] == ["B-LATE"]


def test_release_hold_makes_batch_available(stock_db):
    wms_service.release_batch("WH", "SKU", "B-HELD", "qc@duakelinci.id")
    r = wms_service.get_fefo_picking_recommendation("WH", "SKU", 60, as_of="2026-11-30")
    assert [a["batch_no"] for a in r["fefo_allocations"]] == ["B-SOON", "B-HELD"]
