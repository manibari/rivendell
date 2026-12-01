"use client";

import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";

type Agents = { running: number; done: number; failed: number; no_result: number; total: number };
type Session = { name: string | null; session_id: string; status: string; status_since: string | null;
  context_tokens?: number | null; running_tool?: { name: string; detail: string } | null; agents: Agents };
type Run = { ticket: string; executor: string; state: string; session_id: string | null;
  last_event_at: string | null; started_at: string | null; error: string | null };
type Project = { name: string; repo: string; worktrees: { count: number | null }; sessions: Session[]; runs: Run[];
  merges: { sha: string; subject: string; at: string }[]; scheduled_deploy: { last_line: string | null } | null };
type Need = { project: string; reasons?: string[]; reason?: string; session_id?: string;
  ticket?: string; since: string | null };
type Board = { generated_at: string; projects: Project[]; needs_owner: Need[];
  errors: { path: string; reason: string }[] };

const labels: Record<string, string> = {
  busy: "忙碌", shell: "忙碌", waiting: "等待回覆", idle: "閒置",
  running: "執行中", done: "完成", failed: "執行失敗", no_result: "沒有結果",
  long_tool: "工具執行超過 10 分鐘",
};
const card = "min-w-0 rounded-md border p-4 md:p-6";
const border = { borderColor: "var(--border)", background: "var(--surface)" };
const muted = { color: "var(--text-muted)" };

function date(value: string | null | undefined): Date | null {
  if (!value) return null;
  const result = new Date(value);
  return Number.isNaN(result.getTime()) ? null : result;
}

function clock(value: string | null | undefined): string {
  const parsed = date(value);
  return parsed ? parsed.toLocaleTimeString("zh-TW", { hour: "2-digit", minute: "2-digit", hour12: false }) : "—";
}

function age(value: string | null | undefined, now: number): string {
  const parsed = date(value);
  if (!parsed) return "無時間";
  const seconds = Math.max(0, Math.floor((now - parsed.getTime()) / 1000));
  if (seconds < 60) return "剛剛";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分鐘前`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小時前`;
  return `${Math.floor(seconds / 86400)} 天前`;
}

function Status({ value }: { value: string }) {
  const color = value === "failed" || value === "no_result" ? "var(--status-err)"
    : value === "waiting" ? "var(--status-warn)"
    : value === "busy" || value === "shell" || value === "running" ? "var(--status-ok)"
    : "var(--text-muted)";
  return <span className="shrink-0 rounded-sm border px-1.5 py-0.5 text-xs" style={{ color, borderColor: color }}>
    {labels[value] ?? value}
  </span>;
}

function SessionRow({ session, now }: { session: Session; now: number }) {
  const parts = (["running", "done", "failed", "no_result"] as const)
    .filter((state) => session.agents?.[state])
    .map((state) => `${labels[state]} ${session.agents[state]}`);
  return <div className="min-w-0 border-t py-3 first:border-t-0" style={{ borderColor: "var(--border)" }}>
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-sm">
      <span className="min-w-0 max-w-full truncate font-medium" title={session.name || session.session_id}>
        {session.name || session.session_id}</span>
      <Status value={session.status} />
      <span style={muted}>自 {clock(session.status_since)}</span>
      {session.context_tokens != null && <span style={muted}>
        {Math.round(session.context_tokens / 10000)} 萬 tokens</span>}
    </div>
    {session.running_tool && <p className="mt-1 truncate text-xs" style={muted}
      title={`${session.running_tool.name} ${session.running_tool.detail}`}>
      {session.running_tool.name} {session.running_tool.detail}</p>}
    {session.agents?.total > 0 && <p className="mt-1 text-xs" style={muted}>
      派出 agent {session.agents.total}：{parts.join("・")}</p>}
    <span className="sr-only">{age(session.status_since, now)}</span>
  </div>;
}

function ProjectCard({ project, now }: { project: Project; now: number }) {
  const ordered = [...project.sessions].sort((a, b) =>
    ({ busy: 0, shell: 0, waiting: 1, idle: 2 }[a.status] ?? 3) -
    ({ busy: 0, shell: 0, waiting: 1, idle: 2 }[b.status] ?? 3));
  const old = ordered.filter((s) => s.status === "idle" &&
    date(s.status_since) && now - date(s.status_since)!.getTime() > 86400000);
  const visible = ordered.filter((s) => !old.includes(s));
  const active = project.runs.filter((r) => r.state !== "done")
    .sort((a, b) => (b.started_at ?? "").localeCompare(a.started_at ?? ""));
  const done = project.runs.filter((r) => r.state === "done")
    .sort((a, b) => (b.started_at ?? "").localeCompare(a.started_at ?? ""));
  const shown = [...active, ...done].slice(0, 8);
  const hiddenDone = done.length - shown.filter((r) => r.state === "done").length;
  return <section className={card} style={border}>
    <header className="flex min-w-0 flex-wrap items-baseline gap-x-4 gap-y-1">
      <h2 className="min-w-0 break-words text-lg font-medium">{project.name}</h2>
      <span className="text-xs" style={muted}>工作樹 {project.worktrees.count ?? "—"}</span>
      <span className="text-xs" style={muted}>工作階段 {project.sessions.length}</span>
    </header>
    {project.sessions.length > 0 && <div className="mt-4">
      <h3 className="mb-2 text-xs font-medium" style={muted}>工作階段</h3>
      {visible.map((session) => <SessionRow key={session.session_id} session={session} now={now} />)}
      {old.length > 0 && <details className="border-t py-3 text-sm" style={{ borderColor: "var(--border)" }}>
        <summary className="cursor-pointer" style={muted}>另有 {old.length} 個閒置超過一天的 session</summary>
        {old.map((session) => <SessionRow key={session.session_id} session={session} now={now} />)}
      </details>}
    </div>}
    {project.runs.length > 0 && <div className="mt-4 min-w-0">
      <h3 className="mb-2 text-xs font-medium" style={muted}>執行任務</h3>
      {shown.map((run, index) => <div key={`${run.ticket}-${index}`} className="min-w-0 border-t py-2 text-sm"
        style={{ borderColor: "var(--border)" }}>
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
          <span className="min-w-0 max-w-full truncate font-medium" title={run.ticket}>{run.ticket}</span>
          <span style={muted}>{run.executor}</span><Status value={run.state} />
          {run.session_id && <span className="font-mono text-xs" style={muted}>{run.session_id}</span>}
          <span className="text-xs" style={muted}>{age(run.last_event_at ?? run.started_at, now)}</span>
        </div>
        {run.state === "failed" && run.error && <p className="mt-1 truncate text-xs"
          style={{ color: "var(--status-err)" }} title={run.error}>{run.error}</p>}
      </div>)}
      {hiddenDone > 0 && <p className="pt-2 text-xs" style={muted}>另有 {hiddenDone} 個已完成</p>}
    </div>}
    {project.merges.length > 0 && <div className="mt-4 min-w-0">
      <h3 className="mb-2 text-xs font-medium" style={muted}>最近合併</h3>
      {project.merges.slice(0, 5).map((merge) => <div key={`${merge.sha}-${merge.at}`}
        className="flex min-w-0 items-baseline gap-2 py-1 text-xs">
        <span className="shrink-0 font-mono">{merge.sha}</span>
        <span className="min-w-0 flex-1 truncate" title={merge.subject}>{merge.subject}</span>
        <span className="shrink-0" style={muted}>{age(merge.at, now)}</span>
      </div>)}
    </div>}
    {project.scheduled_deploy && <div className="mt-4 min-w-0 text-xs">
      <h3 className="mb-1 font-medium" style={muted}>排程部署</h3>
      <p className="truncate" title={project.scheduled_deploy.last_line ?? ""}>
        {project.scheduled_deploy.last_line || "—"}</p>
    </div>}
  </section>;
}

export default function LivePage() {
  const [board, setBoard] = useState<Board | null>(null);
  const [stale, setStale] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const load = useCallback(() => {
    apiFetch<Board>("/api/live").then((value) => { setBoard(value); setStale(false); setNow(Date.now()); })
      .catch(() => setStale(true));
  }, []);
  useEffect(() => {
    load();
    const timer = window.setInterval(load, 15000);
    return () => window.clearInterval(timer);
  }, [load]);
  const time = board?.generated_at ? new Date(board.generated_at).toLocaleTimeString("zh-TW", { hour12: false }) : "—";
  return <main className="min-w-0 space-y-5" style={{ color: "var(--text)" }}>
    <header className="flex flex-wrap items-baseline justify-between gap-2">
      <h1 className="text-[28px] font-medium tracking-tight">即時開發</h1>
      {board && <span className="font-mono text-xs" style={muted}>資料時間 {time}</span>}
    </header>
    {stale && <p className="text-sm" style={{ color: "var(--status-err)" }}>
      {board ? `無法更新，顯示 ${time} 的資料` : "無法更新資料"}</p>}
    {!board ? <p className="text-sm" style={muted}>載入中…</p> : <>
      <section className={card} style={border}>
        <h2 className="mb-3 text-lg font-medium">需要處理</h2>
        {board.needs_owner.length === 0 ? <p className="text-sm" style={muted}>目前沒有需要處理的事</p>
          : board.needs_owner.map((need, index) => <div key={index}
            className="flex min-w-0 flex-wrap gap-x-3 gap-y-1 border-t py-2 text-sm"
            style={{ borderColor: "var(--border)" }}>
            <span className="min-w-0 break-words font-medium">{need.project}</span>
            <span style={muted}>
              {(need.reasons ?? [need.reason ?? ""]).map((reason) => labels[reason] ?? reason).join("、")}</span>
            <span className="min-w-0 max-w-full truncate font-mono" title={need.session_id ?? need.ticket}>
              {need.session_id ?? need.ticket}</span>
            <span style={muted}>{age(need.since, now)}</span>
          </div>)}
      </section>
      {board.projects.length === 0 ? <p className="text-sm" style={muted}>目前沒有進行中的開發</p>
        : board.projects.map((project) => <ProjectCard key={project.repo ?? project.name}
          project={project} now={now} />)}
      {board.errors.map((error, index) => <p key={index} className="min-w-0 break-all text-sm"
        style={{ color: "var(--status-err)" }}>無法讀取：{error.path}（{error.reason}）</p>)}
    </>}
  </main>;
}
