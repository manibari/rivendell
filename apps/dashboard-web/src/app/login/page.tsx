"use client";

import { FormEvent, Suspense, useState } from "react";
import { useSearchParams } from "next/navigation";
import Logo from "@/components/Logo";

function LoginForm() {
  const searchParams = useSearchParams();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      const response = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password }),
      });
      if (!response.ok) {
        setError("電子郵件或密碼錯誤");
        return;
      }
      const next = searchParams.get("next") || "/";
      window.location.assign(next.startsWith("/") && !next.startsWith("//") ? next : "/");
    } catch {
      setError("無法連線，請稍後再試");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-[60] flex min-h-dvh items-center justify-center bg-bg px-4 py-8">
      <div className="w-full max-w-[380px] rounded-md border border-border bg-surface p-6 sm:p-8">
        <div className="mb-8"><Logo size={36} /></div>
        <h1 className="mb-2 text-[28px] font-semibold tracking-tight text-text">登入</h1>
        <p className="mb-8 text-sm text-muted">登入 rivendell 管理中心</p>
        <form onSubmit={submit} className="space-y-5">
          <div>
            <label htmlFor="email" className="mb-2 block text-sm font-medium text-text">電子郵件</label>
            <input id="email" type="email" autoComplete="username" required value={email}
              onChange={(event) => setEmail(event.target.value)}
              className="w-full rounded-sm border border-border-strong bg-surface px-3 py-2.5 text-sm text-text outline-none focus:border-accent" />
          </div>
          <div>
            <label htmlFor="password" className="mb-2 block text-sm font-medium text-text">密碼</label>
            <input id="password" type="password" autoComplete="current-password" required value={password}
              onChange={(event) => setPassword(event.target.value)}
              className="w-full rounded-sm border border-border-strong bg-surface px-3 py-2.5 text-sm text-text outline-none focus:border-accent" />
          </div>
          <p role="alert" className="min-h-4 text-xs text-status-err">{error}</p>
          <button type="submit" disabled={busy}
            className="w-full rounded-sm bg-accent px-4 py-2.5 text-sm font-semibold text-surface transition-colors hover:bg-[#1f3a30] disabled:opacity-60">
            {busy ? "登入中…" : "登入"}
          </button>
        </form>
      </div>
    </div>
  );
}

export default function LoginPage() {
  return <Suspense fallback={null}><LoginForm /></Suspense>;
}
