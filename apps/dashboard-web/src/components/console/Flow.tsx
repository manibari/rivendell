import { ClosedTickets } from "./ClosedTickets";
import Link from "next/link";
import { Talk, WrongHost } from "./Talk";
import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowDown, ArrowRight } from "lucide-react";
import { consoleRequest, DashboardRequired, localTime, Need, Board, Card, gates, versions, Part, parts, states } from "@/lib/console";
import { CardList, moreStyle, Ticket, useFollowing } from "./Tickets";

type Props = { board: Board; base: string; cards: Card[] };
const grid = (part: Part) => part.gates.length === 5 ? "xl:grid-cols-5" : "xl:grid-cols-3";

function Metrics({ board, cards, base }: Props) {
  const waiting = cards.filter(card => card.state19 === "等你");
  const first = waiting[0];
  const change = board.opened_7d == null || board.closed_7d == null ? null : board.opened_7d - board.closed_7d;
  const panel = "grid min-w-0 content-start gap-1 rounded-2xl bg-surface px-3 py-2.5 lg:px-[18px] lg:py-3.5 lg:text-[15px]";
  const value = "text-[32px] leading-none font-semibold tabular-nums text-accent lg:text-[44px]";
  return <section aria-label="票數" className="grid grid-cols-3 gap-2 lg:gap-3">
    <div className={panel}>還沒做完<b className={value}>{cards.length}</b>
      <span className="text-[13px] text-muted">{change == null ? "讀不到本週變化" :
        change === 0 ? "這週沒變" : `這週${change > 0 ? "多" : "少"} ${Math.abs(change)} 張`}</span>
    </div>
    {first ? <Link href={base + "/card/" + first.number} className={panel + " ring-2 ring-inset ring-status-warn"}>
      等你處理<b className={value + " text-[color-mix(in_srgb,var(--status-warn)_58%,black)]"}>{waiting.length}</b>
      <span className="line-clamp-2 text-[13px] font-semibold">{first.zh || first.title}</span>
    </Link> : <div className={panel}>等你處理<b className={value}>0</b><span className="text-[13px] text-muted">不用做什麼</span></div>}
    <div className={panel}>這週做完<b className={value}>{board.done_7d ?? "—"}</b>
      <span className="text-[13px] text-muted">{versions(board).at(-1) ?? "版本沒有紀錄"}</span>
    </div>
  </section>;
}

export function Badge({ number, active, owner }: { number: number; active?: boolean; owner?: boolean }) {
  return <span className={`inline-grid size-[26px] shrink-0 place-items-center rounded-full text-[13px] font-semibold ${owner ? "bg-status-warn text-text" : active ? "bg-accent text-white" : "bg-accent/15 text-text"}`}>{number}</span>;
}

function GatePreview({ board, number, base, cards, path }: Props & { number: number; path: string }) {
  const owner = cards.some(card => card.state19 === "等你");
  const active = cards.some(card => card.state19 === "處理中");
  const style = owner ? "border-status-warn bg-status-warn/15"
    : cards.length || (number === 19 && board.closed?.length) ? "border-accent/35 bg-surface" : "border-dashed border-accent/30 text-muted";
  return <section data-gate={number} className={`relative grid min-w-0 content-start gap-2 rounded-xl border p-2.5 ${style}`}>
    {!parts.some(part => part.gates[0] === number) &&
      <ArrowRight aria-hidden className="absolute -top-[40px] left-1/2 size-8 -translate-x-1/2 rotate-90 text-accent xl:top-[18px] xl:-left-[22px] xl:rotate-0" strokeWidth={3} />}
    <Link href={path} className="flex min-h-11 flex-wrap items-center gap-1.5 rounded-lg px-1 text-base hover:bg-accent-bg">
      <Badge number={number} active={active} owner={owner} />
      <b>{gates[number - 1].name}</b>
      {number !== 1 && (number !== 19 || cards.length > 0) && <strong className="ml-auto text-[22px] tabular-nums">{cards.length}</strong>}
    </Link>
    {number === 19 ? <ClosedTickets board={board} base={base} path={path} /> : <>
      {number === 1 ? <p>還沒有紀錄</p> : !cards.length ? <p>現在沒有票</p> : null}
      {cards.slice(0, 2).map(card => <Ticket key={card.number} card={card} base={base} />)}
      {cards.length > 2 && <Link href={path} className={moreStyle}>
        還有 {cards.length - 2} 張<span className="block font-normal text-muted">點開看</span>
      </Link>}
    </>}
  </section>;
}

export function Overview({ board, cards, base }: Props) {
  const { ids } = useFollowing(base);
  const followed = [...cards, ...(board.closed ?? [])].filter(c => ids.includes(c.number));
  return <>
    <Metrics board={board} cards={cards} base={base} />
    {!!followed.length && <section aria-label="你在追蹤">
      <h2 className="mb-2 text-base font-semibold">你在追蹤</h2>
      <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5">
        {followed.map(card => <Ticket key={card.number} card={card} base={base} showGate />)}
      </div>
    </section>}
    <div>{parts.map((part, i) => {
      const path = base + "/" + part.slug;
      const list = cards.filter(card => part.gates.includes(card.gate));
      return <div key={part.slug}>
        {i > 0 && <ArrowDown aria-hidden className="mx-auto h-[58px] w-11 text-accent" strokeWidth={3} />}
        <section className="overflow-hidden rounded-2xl border-2 border-accent/15 bg-accent-bg">
          <Link className="flex items-center gap-3 bg-accent px-3.5 py-2.5 text-white hover:underline" href={path}>
            <h2 className="shrink-0 text-lg font-semibold">{part.name}</h2>
            {part.unit}<strong className="ml-auto text-[22px]">{list.length}</strong>
          </Link>
          <div className={"grid gap-[46px] p-3 xl:gap-[42px] " + grid(part)}>
            {part.gates.map(number => <GatePreview board={board} key={number} number={number} base={base}
              path={path + "#g" + number} cards={list.filter(c => c.gate === number)} />)}
          </div>
        </section>
      </div>;
    })}</div>
  </>;
}

function Column({ board, number, cards, base }: Props & { number: number }) {
  const gate = gates[number - 1];
  return <section id={"g" + number} className="grid min-w-0 scroll-mt-20 content-start gap-2.5 rounded-2xl border-2 border-accent/20 bg-surface p-3 target:border-accent">
    <h2 className="flex flex-wrap items-center gap-2 text-[17px] font-semibold">
      <Badge number={number} active />{gate.name}
      {number !== 1 && (number !== 19 || cards.length > 0) && <strong className="ml-auto text-[22px] text-accent">{cards.length}</strong>}
    </h2>
    {number !== 1 && (number !== 19 || cards.length > 0) && <p className="flex flex-wrap gap-x-3 gap-y-1">
      {Object.entries(states).map(([state, label]) => {
        const count = cards.filter(c => c.state19 === state).length;
        if (!count && state !== "處理中") return null;
        return <span key={state}>{label} <b>{count}</b></span>;
      })}
    </p>}
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-2.5 gap-y-1 rounded-[10px] bg-accent-bg px-2.5 py-2 [&_dt]:font-semibold [&_dt]:text-accent">
      <dt>誰做</dt><dd>{gate.who}</dd><dt>過關</dt><dd>{gate.pass}</dd><dt>不過</dt><dd>{gate.fail}</dd>
    </dl>
    {gate.manual && <p className="text-[13px] text-muted">程式還沒做</p>}
    {cards.length ? <CardList cards={cards} base={base} /> : number !== 19 && <p className="text-muted">{number === 1 ? "還沒有紀錄" : "現在沒有票"}</p>}
    {number === 19 && <ClosedTickets board={board} base={base} />}
  </section>;
}

export function PartView({ board, part, cards, base, project }: Props & { part: Part; project: string }) {
  useEffect(() => {
    document.getElementById(location.hash.slice(1))?.scrollIntoView();
  }, []);
  const waiting = cards.filter(c => c.state19 === "等你");
  return <>
    {part.slug === "need" && <Needs project={project} />}
    {part.slug === "need" && !!waiting.length && <section>
      <h2 className="mb-2 text-lg font-semibold">等你處理</h2>
      <CardList cards={waiting} base={base} showGate />
    </section>}
    <div className={"grid gap-3 md:grid-cols-2 " + grid(part)}>
      {part.gates.map(number => <Column board={board} key={number} number={number} base={base}
        cards={cards.filter(c => c.gate === number)} />)}
    </div>
  </>;
}

const action = "min-h-11 rounded-xl px-3 font-semibold text-accent hover:bg-accent-bg disabled:opacity-60";

function Needs({ project }: { project: string }) {
  const path = encodeURIComponent(project) + "/needs";
  const [needs, setNeeds] = useState<Need[]>([]);
  const [active, setActive] = useState("");
  const [confirm, setConfirm] = useState("");
  const [expanded, setExpanded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [wrong, setWrong] = useState("");
  const [error, setError] = useState("");
  const [failed, setFailed] = useState(false);
  const opener = useRef<HTMLButtonElement | null>(null);
  const createButton = useRef<HTMLButtonElement>(null);
  const request = useRef(0);

  const refresh = useCallback(async () => {
    const seq = ++request.current;
    try {
      const rows = await consoleRequest<Need[]>(path);
      if (!Array.isArray(rows)) throw new Error("讀不到需求");
      if (seq === request.current) {
        setNeeds(rows);
        setFailed(false);
      }
    } catch {
      if (seq === request.current) setFailed(true);
    }
  }, [path]);

  useEffect(() => {
    const initial = window.setTimeout(refresh, 0);
    const poll = window.setInterval(() => { if (!document.hidden) void refresh(); }, 15000);
    return () => {
      clearTimeout(initial);
      clearInterval(poll);
    };
  }, [refresh]);

  function open(id: string, button: HTMLButtonElement) {
    opener.current = button;
    setConfirm("");
    setActive(id);
  }

  async function change(id?: string) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      if (id) {
        const result = await consoleRequest<{ stopped: boolean }>(path + "/" + id + "/close", {});
        if (!result.stopped) setError("需求已結束，但無法確認 Claude Code 是否已停止");
        if (active === id) setActive("");
        setNeeds(rows => rows.filter(row => row.id !== id));
        setConfirm("");
      } else {
        const result = await consoleRequest<{ id: string }>(path, {});
        open(result.id, createButton.current!);
      }
    } catch (e) {
      if (e instanceof DashboardRequired) setWrong(e.origin);
      else setError(id ? "無法確認需求是否已結束" : "無法確認需求是否已建立");
    } finally {
      setBusy(false);
      void refresh();
    }
  }

  const selected = needs.find(row => row.id === active);
  return <section aria-label="需求對話" className="min-w-0 space-y-2">
    <button ref={createButton} disabled={busy} onClick={event => {
      if (event.detail < 2) void change();
    }} className="min-h-11 rounded-xl bg-accent px-4 font-semibold text-white disabled:opacity-60">說新的事</button>
    {wrong && <WrongHost origin={wrong} />}
    {error && <p role="alert">{error}</p>}
    {active && <Talk key={active} project={project} target={{ need: active }} onChange={refresh}
      title={"需求助理" + (selected?.started_at ? " · " + localTime(selected.started_at) : "")}
      onClose={() => {
        setActive("");
        (opener.current?.isConnected ? opener.current : createButton.current)?.focus();
        void refresh();
      }} />}
    {failed && <p role="alert">讀不到需求清單<button className={action} onClick={refresh}>再試一次</button></p>}
    <ul className="divide-y divide-border">
      {(expanded ? needs : needs.slice(0, 3)).map(row =>
        <li key={row.id} className="flex flex-wrap items-center gap-x-2 py-1">
          <span className="mr-auto tabular-nums">
            {row.started_at ? <time dateTime={row.started_at}>{localTime(row.started_at)}</time> : "開始時間不詳"}
            <span className="ml-3">{row.status}</span>
          </span>
          {confirm === row.id ? <>
            <span>要結束這段需求對話並停止程式嗎？</span>
            <button disabled={busy} className={action} onClick={() => setConfirm("")}>取消</button>
            <button disabled={busy} className={action} onClick={() => change(row.id)}>確認結束</button>
          </> : <>
            <button disabled={busy} className={action} aria-expanded={active === row.id}
              onClick={event => open(row.id, event.currentTarget)}>接著談</button>
            <button disabled={busy} className={action} onClick={() => setConfirm(row.id)}>結束</button>
          </>}
        </li>)}
    </ul>
    {needs.length > 3 && <button className={action} aria-expanded={expanded}
      onClick={() => setExpanded(!expanded)}>{expanded ? "收起清單" : `顯示全部 ${needs.length} 筆需求`}</button>}
  </section>;
}
