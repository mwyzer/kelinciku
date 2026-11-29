"""Penjadwal harian WIB: sinkronisasi QAD (06.30) dan AI Insight ke Teams (07.00), US-12 & US-16.

Thread sederhana in-process. Aktif bila SCHEDULER_ENABLED=true. Kegagalan job dicatat ke
agent_dispatch_log / log server agar terlihat di KPI dan observability (US-30).
"""
import datetime
import os
import threading
import time
from typing import Callable, Dict, Optional

from app.services import kpi_service

WIB = kpi_service.WIB


def _parse_hhmm(value: str) -> datetime.time:
    h, m = value.split(":")
    return datetime.time(int(h), int(m))


def next_run(now: datetime.datetime, at: datetime.time) -> datetime.datetime:
    candidate = now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
    return candidate if candidate > now else candidate + datetime.timedelta(days=1)


class DailyScheduler:
    def __init__(self) -> None:
        self.jobs: Dict[str, tuple] = {}
        self._last_run: Dict[str, datetime.date] = {}

    def add(self, name: str, at: datetime.time, fn: Callable[[datetime.datetime], None]) -> None:
        self.jobs[name] = (at, fn)

    def tick(self, now: Optional[datetime.datetime] = None) -> list:
        """Jalankan job yang jadwalnya sudah lewat hari ini dan belum jalan. Mengembalikan nama job yang dijalankan."""
        now = now or datetime.datetime.now(WIB)
        ran = []
        for name, (at, fn) in self.jobs.items():
            due = now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
            if now >= due and self._last_run.get(name) != now.date():
                self._last_run[name] = now.date()
                try:
                    fn(due)
                except Exception as ex:
                    print(f"[scheduler] job {name} gagal: {ex}")
                ran.append(name)
        return ran

    def start(self, interval_seconds: int = 30) -> None:
        # Jangan langsung menjalankan job yang jadwalnya sudah lewat saat server baru start.
        now = datetime.datetime.now(WIB)
        for name, (at, _) in self.jobs.items():
            if now.time() >= at:
                self._last_run[name] = now.date()

        def _loop():
            while True:
                self.tick()
                time.sleep(interval_seconds)

        threading.Thread(target=_loop, daemon=True, name="daily-scheduler").start()


def build_scheduler(dispatch_all: Callable[[str], None], qad_sync: Callable[[], object]) -> DailyScheduler:
    s = DailyScheduler()
    s.add("qad_sync", _parse_hhmm(os.getenv("QAD_SYNC_TIME", "06:30")), lambda due: qad_sync())
    s.add("teams_insight", _parse_hhmm(os.getenv("TEAMS_INSIGHT_TIME", "07:00")),
          lambda due: dispatch_all(due.isoformat()))
    return s
