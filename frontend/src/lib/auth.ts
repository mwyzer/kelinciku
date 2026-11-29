import { API_BASE } from "./api";

export type SessionUser = {
  email: string;
  full_name: string;
  role: string;
  scope_type: string;
  scope_value: string;
  token: string;
};

const KEY = "dk_dashboard_session";

export function getSession(): SessionUser | null {
  try {
    const raw = window.localStorage.getItem(KEY);
    return raw ? (JSON.parse(raw) as SessionUser) : null;
  } catch {
    return null;
  }
}

export function clearSession() {
  try {
    window.localStorage.removeItem(KEY);
  } catch {}
}

export async function login(email: string, password: string): Promise<SessionUser> {
  const res = await fetch(`${API_BASE}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data?.detail || `Login gagal (${res.status})`);
  try {
    window.localStorage.setItem(KEY, JSON.stringify(data));
  } catch {}
  return data as SessionUser;
}

// Sisipkan token Bearer ke setiap request ke API, dan arahkan ke /login bila sesi habis (401).
if (typeof window !== "undefined" && !(window as any).__dkAuthFetch) {
  (window as any).__dkAuthFetch = true;
  const origFetch = window.fetch.bind(window);
  window.fetch = async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    if (!url.startsWith(API_BASE)) return origFetch(input, init);
    const token = getSession()?.token;
    const headers = new Headers(init.headers || (input instanceof Request ? input.headers : undefined));
    if (token && !headers.has("Authorization")) headers.set("Authorization", `Bearer ${token}`);
    const res = await origFetch(input, { ...init, headers });
    if (res.status === 401 && !url.endsWith("/auth/login") && !window.location.pathname.startsWith("/login")) {
      clearSession();
      window.location.href = "/login";
    }
    return res;
  };
}
