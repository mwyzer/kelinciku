"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { API_BASE } from "../../lib/api";
import { getSession } from "../../lib/auth";

type Metric = {
  name: string;
  value: number | null;
  target: number;
  unit: string;
  lower_is_better: boolean;
  met: boolean | null;
  sample_size: number;
  source: string;
};

type Summary = { as_of: string; window_days: number; metrics: Metric[] };

const WINDOWS = [7, 30, 90];

function statusOf(m: Metric) {
  if (m.met === null) return { label: "Belum ada data", cls: "bg-slate-100 text-slate-600", icon: "fa-circle-question" };
  if (m.met) return { label: "Tercapai", cls: "bg-[#56CA00]/10 text-[#3F9700]", icon: "fa-circle-check" };
  return { label: "Belum tercapai", cls: "bg-red-50 text-red-700", icon: "fa-triangle-exclamation" };
}

export default function KpiPage() {
  const router = useRouter();
  const [days, setDays] = useState(30);
  const [data, setData] = useState<Summary | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!getSession()) router.replace("/login");
  }, [router]);

  useEffect(() => {
    setError("");
    fetch(`${API_BASE}/kpi/summary?days=${days}`)
      .then(async (r) => {
        const body = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(body?.detail || `Gagal memuat KPI (${r.status})`);
        return body as Summary;
      })
      .then(setData)
      .catch((e) => setError(e.message));
  }, [days]);

  return (
    <div className="min-h-screen bg-[#F4F5FA]">
      <header className="bg-white border-b border-slate-200">
        <div className="max-w-5xl mx-auto px-4 py-4 flex items-center justify-between">
          <div>
            <h1 className="text-base sm:text-lg font-bold text-slate-900 leading-tight">KPI Keberhasilan Platform</h1>
            <p className="text-xs text-slate-500">Target BRD §6 &bull; dihitung dari data operasional</p>
          </div>
          <Link href="/" className="text-xs font-semibold text-slate-600 hover:text-red-600">
            <i className="fa-solid fa-arrow-left mr-1"></i> Kembali ke Dashboard
          </Link>
        </div>
      </header>

      <main className="max-w-5xl mx-auto px-4 py-6 space-y-4">
        <div className="flex items-center justify-between flex-wrap gap-2">
          <p className="text-xs text-slate-500">
            {data ? `Per ${new Date(data.as_of).toLocaleString("id-ID", { timeZone: "Asia/Jakarta" })} WIB` : "Memuat…"}
          </p>
          <div className="flex gap-1" role="group" aria-label="Rentang waktu">
            {WINDOWS.map((w) => (
              <button
                key={w}
                onClick={() => setDays(w)}
                aria-pressed={days === w}
                className={`px-3 py-1.5 rounded-lg text-xs font-semibold border transition ${
                  days === w ? "bg-[#9155FD] text-white border-[#9155FD]" : "bg-white text-slate-600 border-slate-200 hover:bg-slate-50"
                }`}
              >
                {w} hari
              </button>
            ))}
          </div>
        </div>

        {error && <div className="bg-red-50 text-red-700 text-sm rounded-lg p-3 border border-red-200">{error}</div>}

        <div className="grid gap-3 sm:grid-cols-2">
          {data?.metrics.map((m) => {
            const st = statusOf(m);
            return (
              <div key={m.source} className="bg-white rounded-xl border border-slate-200 p-4 space-y-2">
                <div className="flex items-start justify-between gap-2">
                  <h2 className="text-sm font-semibold text-slate-800">{m.name}</h2>
                  <span className={`shrink-0 text-[11px] font-bold px-2 py-0.5 rounded-full ${st.cls}`}>
                    <i className={`fa-solid ${st.icon} mr-1`}></i>
                    {st.label}
                  </span>
                </div>
                <p className="text-2xl font-bold text-slate-900 tabular-nums">
                  {m.value === null ? "—" : m.value.toLocaleString("id-ID")}
                  <span className="text-sm font-medium text-slate-500 ml-1">{m.unit}</span>
                </p>
                <p className="text-xs text-slate-500">
                  Target {m.lower_is_better ? "≤" : "≥"} {m.target.toLocaleString("id-ID")} {m.unit} &bull; n = {m.sample_size} &bull; sumber{" "}
                  <code className="text-[11px]">{m.source}</code>
                </p>
              </div>
            );
          })}
        </div>
      </main>
    </div>
  );
}
