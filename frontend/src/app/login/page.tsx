"use client";

import React, { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { getSession, login } from "../../lib/auth";

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (getSession()) router.replace("/");
  }, [router]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      await login(email.trim(), password);
      router.replace("/");
    } catch (err: any) {
      setError(err?.message || "Login gagal.");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-[#F4F5FA] px-4 py-10">
      <div className="w-full max-w-sm bg-white rounded-2xl border border-[rgba(58,53,65,0.08)] shadow-[0_4px_14px_0_rgba(58,53,65,0.08)] p-7">
        <div className="flex items-center space-x-3 mb-6">
          <div className="w-11 h-11 rounded-xl bg-gradient-to-tr from-[#8C57FF] to-[#A379FF] flex items-center justify-center text-white font-black text-lg shadow">
            2K
          </div>
          <div>
            <h1 className="text-base font-extrabold leading-tight">Dashboard Operasional</h1>
            <p className="text-[11px] text-slate-400">PT Dua Kelinci</p>
          </div>
        </div>

        <h2 className="text-lg font-bold mb-1">Selamat datang 👋</h2>
        <p className="text-xs text-slate-500 mb-5">Masuk untuk melihat KPI, WMS & insight</p>

        {error && (
          <div className="mb-4 px-3 py-2.5 rounded-lg text-xs font-semibold bg-[#FF4C51]/10 text-[#B42318] border border-[#FF4C51]/30">
            <i className="fa-solid fa-circle-exclamation mr-1.5"></i>
            {error}
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label htmlFor="email" className="block text-xs font-semibold text-slate-600 mb-1.5">Email</label>
            <input
              id="email"
              type="email"
              autoComplete="username"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="nama@duakelinci.id"
              className="w-full text-sm border border-[rgba(58,53,65,0.18)] rounded-lg px-3 py-2.5 outline-none focus:ring-2 focus:ring-[#8C57FF]/40 focus:border-[#8C57FF]"
            />
          </div>
          <div>
            <label htmlFor="password" className="block text-xs font-semibold text-slate-600 mb-1.5">Password</label>
            <div className="relative">
              <input
                id="password"
                type={showPassword ? "text" : "password"}
                autoComplete="current-password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="w-full text-sm border border-[rgba(58,53,65,0.18)] rounded-lg px-3 py-2.5 pr-10 outline-none focus:ring-2 focus:ring-[#8C57FF]/40 focus:border-[#8C57FF]"
              />
              <button
                type="button"
                onClick={() => setShowPassword((v) => !v)}
                aria-label={showPassword ? "Sembunyikan password" : "Tampilkan password"}
                className="absolute inset-y-0 right-0 px-3 text-slate-400 hover:text-slate-600"
              >
                <i className={`fa-solid ${showPassword ? "fa-eye-slash" : "fa-eye"}`}></i>
              </button>
            </div>
          </div>
          <button
            type="submit"
            disabled={loading}
            className="w-full py-2.5 rounded-lg text-sm font-bold text-white bg-gradient-to-r from-[#8C57FF] to-[#A379FF] shadow hover:opacity-95 disabled:opacity-60 transition"
          >
            {loading ? <><i className="fa-solid fa-spinner fa-spin mr-2"></i>Memproses...</> : "Masuk"}
          </button>
        </form>
      </div>
    </div>
  );
}
