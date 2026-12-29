"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { apiFetch } from "@/lib/api";
import { Board, Card, Closed, Detail, versions, localTime, parts, priority, warnings } from "@/lib/console";
import { Overview, PartView } from "./Flow";
import { CardView } from "./CardView";
import { CardList } from "./Tickets";

type View = { board?: Board; detail?: Detail; message?: string };
type Params = { project: string; part?: string; number?: string };

function cardNumber(board: Board, value: string) {
  const cards = [...board.cards, ...board.closed ?? []];
  if (/^[0-9]+$/.test(value)) return cards.find(c => String(c.number) === value)?.number;
  if (!/^[A-Z][A-Z0-9]*-[0-9]+$/.test(value)) return undefined;
  const matches = cards.filter(c => c.id === value);
  return matches.length === 1 ? matches[0].number : undefined;
}

function useProject(project: string, number?: string) {
  const [view, setView] = useState<View>({});
  useEffect(() => {
    const path = "/api/console/" + encodeURIComponent(project) + "/cards";
    const controller = new AbortController();
    const init = { signal: controller.signal, cache: "no-store" as const };
    let pending = false;
    let due = 0;

    async function read(force = false) {
      if (pending || document.hidden || (!force && Date.now() < due)) return;
      pending = true;
      due = Date.now() + 60000;
      try {
        const board = await apiFetch<Board>(path, init);
        if (!board.sources.issues?.ok || board.sources.court?.ok === false) {
          throw new Error(warnings(board).join("、") || "讀不到 GitHub 的票");
        }
        const issue = number ? cardNumber(board, number) : undefined;
        const detail = issue !== undefined
          ? await apiFetch<Detail>(path + "/" + issue, init) : undefined;
        if (detail && detail.read_at !== board.read_at) throw new Error("票的清單有變動");
        if (!controller.signal.aborted) {
          setView(old => {
            const failed = Object.keys(board.sources).some(key =>
              key !== "closed" && !board.sources[key].ok && old.board?.sources[key]?.ok);
            return failed ? { ...old, message: warnings(board).join("、") } : { board, detail };
          });
        }
      } catch (error) {
        if (controller.signal.aborted) return;
        const reason = error instanceof Error ? error.message : "";
        if (/^API (401|403|404):/.test(reason)) {
          setView({ message: reason.startsWith("API 404") ? "找不到這個專案" : "沒有權限查看這個專案" });
        } else {
          setView(old => ({ ...old, message: /^(讀不到|票的清單)/.test(reason)
            ? reason : "讀不到專案資料" }));
        }
      } finally {
        pending = false;
      }
    }
    void read();
    const timer = window.setInterval(() => read(true), 60000);
    const onVisible = () => read();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [project, number]);
  return view;
}

function Search({ cards, base }: { cards: (Card | Closed)[]; base: string }) {
  const [query, setQuery] = useState("");
  const words = query.trim().toLowerCase().split(/\s+/);
  const matches = query.trim() ? cards.filter(card => {
    const text = `${card.id} #${card.number} ${"zh" in card ? card.zh : ""} ${card.title}`.toLowerCase();
    return words.every(word => text.includes(word));
  }) : [];
  return <div className="relative w-full sm:ml-auto sm:w-[300px]">
    <input type="search" aria-label="找卡片" placeholder="找卡片：票號或標題"
      className="h-11 w-full rounded-[10px] border border-accent-soft bg-surface px-3 text-base"
      value={query} onChange={event => setQuery(event.target.value)}
      onKeyDown={event => { if (event.key === "Escape") setQuery(""); }} />
    {query.trim() && <div className="absolute z-10 mt-1 max-h-[55vh] w-full overflow-y-auto rounded-xl bg-surface p-3 shadow-lg">
      {matches.length ? <CardList key={query} cards={matches} base={base} showGate /> : "找不到這張票"}
    </div>}
  </div>;
}

function ProjectPage({ project, part, number }: Params) {
  const { board, detail, message } = useProject(project, number);
  if (!board) return <p role="status">{message || "正在從 GitHub 讀，第一次約半分鐘"}</p>;
  const base = "/dev/console/" + encodeURIComponent(project);
  const current = parts.find(p => detail ? p.gates.includes(detail.gate) : p.slug === part);
  const cards = [...board.cards].sort((a, b) => priority(a) - priority(b));
  const nav: Pick<typeof parts[number], "slug" | "name" | "gates">[] = [{ slug: "", name: "總覽", gates: [] }, ...parts];
  return <div className="min-w-0 space-y-5 text-sm [overflow-wrap:anywhere]">
    <header className="space-y-3 border-b border-border pb-1">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-semibold tracking-tight">{board.project}</h1>
        {versions(board).map(version => <span key={version} className="rounded-xl border border-border p-2.5 text-accent">
          {version}
        </span>)}
        <span className="text-xs text-muted">{localTime(board.read_at)} 讀取</span>
        <Search cards={[...cards, ...board.closed ?? []]} base={base} />
      </div>
      <nav aria-label="專案流程" className="flex flex-wrap gap-1">
        {nav.map(p => {
          const list = cards.filter(c => p.gates.includes(c.gate));
          return <Link key={p.slug} href={p.slug ? base + "/" + p.slug : base}
            aria-current={(current?.slug ?? "") === p.slug ? "page" : undefined}
            className="flex min-h-11 items-center gap-1.5 rounded-xl px-3 font-semibold hover:bg-accent-bg aria-[current=page]:bg-accent-bg aria-[current=page]:text-accent">
            {p.name}{p.slug && <span className={`rounded-full px-1.5 text-xs ${list.some(c => c.state19 === "等你") ? "bg-status-warn" : "bg-accent/15"}`}>{list.length}</span>}
          </Link>;
        })}
      </nav>
      {message && <p role="alert">{message}，更新失敗，顯示上次讀取的資料</p>}
      {warnings(board).map(text => <p key={text}>{text}</p>)}
    </header>
    {number ? detail ? <CardView project={project} card={detail} base={base} /> : <p>{board.closed === null ? "讀不到結案的票" : "找不到這張票"}</p>
      : part ? current ? <PartView project={project} board={board} part={current} cards={cards} base={base} /> : <p>找不到這個部分</p>
      : <Overview board={board} cards={cards} base={base} />}
  </div>;
}

export default function Project() {
  const params = useParams<Params>();
  return <ProjectPage key={JSON.stringify(params)} {...params} />;
}
