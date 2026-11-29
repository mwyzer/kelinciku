"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { API_BASE } from "../../lib/api";
import { getSession } from "../../lib/auth";

type Leave = { id: number; email: string; leave_type: string; start_date: string; end_date: string; days: number; reason?: string; created_at: string };
type Recap = { email: string; working_days_in_month: number; days_present: number; days_incomplete: number; leave_days: number; total_hours: number };

const LEAVE_LABEL: Record<string, string> = { ANNUAL: "Tahunan", SICK: "Sakit", UNPAID: "Di luar tanggungan" };

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, { ...init, headers: { "Content-Type": "application/json", ...(init?.headers || {}) } });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body?.detail || `Permintaan gagal (${res.status})`);
  return body as T;
}

export default function HrPage() {
  const router = useRouter();
  const [pending, setPending] = useState<Leave[]>([]);
  const [recap, setRecap] = useState<Recap[]>([]);
  const [month, setMonth] = useState(() => new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Jakarta" }).slice(0, 7));
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);

  useEffect(() => {
    if (!getSession()) router.replace("/login");
  }, [router]);

  const loadPending = () => api<Leave[]>("/hr/leave/pending").then(setPending).catch((e) => setMsg({ ok: false, text: e.message }));
  useEffect(() => {
    loadPending();
  }, []);
  useEffect(() => {
    api<Recap[]>(`/hr/attendance/recap?month=${month}`).then(setRecap).catch((e) => setMsg({ ok: false, text: e.message }));
  }, [month]);

  const decide = async (id: number, decision: "APPROVE" | "REJECT") => {
    const note = decision === "REJECT" ? window.prompt("Alasan penolakan (opsional):") ?? undefined : undefined;
    setBusyId(id);
    try {
      await api(`/hr/leave/requests/${id}/decision`, { method: "POST", body: JSON.stringify({ decision, note }) });
      setMsg({ ok: true, text: decision === "APPROVE" ? "Cuti disetujui, saldo karyawan dipotong." : "Cuti ditolak." });
      loadPending();
    } catch (e: any) {
      setMsg({ ok: false, text: e.message });
    } finally {
      setBusyId(null);
    }
  };

  const downloadCsv = async () => {
    const res = await fetch(`${API_BASE}/hr/attendance/recap?month=${month}&format=csv`);
    if (!res.ok) return setMsg({ ok: false, text: `Export gagal (${res.status})` });
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = `rekap_presensi_${month}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="min-h-screen bg-[#F4F5FA]">
      <header className="bg-white border-b border-slate-200">
        <div className="max-w-5xl mx-auto px-4 py-4 flex items-center justify-between">
          <div>
            <h1 className="text-base sm:text-lg font-bold text-slate-900 leading-tight">HR: Cuti & Presensi</h1>
            <p className="text-xs text-slate-500">Persetujuan cuti dan rekap presensi tim Anda</p>
          </div>
          <Link href="/" className="text-xs font-semibold text-slate-600 hover:text-red-600">
            <i className="fa-solid fa-arrow-left mr-1"></i> Kembali ke Dashboard
          </Link>
        </div>
      </header>

      <main className="max-w-5xl mx-auto px-4 py-6 space-y-6">
        {msg && (
          <div role="status" className={`text-sm rounded-lg p-3 border ${msg.ok ? "bg-[#56CA00]/10 text-[#2E7000] border-[#56CA00]/30" : "bg-red-50 text-red-700 border-red-200"}`}>
            {msg.text}
          </div>
        )}

        <section className="bg-white rounded-xl border border-slate-200 p-4 space-y-3">
          <h2 className="text-sm font-bold text-slate-800">Menunggu persetujuan ({pending.length})</h2>
          {pending.length === 0 ? (
            <p className="text-xs text-slate-500">Tidak ada pengajuan cuti yang menunggu.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead className="text-left text-slate-500 border-b border-slate-100">
                  <tr><th className="py-2 pr-3">Karyawan</th><th className="pr-3">Jenis</th><th className="pr-3">Tanggal</th><th className="pr-3 text-right">Hari</th><th className="pr-3">Alasan</th><th></th></tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {pending.map((l) => (
                    <tr key={l.id}>
                      <td className="py-2 pr-3 font-semibold text-slate-800">{l.email}</td>
                      <td className="pr-3">{LEAVE_LABEL[l.leave_type] || l.leave_type}</td>
                      <td className="pr-3 whitespace-nowrap">{l.start_date} s.d. {l.end_date}</td>
                      <td className="pr-3 text-right tabular-nums">{l.days}</td>
                      <td className="pr-3 text-slate-600">{l.reason || "—"}</td>
                      <td className="py-2 whitespace-nowrap text-right space-x-1">
                        <button disabled={busyId === l.id} onClick={() => decide(l.id, "APPROVE")}
                          className="px-2.5 py-1 rounded-lg bg-[#56CA00] hover:bg-[#49AD00] disabled:opacity-40 text-white font-bold">Setujui</button>
                        <button disabled={busyId === l.id} onClick={() => decide(l.id, "REJECT")}
                          className="px-2.5 py-1 rounded-lg border border-red-300 text-red-700 hover:bg-red-50 disabled:opacity-40 font-bold">Tolak</button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="bg-white rounded-xl border border-slate-200 p-4 space-y-3">
          <div className="flex items-center justify-between flex-wrap gap-2">
            <h2 className="text-sm font-bold text-slate-800">Rekap presensi bulanan</h2>
            <div className="flex items-center gap-2">
              <label className="text-xs text-slate-600">
                Bulan{" "}
                <input type="month" value={month} onChange={(e) => setMonth(e.target.value)} className="border border-slate-200 rounded-lg px-2 py-1" />
              </label>
              <button onClick={downloadCsv} className="px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 hover:bg-slate-50">
                <i className="fa-solid fa-file-csv mr-1"></i> Export CSV
              </button>
            </div>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead className="text-left text-slate-500 border-b border-slate-100">
                <tr><th className="py-2 pr-3">Karyawan</th><th className="pr-3 text-right">Hadir</th><th className="pr-3 text-right">Tanpa check-out</th><th className="pr-3 text-right">Cuti</th><th className="pr-3 text-right">Hari kerja</th><th className="text-right">Total jam</th></tr>
              </thead>
              <tbody className="divide-y divide-slate-100 tabular-nums">
                {recap.map((r) => (
                  <tr key={r.email}>
                    <td className="py-2 pr-3 font-semibold text-slate-800">{r.email}</td>
                    <td className="pr-3 text-right">{r.days_present}</td>
                    <td className={`pr-3 text-right ${r.days_incomplete ? "text-amber-700 font-bold" : ""}`}>{r.days_incomplete}</td>
                    <td className="pr-3 text-right">{r.leave_days}</td>
                    <td className="pr-3 text-right">{r.working_days_in_month}</td>
                    <td className="text-right">{r.total_hours.toLocaleString("id-ID")}</td>
                  </tr>
                ))}
                {recap.length === 0 && <tr><td colSpan={6} className="py-3 text-slate-500">Belum ada data presensi bulan ini.</td></tr>}
              </tbody>
            </table>
          </div>
        </section>
      </main>
    </div>
  );
}
