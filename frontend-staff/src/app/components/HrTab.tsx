"use client";

import React, { useEffect, useState } from "react";
import { API_BASE } from "../../lib/api";

type Toast = (type: "success" | "error", message: string) => void;

type Balance = { leave_type: string; entitled_days: number; used_days: number; pending_days: number; remaining_days: number };
type Leave = { id: number; leave_type: string; start_date: string; end_date: string; days: number; status: string; decision_note?: string };
type Attendance = { work_date: string; check_in_at: string; check_out_at?: string | null; location_id: string };

const STATUS_CLS: Record<string, string> = {
  PENDING: "bg-amber-100 text-amber-700",
  APPROVED: "bg-[#56CA00]/15 text-[#2E7000]",
  REJECTED: "bg-red-100 text-red-700",
};

function getPosition(): Promise<GeolocationPosition> {
  return new Promise((resolve, reject) => {
    if (!navigator.geolocation) return reject(new Error("Perangkat tidak mendukung GPS."));
    navigator.geolocation.getCurrentPosition(resolve, () => reject(new Error("Izin lokasi ditolak atau GPS tidak aktif.")), {
      enableHighAccuracy: true,
      timeout: 15000,
    });
  });
}

function readAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result));
    r.onerror = () => reject(new Error("Gagal membaca foto."));
    r.readAsDataURL(file);
  });
}

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body?.detail || `Permintaan gagal (${res.status})`);
  return body as T;
}

export default function HrTab({ showToast }: { showToast: Toast }) {
  const [balances, setBalances] = useState<Balance[]>([]);
  const [leaves, setLeaves] = useState<Leave[]>([]);
  const [attendance, setAttendance] = useState<Attendance[]>([]);
  const [photo, setPhoto] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [leaveForm, setLeaveForm] = useState({ leave_type: "ANNUAL", start_date: "", end_date: "", reason: "" });

  const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Jakarta" });
  const todayRow = attendance.find((a) => a.work_date === today);

  const load = async () => {
    try {
      const [b, l, a] = await Promise.all([
        api<{ balances: Balance[] }>("/hr/leave/balance"),
        api<Leave[]>("/hr/leave/requests"),
        api<Attendance[]>(`/hr/attendance/me?month=${today.slice(0, 7)}`),
      ]);
      setBalances(b.balances);
      setLeaves(l);
      setAttendance(a);
    } catch (e: any) {
      showToast("error", e.message);
    }
  };

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const doAttendance = async (kind: "check-in" | "check-out") => {
    if (!photo) return showToast("error", "Ambil foto selfie terlebih dahulu.");
    setBusy(true);
    try {
      const pos = await getPosition();
      const photo_base64 = await readAsDataUrl(photo);
      const r = await api<{ location: string; distance_m: number }>(`/hr/attendance/${kind}`, {
        method: "POST",
        body: JSON.stringify({ latitude: pos.coords.latitude, longitude: pos.coords.longitude, photo_base64 }),
      });
      showToast("success", `${kind === "check-in" ? "Check-in" : "Check-out"} berhasil di ${r.location} (${Math.round(r.distance_m)} m).`);
      setPhoto(null);
      load();
    } catch (e: any) {
      showToast("error", e.message);
    } finally {
      setBusy(false);
    }
  };

  const submitLeave = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      const r = await api<Leave>("/hr/leave/requests", { method: "POST", body: JSON.stringify(leaveForm) });
      showToast("success", `Pengajuan cuti ${r.days} hari terkirim, menunggu persetujuan.`);
      setLeaveForm({ ...leaveForm, start_date: "", end_date: "", reason: "" });
      load();
    } catch (e: any) {
      showToast("error", e.message);
    } finally {
      setBusy(false);
    }
  };

  const fmtTime = (iso?: string | null) =>
    iso ? new Date(iso).toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Jakarta" }) : "—";

  return (
    <div className="space-y-4">
      {/* Presensi */}
      <section className="bg-white rounded-2xl p-4 border border-slate-100 shadow-sm space-y-3">
        <h2 className="text-sm font-extrabold flex items-center space-x-2 text-[#9155FD]">
          <i className="fa-solid fa-fingerprint"></i>
          <span>Presensi Hari Ini</span>
        </h2>
        <div className="grid grid-cols-2 gap-2 text-xs">
          <div className="p-3 rounded-xl bg-[#F9FAFC] border border-slate-100">
            <span className="block text-slate-500">Masuk</span>
            <strong className="text-base text-slate-800 tabular-nums">{fmtTime(todayRow?.check_in_at)}</strong>
          </div>
          <div className="p-3 rounded-xl bg-[#F9FAFC] border border-slate-100">
            <span className="block text-slate-500">Pulang</span>
            <strong className="text-base text-slate-800 tabular-nums">{fmtTime(todayRow?.check_out_at)}</strong>
          </div>
        </div>
        <label className="block text-xs font-bold text-slate-600">
          Foto selfie
          <input
            type="file"
            accept="image/jpeg,image/png,image/webp"
            capture="user"
            onChange={(e) => setPhoto(e.target.files?.[0] || null)}
            className="mt-1 block w-full text-xs file:mr-3 file:py-1.5 file:px-3 file:rounded-lg file:border-0 file:bg-[#9155FD]/10 file:text-[#9155FD] file:font-bold"
          />
        </label>
        <p className="text-[11px] text-slate-500">Presensi hanya diterima dalam radius lokasi kerja (100 m). Pastikan GPS aktif.</p>
        <div className="flex gap-2">
          <button
            disabled={busy || !!todayRow}
            onClick={() => doAttendance("check-in")}
            className="flex-1 py-2 rounded-xl bg-[#9155FD] hover:bg-[#804BDF] disabled:opacity-40 text-white text-xs font-bold"
          >
            Check-in
          </button>
          <button
            disabled={busy || !todayRow || !!todayRow?.check_out_at}
            onClick={() => doAttendance("check-out")}
            className="flex-1 py-2 rounded-xl border border-[#9155FD] text-[#9155FD] disabled:opacity-40 text-xs font-bold"
          >
            Check-out
          </button>
        </div>
      </section>

      {/* Saldo & pengajuan cuti */}
      <section className="bg-white rounded-2xl p-4 border border-slate-100 shadow-sm space-y-3">
        <h2 className="text-sm font-extrabold flex items-center space-x-2 text-slate-800">
          <i className="fa-solid fa-umbrella-beach text-[#16B1FF]"></i>
          <span>Cuti</span>
        </h2>
        {balances.map((b) => (
          <div key={b.leave_type} className="p-3 rounded-xl bg-sky-50 border border-sky-100 text-xs flex justify-between">
            <span className="font-bold text-sky-900">Cuti tahunan</span>
            <span className="text-sky-900">
              Sisa <strong className="tabular-nums">{b.remaining_days}</strong> dari {b.entitled_days} hari
              {b.pending_days > 0 && <span className="text-slate-500"> ({b.pending_days} menunggu)</span>}
            </span>
          </div>
        ))}
        <form onSubmit={submitLeave} className="grid grid-cols-2 gap-2 text-xs">
          <label className="col-span-2 font-bold text-slate-600">
            Jenis
            <select
              value={leaveForm.leave_type}
              onChange={(e) => setLeaveForm({ ...leaveForm, leave_type: e.target.value })}
              className="mt-1 w-full border border-slate-200 rounded-lg p-2 font-normal"
            >
              <option value="ANNUAL">Cuti tahunan</option>
              <option value="SICK">Sakit</option>
              <option value="UNPAID">Di luar tanggungan</option>
            </select>
          </label>
          <label className="font-bold text-slate-600">
            Mulai
            <input required type="date" value={leaveForm.start_date}
              onChange={(e) => setLeaveForm({ ...leaveForm, start_date: e.target.value })}
              className="mt-1 w-full border border-slate-200 rounded-lg p-2 font-normal" />
          </label>
          <label className="font-bold text-slate-600">
            Selesai
            <input required type="date" value={leaveForm.end_date} min={leaveForm.start_date}
              onChange={(e) => setLeaveForm({ ...leaveForm, end_date: e.target.value })}
              className="mt-1 w-full border border-slate-200 rounded-lg p-2 font-normal" />
          </label>
          <label className="col-span-2 font-bold text-slate-600">
            Alasan
            <input value={leaveForm.reason} onChange={(e) => setLeaveForm({ ...leaveForm, reason: e.target.value })}
              className="mt-1 w-full border border-slate-200 rounded-lg p-2 font-normal" />
          </label>
          <button disabled={busy} className="col-span-2 py-2 rounded-xl bg-[#16B1FF] hover:bg-[#139CE0] disabled:opacity-40 text-white font-bold">
            Ajukan cuti
          </button>
        </form>
        <ul className="divide-y divide-slate-100">
          {leaves.map((l) => (
            <li key={l.id} className="py-2 flex items-center justify-between text-xs">
              <span>
                {l.start_date} s.d. {l.end_date} &bull; {l.days} hari
                {l.decision_note && <span className="block text-slate-500">{l.decision_note}</span>}
              </span>
              <span className={`text-[10px] font-bold px-2 py-0.5 rounded-full ${STATUS_CLS[l.status] || "bg-slate-100"}`}>{l.status}</span>
            </li>
          ))}
          {leaves.length === 0 && <li className="py-2 text-xs text-slate-500">Belum ada pengajuan cuti.</li>}
        </ul>
      </section>
    </div>
  );
}
