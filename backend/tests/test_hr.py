"""Test modul HR: saldo & approval cuti, presensi geofence + foto (AC-HR-01), rekap bulanan, dan akses API."""
import base64
import datetime

import pytest

from app.db import connection
from app.services import hr_service

JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"0" * 100).decode()
PATI = (-6.7559, 111.0380)


@pytest.fixture()
def hr_db(tmp_path, monkeypatch):
    monkeypatch.setattr(connection, "DB_PATH", tmp_path / "hr.db")
    monkeypatch.setattr(hr_service, "PHOTO_DIR", tmp_path / "photos")
    for k in ("DB_TYPE", "DATABASE_URL", "POSTGRES_HOST"):
        monkeypatch.delenv(k, raising=False)
    hr_service.init_hr_tables()


def test_working_days_skip_weekend():
    # Jumat 2026-12-04 s.d. Senin 2026-12-07 = 2 hari kerja
    assert hr_service.working_days(datetime.date(2026, 12, 4), datetime.date(2026, 12, 7)) == 2


def test_leave_balance_flow(hr_db):
    r = hr_service.submit_leave("a@x", {"leave_type": "ANNUAL", "start_date": "2026-12-07", "end_date": "2026-12-11"})
    assert r["status"] == "PENDING" and r["days"] == 5
    bal = hr_service.get_balance("a@x", 2026)["balances"][0]
    assert bal["pending_days"] == 5 and bal["remaining_days"] == 7
    with pytest.raises(hr_service.HrError, match="Saldo cuti tidak cukup"):
        hr_service.submit_leave("a@x", {"start_date": "2026-12-14", "end_date": "2026-12-25"})  # 10 hari > 7
    with pytest.raises(hr_service.HrError, match="rentang tanggal"):
        hr_service.submit_leave("a@x", {"start_date": "2026-12-09", "end_date": "2026-12-09"})
    with pytest.raises(hr_service.HrError, match="sendiri"):
        hr_service.decide_leave(r["id"], "a@x", True)
    hr_service.decide_leave(r["id"], "boss@x", True)
    bal = hr_service.get_balance("a@x", 2026)["balances"][0]
    assert bal["used_days"] == 5 and bal["pending_days"] == 0 and bal["remaining_days"] == 7
    with pytest.raises(hr_service.HrError, match="APPROVED"):
        hr_service.decide_leave(r["id"], "boss@x", False)


def test_rejected_leave_does_not_use_balance(hr_db):
    r = hr_service.submit_leave("a@x", {"start_date": "2026-12-07", "end_date": "2026-12-08"})
    hr_service.decide_leave(r["id"], "boss@x", False, "Periode closing")
    assert hr_service.get_balance("a@x", 2026)["balances"][0]["remaining_days"] == 12


def test_check_in_outside_geofence_rejected(hr_db):
    # ~1 km dari pabrik Pati
    with pytest.raises(hr_service.HrError, match="batas 100 m"):
        hr_service.check_in("a@x", {"latitude": PATI[0] + 0.009, "longitude": PATI[1], "photo_base64": JPEG})


def test_check_in_requires_valid_photo(hr_db):
    with pytest.raises(hr_service.HrError, match="Foto wajib"):
        hr_service.check_in("a@x", {"latitude": PATI[0], "longitude": PATI[1]})
    bad = base64.b64encode(b"not an image").decode()
    with pytest.raises(hr_service.HrError, match="JPEG"):
        hr_service.check_in("a@x", {"latitude": PATI[0], "longitude": PATI[1], "photo_base64": bad})


def test_check_in_out_and_recap(hr_db):
    r = hr_service.check_in("a@x", {"latitude": PATI[0] + 0.0003, "longitude": PATI[1], "photo_base64": JPEG})
    assert r["location"] == "Kantor Pusat & Pabrik Pati" and r["distance_m"] < 100
    with pytest.raises(hr_service.HrError, match="sudah check-in"):
        hr_service.check_in("a@x", {"latitude": PATI[0], "longitude": PATI[1], "photo_base64": JPEG})
    hr_service.check_out("a@x", {"latitude": PATI[0], "longitude": PATI[1], "photo_base64": JPEG})
    with pytest.raises(hr_service.HrError, match="sudah check-out"):
        hr_service.check_out("a@x", {"latitude": PATI[0], "longitude": PATI[1], "photo_base64": JPEG})
    month = r["work_date"][:7]
    recap = hr_service.monthly_recap(month)
    assert recap[0]["email"] == "a@x" and recap[0]["days_present"] == 1 and recap[0]["days_incomplete"] == 0
    assert any((hr_service.PHOTO_DIR).iterdir())


def test_check_out_without_check_in(hr_db):
    with pytest.raises(hr_service.HrError, match="Belum check-in"):
        hr_service.check_out("a@x", {"latitude": PATI[0], "longitude": PATI[1], "photo_base64": JPEG})
