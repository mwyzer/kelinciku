"""Test KPI BRD §6 dan penjadwal harian WIB."""
import datetime

import pytest

from app import scheduler
from app.db import connection
from app.services import kpi_service

WIB = kpi_service.WIB


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(connection, "DB_PATH", tmp_path / "kpi.db")
    for k in ("DB_TYPE", "DATABASE_URL", "POSTGRES_HOST"):
        monkeypatch.delenv(k, raising=False)
    conn = connection.get_db()
    conn.executescript("""
    CREATE TABLE user_scope (email TEXT, full_name TEXT, role TEXT, scope_type TEXT, scope_value TEXT);
    CREATE TABLE audit_log (id INTEGER PRIMARY KEY, ts TEXT, actor_email TEXT, method TEXT, path TEXT,
                            status_code INTEGER, ip_address TEXT, duration_ms INTEGER);
    CREATE TABLE esign_documents (status TEXT, created_at TEXT, completed_at TEXT);
    CREATE TABLE iot_alerts (triggered_at TEXT, acknowledged_at TEXT);
    """)
    conn.executemany("INSERT INTO user_scope VALUES (?, 'x', ?, 'NATIONAL', 'ALL')",
                     [("a@x", "head_sales"), ("b@x", "brand_manager"), ("s@x", "salesman")])
    now = kpi_service.now_wib()
    for d in range(3):  # a@x login 3 hari berbeda, b@x hanya 1 hari
        conn.execute("INSERT INTO audit_log (ts, actor_email, path, status_code) VALUES (?, 'a@x', '/api/v1/auth/login', 200)",
                     ((now - datetime.timedelta(days=d)).isoformat(),))
    conn.execute("INSERT INTO audit_log (ts, actor_email, path, status_code) VALUES (?, 'b@x', '/api/v1/auth/login', 200)",
                 (now.isoformat(),))
    t0 = now - datetime.timedelta(days=1)
    conn.executemany("INSERT INTO esign_documents VALUES ('COMPLETED', ?, ?)", [
        (t0.isoformat(), (t0 + datetime.timedelta(hours=2)).isoformat()),
        (t0.isoformat(), (t0 + datetime.timedelta(hours=6)).isoformat()),
    ])
    conn.execute("INSERT INTO iot_alerts VALUES (?, ?)", (t0.isoformat(), (t0 + datetime.timedelta(minutes=1)).isoformat()))
    conn.commit()
    conn.close()


def _by_source(summary):
    return {m["source"]: m for m in summary["metrics"]}


def test_kpi_summary_values(db):
    m = _by_source(kpi_service.summary(30))
    assert m["audit_log"]["value"] == 50 and m["audit_log"]["met"] is False      # 1 dari 2 manajer
    assert m["esign_documents"]["value"] == 4 and m["esign_documents"]["met"] is True  # median 2 & 6 jam
    assert m["iot_alerts"]["value"] == 1 and m["iot_alerts"]["met"] is True
    assert m["agent_dispatch_log"]["value"] is None and m["agent_dispatch_log"]["met"] is None
    assert m["fefo_reservation"]["value"] == 0


def test_dispatch_on_time_metric(db):
    kpi_service.log_dispatch("a@x", "SCHEDULED", "QUEUED_FOR_DELIVERY")
    conn = connection.get_db()
    today = kpi_service.now_wib().date()
    conn.execute("UPDATE agent_dispatch_log SET sent_at = ?",
                 (datetime.datetime.combine(today, datetime.time(7, 1), WIB).isoformat(),))
    conn.execute("INSERT INTO agent_dispatch_log (recipient_email, trigger, sent_at, status) VALUES ('b@x', 'SCHEDULED', ?, 'QUEUED_FOR_DELIVERY')",
                 (datetime.datetime.combine(today, datetime.time(7, 30), WIB).isoformat(),))
    conn.commit()
    conn.close()
    m = _by_source(kpi_service.summary(30))["agent_dispatch_log"]
    assert m["value"] == 50 and m["sample_size"] == 2


def test_scheduler_runs_each_job_once_per_day():
    calls = []
    s = scheduler.DailyScheduler()
    s.add("teams", datetime.time(7, 0), lambda due: calls.append(due))
    day = datetime.datetime(2026, 11, 30, 6, 59, tzinfo=WIB)
    assert s.tick(day) == []
    assert s.tick(day.replace(hour=7, minute=0)) == ["teams"]
    assert s.tick(day.replace(hour=7, minute=5)) == []
    assert s.tick(day + datetime.timedelta(days=1, minutes=1)) == ["teams"]
    assert calls[0] == datetime.datetime(2026, 11, 30, 7, 0, tzinfo=WIB)


def test_scheduler_job_failure_does_not_stop_others():
    s = scheduler.DailyScheduler()
    ran = []
    s.add("bad", datetime.time(6, 30), lambda due: 1 / 0)
    s.add("good", datetime.time(6, 30), lambda due: ran.append(True))
    s.tick(datetime.datetime(2026, 11, 30, 6, 31, tzinfo=WIB))
    assert ran == [True]


def test_iot_alert_sent_to_teams(monkeypatch):
    from app.services import iot_service
    sent = {}

    class _Resp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, timeout=10):
        sent["url"] = req.full_url
        sent["body"] = req.data
        return _Resp()

    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("IOT_TEAMS_WEBHOOK_URL", "https://teams.example/hook")
    ts = iot_service._send_alert_teams("Mesin Sangrai 1", "OVERHEAT", "CRITICAL", "Suhu 95C", "2026-11-30 07:00:00 WIB")
    assert ts and ts.endswith("WIB") and sent["url"] == "https://teams.example/hook"
    assert b"OVERHEAT" in sent["body"]
    monkeypatch.delenv("IOT_TEAMS_WEBHOOK_URL")
    monkeypatch.delenv("TEAMS_WEBHOOK_URL", raising=False)
    assert iot_service._send_alert_teams("M", "X", "WARNING", "m", "t") is None


def test_iot_notify_latency_parses_wib_format(db):
    conn = connection.get_db()
    conn.execute("ALTER TABLE iot_alerts ADD COLUMN notified_teams_at TEXT")
    now = kpi_service.now_wib()
    conn.execute("INSERT INTO iot_alerts VALUES (?, NULL, ?)", (
        now.strftime("%Y-%m-%d %H:%M:%S WIB"),
        (now + datetime.timedelta(seconds=30)).strftime("%Y-%m-%d %H:%M:%S WIB")))
    conn.commit()
    conn.close()
    m = _by_source(kpi_service.summary(30))["iot_alerts.notified_teams_at"]
    assert m["value"] == 0.5 and m["met"] is True
