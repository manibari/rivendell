"use client";

import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { Projects, Tickets } from "./UsageDetails";

type Account = {
  name: string; provider: string; left: number | null; reset: number | null;
  urgent: boolean; reset_since_read: boolean;
  end: number | null; blocked: boolean; rank: number | null; pace: number | null;
};
type Data = {
  summary: string; start: string; today: string; accounts: Account[] | null;
  projects: React.ComponentProps<typeof Projects>["data"] | null;
  tickets: React.ComponentProps<typeof Tickets>["data"] | null;
  sources: Record<string, { ok: boolean; reason: string }>;
};

function useUsage() {
  const [view, setView] = useState<{ data?: Data; message?: string }>({});
  useEffect(() => {
    const controller = new AbortController();
    let pending = false;
    let due = 0;
    async function read(force = false) {
      if (pending || document.hidden || (!force && Date.now() < due)) return;
      pending = true;
      due = Date.now() + 60000;
      try {
        const data = await apiFetch<Data>("/api/console/usage", {
          signal: controller.signal, cache: "no-store",
        });
        if (!controller.signal.aborted) setView({ data });
      } catch (error) {
        if (controller.signal.aborted) return;
        if (error instanceof Error && /^API (401|403):/.test(error.message)) {
          setView({ message: "沒有權限查看用量" });
        } else {
          setView(old => ({ ...old, message: old.data ? "讀不到最新用量，顯示上次資料" : "讀不到用量" }));
        }
      } finally {
        pending = false;
      }
    }
    void read();
    const timer = window.setInterval(() => read(true), 60000);
    const visible = () => read();
    document.addEventListener("visibilitychange", visible);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", visible);
    };
  }, []);
  return view;
}

function day(date: string) {
  return date.slice(5).split("-").map(Number).join("/");
}

const taipei = "Asia/Taipei";
const calendar = new Intl.DateTimeFormat("sv-SE", { timeZone: taipei });
const weekday = new Intl.DateTimeFormat("zh-TW", { timeZone: taipei, weekday: "short" });
const clock = new Intl.DateTimeFormat("zh-TW", {
  timeZone: taipei, hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

function time(seconds: number) {
  const date = new Date(seconds * 1000);
  const now = Date.now();
  const target = calendar.format(date);
  const hour = clock.format(date);
  if (target === calendar.format(now)) return "今天 " + hour;
  if (target === calendar.format(now + 86400000)) return "明天 " + hour;
  return day(target) + "（" + weekday.format(date) + "）" + hour;
}

function reset(a: Account) {
  if (a.reset_since_read) return "已重置，還沒開始用";
  return a.reset ? time(a.reset) + " 重置" : "讀不到重置時間";
}

function Quota({ rows, summary }: { rows: Account[]; summary: string }) {
  const first = rows.find(a => a.urgent);
  const next = rows.filter(a => a.provider === first?.provider && a !== first && a.rank !== null &&
    a.left !== null && !a.urgent).sort((a, b) => Number(a.rank) - Number(b.rank))[0];
  return <section className="grid items-center gap-5 rounded-[20px] bg-[color-mix(in_srgb,var(--accent)_65%,black)] p-[22px] text-accent-bg lg:grid-cols-2 lg:p-7">
    <div className="space-y-2 text-base">
      {first ? <>
        <p className="text-sm font-semibold text-status-warn">先處理這件</p>
        <h2 className="text-2xl font-semibold tracking-tight text-white xl:text-3xl">
          {first.name} {first.blocked ? "額度已用完" : "只剩 " + first.left?.toFixed(0) + "%"}
        </h2>
        <p>{!first.blocked && first.end ? "照現在的速度，" + time(first.end) + " 用完，" : ""}{reset(first)}</p>
        {next ? <p>建議改用 {next.name}，還有 {next.left?.toFixed(0)}%</p>
          : !first.blocked && first.pace ? <p>建議每天用量控制在 {first.pace}% 以內</p> : null}
      </> : <h2 className="text-2xl font-semibold text-white">{summary}</h2>}
    </div>
    <div className="grid gap-3.5">
      {rows.map(a => <div key={a.name} className="space-y-1.5">
        <div className="flex flex-wrap justify-between gap-x-2">
          <b className={a.urgent ? "text-status-warn" : "text-white"}>{a.name}</b>
          {a.left === null ? <span>讀不到</span> :
            <span>剩 <b className={a.urgent ? "text-status-warn" : "text-white"}>{a.left.toFixed(0)}%</b>，{reset(a)}</span>}
        </div>
        {!a.urgent && a.end !== null && <p>照現在的速度，{time(a.end)} 用完</p>}
        {a.left !== null && <div role="img" aria-label={a.name + " 用了 " + Number((100 - a.left).toFixed(2)) + "%"}
          className="h-3 rounded-full bg-white/15">
          <div className={"h-full rounded-full " + (a.urgent ? "bg-status-warn" : "bg-accent-bg/90")}
            style={{ width: 100 - a.left + "%", minWidth: a.left < 100 ? 3 : 0 }} />
        </div>}
      </div>)}
    </div>
  </section>;
}

export default function Usage() {
  const { data, message } = useUsage();
  if (!data) return <p role="status">{message || "正在讀取用量"}</p>;
  const { summary } = data;
  return <div className="min-w-0 space-y-3 text-sm tabular-nums [overflow-wrap:anywhere]">
    <header className="flex flex-wrap items-end justify-between gap-2 pb-1">
      <h1 className="text-[26px] leading-tight font-semibold tracking-tight lg:text-[32px]">{summary}</h1>
      <p className="text-muted">這週，{day(data.start)} 到 {day(data.today)}</p>
    </header>
    {message && <p role="status">{message}</p>}
    {Object.entries(data.sources).map(([key, s]) => !s.ok && <p key={key} role="status">{s.reason}</p>)}
    {data.accounts && (data.accounts.length ? <Quota rows={data.accounts} summary={summary} /> : <p>帳號額度沒有紀錄</p>)}
    {data.projects && <Projects data={data.projects} />}
    {data.tickets && <Tickets data={data.tickets} />}
  </div>;
}
