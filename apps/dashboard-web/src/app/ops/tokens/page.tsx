"use client";

import { useEffect, useState } from "react";
import { apiFetch, type FilteredTokensData } from "@/lib/api";
import MetricsRow from "@/components/MetricsRow";
import LiveUsage from "./LiveUsage";
import QuotaPanel from "./QuotaPanel";
import WasteReport from "./WasteReport";
import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  Tooltip,
  Legend,
  ResponsiveContainer,
  CartesianGrid,
} from "recharts";

// Re-color recharts to use our token system. We can't use CSS variables
// directly inside recharts props (it expects literal hex), so we read the
// computed root style at render time.
const ACCENT = "#2d4a3e";
const ACCENT_SOFT = "#5b7a6a";
// Palest step of the sequential-green ramp (DESIGN.md Color rules) — used for the
// context/cache_read mass, which dwarfs real output ~280×, so it must recede.
const CACHE_GREEN = "#d1ddd5";
const BORDER = "#e5e7eb";
const TEXT_SUBTLE = "#9ca3af";
const SURFACE = "#ffffff";

const tableHeader = (label: string, align: "left" | "right" = "left") => (
  <th
    className="px-4 py-2 font-mono text-[10px] uppercase"
    style={{
      color: "var(--text-subtle)",
      letterSpacing: "0.08em",
      textAlign: align,
    }}
  >
    {label}
  </th>
);

const headerRowStyle: React.CSSProperties = {
  background: "var(--surface-2)",
  borderBottom: "1px solid var(--border)",
};

const tableWrap: React.CSSProperties = {
  border: "1px solid var(--border)",
  borderRadius: "var(--radius-md)",
  background: "var(--surface)",
};

const sectionH2: React.CSSProperties = {
  fontSize: 18,
  fontWeight: 500,
  color: "var(--text)",
  letterSpacing: "-0.01em",
};

// Default view = the last 30 days (2026-07-05, Peter): the all-time chart packs
// 90+ daily bars into one row and the x-axis labels collide (破圖). Clearing
// both date fields still shows all-time.
const isoDaysAgo = (days: number) => {
  const d = new Date();
  d.setDate(d.getDate() - days);
  return d.toISOString().slice(0, 10);
};

export default function TokensPage() {
  const [dateStart, setDateStart] = useState(() => isoDaysAgo(30));
  const [dateEnd, setDateEnd] = useState(() => isoDaysAgo(0));
  const [data, setData] = useState<FilteredTokensData | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const clearResults = () => {
    setData(null);
    setErr(null);
  };

  useEffect(() => {
    // The default 30-day view has dates and uses /filtered; clearing both
    // date fields requests the all-time /api/tokens view.
    let endpoint: string;
    if (dateStart || dateEnd) {
      const params = new URLSearchParams();
      if (dateStart) params.set("date_start", dateStart);
      if (dateEnd) params.set("date_end", dateEnd);
      endpoint = `/api/tokens/filtered?${params.toString()}`;
    } else {
      endpoint = `/api/tokens`;
    }
    let active = true;
    apiFetch<FilteredTokensData>(endpoint)
      .then((result) => { if (active) setData(result); })
      .catch((e) => { if (active) setErr(e.message); });
    return () => { active = false; };
  }, [dateStart, dateEnd]);

  const dateInputStyle: React.CSSProperties = {
    background: "var(--surface)",
    border: "1px solid var(--border)",
    color: "var(--text)",
    fontFamily: "var(--font-mono)",
    borderRadius: "var(--radius-sm)",
    padding: "4px 8px",
  };

  const tooltipStyle: React.CSSProperties = {
    background: SURFACE,
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    fontFamily: "var(--font-mono)",
    fontSize: 12,
  };

  return (
    <div>
      <h1
        className="mb-6 tracking-tight"
        style={{
          fontSize: 28,
          fontWeight: 500,
          color: "var(--text)",
          letterSpacing: "-0.02em",
        }}
      >
        Token 用量
      </h1>

      {/* Date filter */}
      <div className="mb-6 flex items-center gap-3 text-sm">
        <label style={{ color: "var(--text-muted)" }}>
          從{" "}
          <input
            type="date"
            value={dateStart}
            onChange={(e) => { clearResults(); setDateStart(e.target.value); }}
            style={dateInputStyle}
          />
        </label>
        <label style={{ color: "var(--text-muted)" }}>
          到{" "}
          <input
            type="date"
            value={dateEnd}
            onChange={(e) => { clearResults(); setDateEnd(e.target.value); }}
            style={dateInputStyle}
          />
        </label>
        {(dateStart || dateEnd) && (
          <button
            onClick={() => {
              clearResults();
              setDateStart("");
              setDateEnd("");
            }}
            className="text-xs hover:underline"
            style={{ color: "var(--accent)" }}
          >
            清除
          </button>
        )}
      </div>

      {data && <><MetricsRow
        metrics={[
          {
            label: "總 Session",
            value: data.total_sessions.toLocaleString(),
          },
          {
            label: "總 Messages",
            value: data.total_messages.toLocaleString(),
          },
          {
            label: "產出 Tokens (in+out)",
            value: data.total_tokens.toLocaleString(),
          },
          {
            label: "Context 重讀 (cache)",
            value: (data.total_cache_tokens ?? 0).toLocaleString(),
          },
          {
            label: "估算花費 (API 等值·非實付)",
            value: `$${data.total_cost_usd.toFixed(2)}`,
          },
        ]}
      />
      {data.sources && (
        <p className="mt-2" style={{ fontSize: 11, color: TEXT_SUBTLE, fontFamily: "monospace" }}>
          合併 Claude Code + Codex + Qwen + Gemini。Claude {data.sources.claude.sessions} sessions ·{" "}
          {data.sources.claude.tokens.toLocaleString()} tokens；Codex {data.sources.codex.sessions} sessions ·{" "}
          {data.sources.codex.tokens.toLocaleString()} tokens · API 等值 ${data.sources.codex.cost_usd.toFixed(2)}
          （實付為 ChatGPT 訂閱費，此為 OpenAI 牌價換算）
          {data.sources.qwen && (
            <>
              ；Qwen {data.sources.qwen.sessions} sessions · {data.sources.qwen.tokens.toLocaleString()} tokens
              （GMI 價格未登錄，花費不計入）
            </>
          )}
          {data.sources.gemini && (
            <>
              ；Gemini {data.sources.gemini.sessions} sessions · {data.sources.gemini.tokens.toLocaleString()} tokens · gateway 價目等值 ${data.sources.gemini.cost_usd.toFixed(2)}（依公司 gateway 公布的單價換算）
            </>
          )}
          。
        </p>
      )}</>}

      <LiveUsage />

      <QuotaPanel />

      <WasteReport />

      {err ? (
        <p style={{ color: "var(--status-err)" }}>錯誤：{err}</p>
      ) : !data ? (
        <p style={{ color: "var(--text-muted)" }}>載入中...</p>
      ) : (<>
      {/* Daily usage chart — recharts re-colored with token palette */}
      {data.daily.length > 0 && (
        <section className="mt-8">
          <h2 className="mb-3" style={sectionH2}>
            每日 Token 吞吐（產出 vs context 重讀）
          </h2>
          <p className="mb-2" style={{ fontSize: 11, color: TEXT_SUBTLE, fontFamily: "monospace" }}>
            雙軸：深綠＝產出 (左軸·百萬)，淺綠＝context 重讀 (右軸·十億)。
            兩者各自刻度，因 context 是產出的 ~280×，不能共用一軸。
          </p>
          <div className="h-64 w-full" style={tableWrap}>
            <ResponsiveContainer width="100%" height={256}>
              <BarChart
                data={data.daily}
                margin={{ top: 16, right: 8, bottom: 16, left: 0 }}
                barGap={1}
              >
                <CartesianGrid stroke={BORDER} strokeDasharray="3 3" />
                <XAxis
                  dataKey="date"
                  tick={{ fontSize: 10, fill: TEXT_SUBTLE, fontFamily: "monospace" }}
                  tickFormatter={(v: string) => v.slice(5)}
                  stroke={BORDER}
                />
                <YAxis
                  yAxisId="out"
                  orientation="left"
                  tick={{ fontSize: 10, fill: ACCENT, fontFamily: "monospace" }}
                  stroke={ACCENT}
                  tickFormatter={(v: number) =>
                    v >= 1e6 ? `${(v / 1e6).toFixed(1)}M` : `${(v / 1e3).toFixed(0)}K`
                  }
                />
                <YAxis
                  yAxisId="cache"
                  orientation="right"
                  tick={{ fontSize: 10, fill: ACCENT_SOFT, fontFamily: "monospace" }}
                  stroke={ACCENT_SOFT}
                  tickFormatter={(v: number) =>
                    v >= 1e9 ? `${(v / 1e9).toFixed(1)}B` : `${(v / 1e6).toFixed(0)}M`
                  }
                />
                <Tooltip
                  contentStyle={tooltipStyle}
                  formatter={(value) => Number(value).toLocaleString()}
                  cursor={{ fill: "var(--surface-2)" }}
                />
                <Legend wrapperStyle={{ fontSize: 11, fontFamily: "monospace" }} />
                {/* Dual-axis grouped (NOT stacked): output and context are ~280×
                    apart, so a shared linear axis buries output as a 1px sliver.
                    Each series rides its own axis — output on the left (millions),
                    context on the right (billions) — so both show real height and
                    you can read the daily work rhythm AND the context mass. */}
                <Bar
                  yAxisId="out"
                  dataKey="tokens_total"
                  fill={ACCENT}
                  name="產出 (in+out) ·左軸"
                  isAnimationActive={false}
                />
                <Bar
                  yAxisId="cache"
                  dataKey="cache_tokens"
                  fill={CACHE_GREEN}
                  name="Context 重讀 (cache) ·右軸"
                  isAnimationActive={false}
                />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </section>
      )}

      {/* Daily cost chart removed 2026-07-19: the $ was fiction for a Max
          flat-fee user (cache_read × opus-default pricing, no per-token bill).
          Dollar figures now survive only as labeled "API 等值·非實付" reference
          columns in the tables below. See the dual-axis throughput chart above
          for the honest daily picture. */}

      {/* Model breakdown */}
      <section className="mt-8">
        <h2 className="mb-3" style={sectionH2}>
          模型用量
        </h2>
        <div className="overflow-x-auto" style={tableWrap}>
          <table className="w-full text-sm">
            <thead>
              <tr style={headerRowStyle}>
                {tableHeader("Model")}
                {tableHeader("來源")}
                {tableHeader("Input", "right")}
                {tableHeader("Output", "right")}
                {tableHeader("Cost", "right")}
              </tr>
            </thead>
            <tbody>
              {data.models.map((m) => (
                <tr
                  key={m.model}
                  style={{ borderBottom: "1px solid var(--border)" }}
                >
                  <td className="px-4 py-2 font-mono text-xs" style={{ color: "var(--text)" }}>
                    {m.model}
                  </td>
                  <td className="px-4 py-2 text-xs" style={{ color: TEXT_SUBTLE }}>
                    {m.source === "codex" ? "Codex" : m.source === "qwen" ? "Qwen (Codex CLI)" : m.source === "gemini" ? "Gemini (Codex CLI)" : "Claude Code"}
                  </td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums" style={{ color: "var(--text)" }}>
                    {m.input_tokens.toLocaleString()}
                  </td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums" style={{ color: "var(--text)" }}>
                    {m.output_tokens.toLocaleString()}
                  </td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums" style={{ color: "var(--text)" }}>
                    ${m.cost_usd.toFixed(4)}
                    {m.billing === "subscription" && (
                      <span style={{ color: TEXT_SUBTLE, fontSize: 10, marginLeft: 4 }}>等值</span>
                    )}
                    {m.billing === "unpriced" && (
                      <span style={{ color: TEXT_SUBTLE, fontSize: 10, marginLeft: 4 }}>未定價</span>
                    )}
                    {m.billing === "gateway" && (
                      <span style={{ color: TEXT_SUBTLE, fontSize: 10, marginLeft: 4 }}>gateway 價目等值</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* Project breakdown */}
      <section className="mt-8">
        <h2 className="mb-3" style={sectionH2}>
          專案用量
        </h2>
        <div className="overflow-x-auto" style={tableWrap}>
          <table className="w-full text-sm">
            <thead>
              <tr style={headerRowStyle}>
                {tableHeader("Project")}
                {tableHeader("Sessions", "right")}
                {tableHeader("Messages", "right")}
                {tableHeader("Tokens", "right")}
                {tableHeader("Context 重讀", "right")}
                {tableHeader("Cost", "right")}
              </tr>
            </thead>
            <tbody>
              {data.projects.map((p) => (
                <tr
                  key={p.project}
                  style={{ borderBottom: "1px solid var(--border)" }}
                >
                  <td className="px-4 py-2 font-medium" style={{ color: "var(--text)" }}>
                    {p.project}
                  </td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums" style={{ color: "var(--text)" }}>
                    {p.sessions}
                  </td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums" style={{ color: "var(--text)" }}>
                    {p.messages.toLocaleString()}
                  </td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums" style={{ color: "var(--text)" }}>
                    {p.tokens_total.toLocaleString()}
                  </td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums" style={{ color: "var(--text)" }}>
                    {(p.cache_tokens ?? 0).toLocaleString()}
                    {data.total_cache_tokens > 0 && (
                      <span className="ml-2 text-xs" style={{ color: "var(--text-subtle)" }}>
                        {(((p.cache_tokens ?? 0) / data.total_cache_tokens) * 100).toFixed(1)}%
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums" style={{ color: "var(--text)" }}>
                    ${p.cost_usd.toFixed(4)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      </>)}
    </div>
  );
}
