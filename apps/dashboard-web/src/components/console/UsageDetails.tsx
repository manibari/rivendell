import { useState } from "react";
import { gates } from "@/lib/console";

type Project = { name: string; total: number; claude: number; codex: number; gemini: number; other: number };
type Ticket = {
  id: string; title: string | null; gate: number | null;
  href: string | null; runs: number; tokens: number | null;
};

const providers = [
  ["claude", "Claude", "bg-accent"],
  ["codex", "Codex", "bg-accent-soft/70"],
  ["gemini", "Gemini", "bg-accent/20"],
  ["other", "其他", "bg-neutral-400"],
] as const;

function tokens(n: number) {
  if (n >= 100000000) return (n / 100000000).toFixed(1) + " 億";
  if (n >= 10000) return (n / 10000).toLocaleString("zh-TW", { maximumFractionDigits: 1 }) + " 萬";
  return n.toLocaleString("zh-TW");
}

const panel = "space-y-4 rounded-2xl border border-border bg-surface p-4";
const header = "flex flex-wrap items-center justify-between gap-3";

export function Projects({ data }: { data: { rows: Project[]; gemini_usd: number } }) {
  const digits = data.gemini_usd < 10 ? 2 : 0;
  const cost = data.gemini_usd.toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
  const series = providers.filter(([key]) => key !== "other" || data.rows.some(row => row.other));
  const max = Math.max(1, ...data.rows.map(row => row.total));
  return <section className={panel}>
    <div className={header}>
      <h2 className="text-base font-semibold">各專案這週用了多少 token</h2>
      <div className="flex flex-wrap gap-3 text-[13px] text-muted">
        {series.map(([key, name, color]) => <span key={key} className="flex items-center gap-1.5">
          <span className={"size-3 rounded-sm " + color} />{name}
        </span>)}
      </div>
    </div>
    <div className="grid gap-3">
      {!data.rows.length && <p>沒有紀錄</p>}
      {data.rows.map((row, index) => {
        const detail = series.map(([key, name]) => name + " " + row[key].toLocaleString("zh-TW")).join("、");
        return <details key={index}>
          <summary className="grid cursor-pointer grid-cols-[min(32%,112px)_minmax(0,1fr)_74px] items-center gap-2.5 hover:text-accent">
            <span>{row.name}</span>
            <span className="flex h-[26px] gap-0.5" role="img" aria-label={detail} title={detail}>
              {series.map(([key, , color]) => row[key] > 0 && <span key={key}
                style={{ width: row[key] / max * 100 + "%" }}
                className={"min-w-[3px] rounded " + color} />)}
            </span>
            <b className="text-right">{tokens(row.total)}</b>
          </summary>
          <p className="mt-2 text-muted">{detail}，合計 {row.total.toLocaleString("zh-TW")}</p>
        </details>;
      })}
    </div>
    <p className="text-[13px] text-muted">
      只計輸入和輸出，不另加快取。Claude 和 Codex 是訂閱制，只看額度。Gemini 沒有上限，這週照價目表約 US${cost}
    </p>
  </section>;
}

export function Tickets({ data }: { data: { rows: Ticket[]; missing: number; broken: number; unsplit?: number } }) {
  const [more, setMore] = useState(false);
  return <section className={panel}>
    <div className={header}>
      <h2 className="text-base font-semibold">最花 token 的票</h2>
      <span className="text-[13px] text-muted">寫程式、審查、驗收都算</span>
    </div>
    {!data.rows.length && <p>沒有紀錄</p>}
    <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,220px),1fr))] gap-2.5">
      {data.rows.slice(0, more ? 12 : 4).map((row, i) => {
        const body = <>
          <b className="text-[13px] text-accent">{row.id}</b>
          {row.title && <strong className="text-base">{row.title}</strong>}
          <b className="text-[22px] leading-tight">{row.tokens === null ? "沒有紀錄" : tokens(row.tokens)}</b>
          <span>{row.runs} 次{row.gate && "，第 " + row.gate + " 關 " + (gates[row.gate - 1]?.name || "")}</span>
        </>;
        const card = "grid content-start gap-1 rounded-xl border-l-4 border-accent/20 bg-accent/[.06] px-3 py-2.5";
        return row.href ? <a key={i} href={row.href} className={card + " hover:bg-accent-bg"}>{body}</a>
          : <div key={i} className={card}>{body}</div>;
      })}
    </div>
    {data.rows.length > 4 && <button className="min-h-11 rounded-lg border border-strong px-4 font-semibold text-accent"
      aria-expanded={more} onClick={() => setMore(!more)}>{more ? "收起" : "看更多"}</button>}
    <p className="text-[13px] text-muted">不含 Claude 自己的對話。
      {data.missing > 0 && `另有 ${data.missing} 次派工沒有寫票號，沒算在上面。`}
      {!!data.unsplit && `另有 ${data.unsplit} 次派工只有 token 總數，無法扣除快取，沒算在上面。`}
      {data.broken > 0 && data.broken + " 筆派工紀錄讀不到。"}</p>
  </section>;
}
