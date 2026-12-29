import { useRef, useState } from "react";
import { Talk } from "./Talk";
import Link from "next/link";
import { Detail, duration, gates, localTime, parts, resultText } from "@/lib/console";
import { Badge } from "./Flow";
import { useFollowing } from "./Tickets";

const panel = "min-w-0 rounded-2xl bg-accent-bg p-3.5";
const pill = "inline-flex min-h-11 items-center rounded-xl bg-accent-bg px-3.5 font-semibold text-accent hover:ring-1 hover:ring-accent";

function Times({ card }: { card: Extract<Detail, { time: unknown }> }) {
  const { open_minutes, here_minutes, longest } = card.time;
  const name = (g: number) => `第 ${g} 關 ${gates[g - 1].name}`;
  return <section aria-label="時間" className={panel + " grid grid-cols-[repeat(auto-fit,minmax(min(100%,150px),1fr))] gap-x-6 gap-y-3 [&_b]:block [&_b]:text-2xl [&_span]:text-[13px] [&_span]:text-muted"}>
    <div>開票到現在<b>{duration(open_minutes)}</b>
      {card.created_at && <span>{localTime(card.created_at)} 開票</span>}</div>
    <div>在這一關<b>{duration(here_minutes)}</b><span>{name(card.gate)}</span></div>
    <div>花最久的一關<b>{duration(longest?.minutes ?? null)}</b>
      {longest && <span>{name(longest.gate)}</span>}</div>
  </section>;
}

function Progress({ card }: { card: Detail }) {
  const passed = new Map(card.history.filter(r => r.result === "pass").map(row => [row.gate, row]));
  return <section className={panel}>
    <h2 className="mb-2 text-base font-semibold">19 關走到哪　<span className="text-[13px] text-muted">右邊是完成的時間</span></h2>
    <ol>{gates.map(({ number, name }) => {
      const current = number === card.gate;
      const row = passed.get(number);
      return <li key={number} className={`grid grid-cols-[26px_auto_minmax(0,1fr)] items-center gap-2 py-[3px] ${current ? "font-semibold" : row ? "" : "text-muted"}`}>
        <Badge number={number} active={current || !!row} owner={current && "state19" in card && card.state19 === "等你"} />
        {name}
        <span className="text-right text-[13px]">
          {current && "closed_at" in card && <time>{localTime(card.closed_at)}</time>}
          {current && "time" in card && <span className="block">{card.state19}　{duration(card.time.here_minutes)}</span>}
          {current && "closed_at" in card ? null : row ? <>{current ? "上一輪過了" : "過了"} <time>{localTime(row.at)}</time>
            <span className="block">{row.who} {row.model}</span></>
            : number < card.gate ? "沒有紀錄" : ""}
        </span>
      </li>;
    })}</ol>
  </section>;
}

function History({ card }: { card: Detail }) {
  return <section className={panel}>
    <h2 className="mb-2 text-base font-semibold">走過的紀錄</h2>
    {!card.history.length && <p>還沒有紀錄</p>}
    <ol>{[...card.history].reverse().map((row, i) =>
      <li key={i} className="grid grid-cols-2 items-center gap-2 border-t border-accent/20 py-2.5 lg:grid-cols-[110px_110px_48px_1fr_2fr_80px]">
        <time className="text-muted">{localTime(row.at)}</time>
        <b>{row.gate} {gates[row.gate - 1].name}</b>
        <span className="w-fit rounded-md bg-accent px-2 text-xs leading-5 text-white">{resultText(row)}</span>
        <span>{row.who}　<span className="text-muted">{row.model}</span></span>
        <span className="col-span-2 lg:col-span-1">{row.note}</span>
        <span className="text-muted lg:text-right">{row.elapsed_minutes != null && duration(row.elapsed_minutes)}</span>
      </li>)}</ol>
    <p className="mt-2 text-[13px] text-muted">右邊是離上一筆多久，做的時間和等的時間都算</p>
  </section>;
}

const facts = "grid grid-cols-[auto_minmax(0,1fr)] gap-x-3.5 gap-y-1.5 text-[15px] [&_dt]:font-semibold [&_dt]:text-accent";

export function CardView({ card, base, project }: { card: Detail; base: string; project: string }) {
  const [talk, setTalk] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const { ids, toggle, error } = useFollowing(base);
  const version = card.history.findLast(row => row.gate === 15)?.note;
  const following = ids.includes(card.number);
  const gate = gates[card.gate - 1];
  const part = parts.find(p => p.gates.includes(card.gate))!;
  return <article className="space-y-3">
    <div className="flex flex-wrap items-center gap-3">
      <Link href={base + "/" + part.slug + "#g" + card.gate} className={pill}>‹ {part.name.slice(2)}</Link>
      <h2 className="flex min-w-0 flex-[1_1_220px] flex-wrap gap-x-3 text-xl font-semibold">
        <span>{card.id}</span><span className="line-clamp-2">{("zh" in card && card.zh) || card.title}</span>
      </h2>
      <button className={pill + " aria-pressed:bg-accent/20"} aria-pressed={following} onClick={() => toggle(card.number)}>
        {following ? "追蹤中" : "追蹤這張"}
      </button>
      {error && <span role="alert">瀏覽器無法儲存追蹤清單</span>}
      <a className={pill} href={card.url}>GitHub</a>
    </div>
    {"time" in card && <Times card={card} />}
    <div className="grid items-start gap-3 lg:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
      <section className={panel}>
        {"closed_at" in card ? <>
          <h2 className="text-[28px] font-semibold text-accent">結案了</h2>
          <time dateTime={card.closed_at}>{localTime(card.closed_at)}</time>
          <dl className={facts + " mt-3"}>
            <dt>從開票到結案</dt><dd>{duration(card.open_minutes)}</dd>
            {version && <><dt>版本</dt><dd>{version}</dd></>}
          </dl>
        </> : <>
          <h2 className="text-base font-semibold">第 {card.gate} 關　{gate.name}</h2>
          <p className="my-3 text-[28px] font-semibold text-accent">
            <span className={card.state19 === "等你" ? "rounded-lg bg-status-warn px-2 text-text" : ""}>{card.state19}</span>
            <span className="ml-3 text-sm">第 {card.round19} 輪</span>
          </p>
          <dl className={facts}>
            <dt>誰</dt><dd>{card.person || gate.who} {card.model}</dd>
            <dt>現在</dt><dd>{card.why}</dd>
            <dt>過關</dt><dd>{gate.pass}</dd><dt>不過</dt><dd>{gate.fail}</dd>
            <dt>分支</dt><dd><code>{card.branch || "沒有紀錄"}</code></dd>
            {card.pr && <><dt>合併請求</dt><dd><a href={card.pr.url} className="underline">PR #{card.pr.number}</a></dd></>}
          </dl>
        </>}
        <a href={card.url} className={pill + " mt-4 border border-accent/30"}>到 GitHub 看這張票</a>
        <button ref={trigger} className="mt-3 block min-h-11 rounded-xl bg-accent px-4 font-semibold text-white"
          aria-expanded={talk} onClick={() => setTalk(true)}>跟需求助理談這張票</button>
      </section>
      <Progress card={card} />
    </div>
    {talk && <Talk project={project} target={{ issue: card.number }} title={card.id + " · 需求助理"}
      onClose={() => { setTalk(false); trigger.current?.focus(); }} />}
    <History card={card} />
  </article>;
}
