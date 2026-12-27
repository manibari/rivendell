import Link from "next/link";
import { memo, useEffect, useState } from "react";
import { Card, Closed, duration, gates, localTime, resultText } from "@/lib/console";

export function useFollowing(base: string) {
  const key = "console:follow:" + base;
  const [ids, setIds] = useState<number[]>(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(key) || "[]");
      return Array.isArray(saved) ? saved.filter(Number.isInteger) : [];
    } catch {
      return [];
    }
  });
  const [error, setError] = useState(false);
  function toggle(number: number) {
    const next = ids.includes(number) ? ids.filter(id => id !== number) : [...ids, number];
    try {
      localStorage.setItem(key, JSON.stringify(next));
      setIds(next);
      setError(false);
    } catch {
      setError(true);
    }
  }
  return { ids, toggle, error };
}

export const Ticket = memo(function Ticket({ card, base, showGate, defer }: {
  card: Card | Closed; base: string; showGate?: boolean; defer?: boolean;
}) {
  const active = "state19" in card && card.state19 === "處理中";
  const owner = "state19" in card && card.state19 === "等你";
  return <Link prefetch={false} href={base + "/card/" + card.number}
    className={`grid min-w-0 content-start gap-0.5 rounded-[10px] border border-l-[5px] bg-surface px-3 py-2.5 shadow-sm hover:ring-2 hover:ring-accent ${defer ? "[content-visibility:auto] [contain-intrinsic-size:auto_110px]" : ""} ${owner ? "border-status-warn" : active ? "border-accent/40 border-l-accent" : "border-accent/35 border-l-accent-soft"}`}>
    {"closed_at" in card ? <>
      <span className="flex flex-wrap items-center justify-between gap-1 text-[13px]">
        <b className="text-accent">{card.id}</b>
        <span className="rounded-md bg-surface-2 px-1.5 text-xs leading-5">結案</span>
      </span>
      <strong className="line-clamp-2 text-[15px]">{card.title}</strong>
      <time dateTime={card.closed_at} className="text-[13px] text-muted">{localTime(card.closed_at)} 結案</time>
    </> : <OpenTicket card={card} showGate={showGate} active={active} owner={owner} />}
  </Link>;
});

function OpenTicket({ card, showGate, active, owner }: {
  card: Card; showGate?: boolean; active: boolean; owner: boolean;
}) {
  const gate = gates[card.gate - 1];
  return <>
    <span className="flex flex-wrap items-center justify-between gap-1 text-[13px]">
      <b className="text-accent">{card.id}</b>
      <span className={`rounded-md px-1.5 text-xs leading-5 ${owner ? "bg-status-warn" : active ? "bg-accent text-white motion-safe:animate-[pulse_2s_ease-in-out_1]" : "bg-surface-2"}`}>
        {card.state19}{card.round19 > 1 && `，第 ${card.round19} 輪`}
      </span>
    </span>
    <strong className="line-clamp-2 text-[15px]">{card.zh || card.title}</strong>
    {showGate && <>
      <span className="my-1 h-2 rounded-full bg-accent/15"><span className="block h-full rounded-full bg-accent" style={{ width: card.gate / gates.length * 100 + "%" }} /></span>
      <span>第 {card.gate} 關 <b className="text-accent">{gate.name}</b></span>
    </>}
    {showGate && card.last ? <span>{localTime(card.last.at)} {gates[card.last.gate - 1].name}{resultText(card.last)}</span>
      : <span>{active && <b className="mr-1 text-accent">{card.person || gate.who}</b>}{card.why}</span>}
    <span className="text-[13px] text-muted">這關 {duration(card.time.here_minutes)}</span>
  </>;
}

export const moreStyle = "mr-2 mb-2 block shadow-[4px_4px_0_-1px_white,4px_4px_0_0_var(--accent-soft),8px_8px_0_-1px_white,8px_8px_0_0_var(--accent-soft)] rounded-[10px] border border-l-4 border-accent/40 bg-surface px-3 py-2.5 text-left font-semibold hover:ring-2 hover:ring-accent";

export function CardList({ cards, base, showGate }: { cards: (Card | Closed)[]; base: string; showGate?: boolean }) {
  const [limit, setLimit] = useState(6);
  useEffect(() => {
    if (limit <= 6 || limit >= cards.length) return;
    const frame = requestAnimationFrame(() => setLimit(n => n + 36));
    return () => cancelAnimationFrame(frame);
  }, [limit, cards.length]);
  return <div className="grid min-w-0 gap-2">
    {cards.slice(0, limit).map((card, index) => <Ticket key={card.number} card={card}
      base={base} showGate={showGate} defer={cards.length > 42 && index >= 6} />)}
    {limit === 6 && cards.length > limit && <button className={moreStyle} onClick={() => setLimit(42)}>
      還有 {cards.length - limit} 張
    </button>}
  </div>;
}
