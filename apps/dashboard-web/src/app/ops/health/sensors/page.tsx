"use client";

import { useEffect, useRef, useState } from "react";
import { apiFetch, type MetricsHistory, type SensorsData } from "@/lib/api";
import type { Trend } from "@/components/Sparkline";
import BatteryPanel from "@/components/sensors/BatteryPanel";
import CpuCores from "@/components/sensors/CpuCores";
import GpuPanel from "@/components/sensors/GpuPanel";
import HistoryPanel from "@/components/sensors/HistoryPanel";
import LaptopMap from "@/components/sensors/LaptopMap";
import { card, heat, RawList, Rows, Section, Tile } from "@/components/sensors/ui";

// System monitor (exelban/stats parity): live readings every POLL_SEC with
// in-page trend lines, plus persisted history from the metrics collector
// (agents/registry/metrics-collector.md) that keeps recording when this page
// is closed.
//
// The tile trend lines cover the last WINDOW_MIN minutes of wall-clock time.
// They are seeded from the collector's store on mount, so opening the page
// (or coming back to it) shows the past window at once instead of an empty
// line that refills from zero (2026-09-27, Peter: 不要新切換就要重跑).
const POLL_SEC = 2;
const WINDOW_MIN = 15;
const WINDOW_MS = WINDOW_MIN * 60 * 1000;

type Ok = Extract<SensorsData, { status: "ok" }>;
type Series = Record<string, Trend>;
const EMPTY: Trend = { v: [], t: [] };

function points(d: Ok): Record<string, number> {
  const p: Record<string, number> = {};
  for (const g of d.temperatures.groups) p[`t:${g.id}`] = g.avg;
  for (const x of [...d.power.system, ...d.power.components]) p[`p:${x.id}`] = x.watts;
  for (const f of d.fans) p[`f:${f.id}`] = f.rpm;
  for (const c of d.cpu.clusters) for (const core of c.cores) if (core.active !== null) p[`c:${core.id}`] = core.active;
  if (d.cpu.total_active !== null) p["cpu"] = d.cpu.total_active;
  if (d.gpu.device_util !== null) p["gpu"] = d.gpu.device_util;
  if (d.battery.status === "ok" && d.battery.battery_watts !== null) p["b:w"] = d.battery.battery_watts;
  if (d.memory.status === "ok") {
    if (d.memory.used_bytes !== null) p["mem.used"] = d.memory.used_bytes / 1024 ** 3;
    p["mem.available_pct"] = d.memory.available_percent;
    if (d.memory.compressed_bytes !== null) p["mem.compressed"] = d.memory.compressed_bytes / 1024 ** 3;
    if (d.memory.swap_used_bytes !== null) p["mem.swap"] = d.memory.swap_used_bytes / 1024 ** 3;
  }
  if (d.disk?.status === "ok") {
    p["disk.available"] = d.disk.available_bytes / 1024 ** 3;
    p["disk.used_pct"] = d.disk.used_percent;
  }
  return p;
}

// Collector store key (platform/monitoring/system/history.py flatten) → tile key.
function seriesKey(historyKey: string): string | null {
  const capacityKeys: Record<string, string> = {
    "mem.used_gib": "mem.used", "mem.available_pct": "mem.available_pct",
    "mem.compressed_gib": "mem.compressed", "mem.swap_gib": "mem.swap",
    "disk.available_gib": "disk.available", "disk.used_pct": "disk.used_pct",
  };
  if (capacityKeys[historyKey]) return capacityKeys[historyKey];
  if (historyKey === "cpu.total") return "cpu";
  if (historyKey === "gpu.util") return "gpu";
  const m = /^(temp|power|fan|core)\.([^.]+)$/.exec(historyKey);
  if (m) return `${m[1][0]}:${m[2]}`;
  if (historyKey === "bat.w") return "b:w";
  return null;
}

// Persisted history → one Trend per tile key, nulls dropped, epoch s → ms.
function seedFromHistory(h: MetricsHistory): Series {
  const out: Series = {};
  if (h.status === "unavailable") return out;
  for (const [hk, vals] of Object.entries(h.avg)) {
    const k = seriesKey(hk);
    if (!k) continue;
    const v: number[] = [];
    const t: number[] = [];
    vals.forEach((x, i) => { if (x !== null) { v.push(x); t.push(h.ts[i] * 1000); } });
    if (v.length) out[k] = { v, t };
  }
  return out;
}

function trimWindow(tr: Trend, now: number): Trend {
  const cut = now - WINDOW_MS;
  let i = 0;
  while (i < tr.t.length && tr.t[i] < cut) i++;
  return i ? { v: tr.v.slice(i), t: tr.t.slice(i) } : tr;
}

export default function SensorsPage() {
  const [data, setData] = useState<SensorsData | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [series, setSeries] = useState<Series>({});
  const busy = useRef(false);

  useEffect(() => {
    let alive = true;
    // Seed the window from the collector store; live points already gathered
    // before this arrives stay in front, history fills in behind them.
    apiFetch<MetricsHistory>(`/api/health/metrics/history?range=${WINDOW_MIN}m&points=${WINDOW_MIN * 12}`)
      .then((h) => {
        if (!alive) return;
        const seed = seedFromHistory(h);
        setSeries((prev) => {
          const next: Series = { ...prev };
          for (const [k, tr] of Object.entries(seed)) {
            const live = prev[k] ?? EMPTY;
            const firstLive = live.t[0] ?? Infinity;
            const keep = tr.t.filter((x) => x < firstLive).length;
            next[k] = { v: [...tr.v.slice(0, keep), ...live.v], t: [...tr.t.slice(0, keep), ...live.t] };
          }
          return next;
        });
      })
      .catch(() => { /* live polling still works without the seed */ });

    const tick = async () => {
      if (busy.current || document.hidden) return;
      busy.current = true;
      try {
        const d = await apiFetch<SensorsData>("/api/health/sensors");
        if (!alive) return;
        setData(d);
        setErr(null);
        if (d.status === "ok") {
          const point = points(d);
          setSeries((prev) => {
            const next: Series = {};
            const now = Date.now();
            for (const [k, v] of Object.entries(point)) {
              const old = prev[k] ?? EMPTY;
              next[k] = trimWindow({ v: [...old.v, v], t: [...old.t, now] }, now);
            }
            return next;
          });
        }
      } catch (e) {
        if (alive) setErr((e as Error).message);
      } finally {
        busy.current = false;
      }
    };
    tick();
    const id = setInterval(tick, POLL_SEC * 1000);
    return () => { alive = false; clearInterval(id); };
  }, []);

  return (
    <div>
      <h1 className="mb-1 tracking-tight" style={{ fontSize: 28, fontWeight: 500, color: "var(--text)", letterSpacing: "-0.02em" }}>
        系統監控
      </h1>
      <p className="mb-5 font-mono text-[11px]" style={{ color: "var(--text-subtle)" }}>
        即時每 {POLL_SEC} 秒更新 · 走勢線顯示最近 {WINDOW_MIN} 分鐘（含背景每 5 秒記錄的歷史，換頁回來不歸零）
      </p>

      {err && <p style={{ color: "var(--status-err)" }}>API 錯誤：{err}</p>}
      {!err && !data && <p style={{ color: "var(--text-muted)" }}>載入中...</p>}
      {data?.status === "unavailable" && (
        <div className="p-6" style={card}>
          <p style={{ color: "var(--status-warn)" }}>● 感測器無法讀取</p>
          <p className="mt-1 font-mono text-xs" style={{ color: "var(--text-muted)" }}>{data.error}</p>
        </div>
      )}
      {data?.status === "ok" && <Readings d={data} series={series} />}
    </div>
  );
}

function Readings({ d, series }: { d: Ok; series: Series }) {
  const groups = Object.fromEntries(d.temperatures.groups.map((g) => [g.id, g]));
  const tempLimits = { warn_c: d.temperatures.warn_c, critical_c: d.temperatures.critical_c };
  const sys = d.power.system.find((p) => p.id === "PSTR");
  const bat = d.battery.status === "ok" ? d.battery : null;
  const mem = d.memory.status === "ok" ? d.memory : null;
  const gib = (bytes: number | null | undefined) => bytes == null ? null : bytes / 1024 ** 3;
  const memoryUnavailable = d.memory.status === "unavailable" ? d.memory.error : "—";
  const disk = d.disk?.status === "ok" ? d.disk : null;
  const diskUnavailable = d.disk?.status === "unavailable" ? d.disk.error : "—";
  const diskFlags = {
    normal: { label: "容量正常", color: "var(--status-ok)" },
    warn: { label: "容量偏高", color: "var(--status-warn)" },
    critical: { label: "容量危急", color: "var(--status-err)" },
  };
  const pressureFlags: Record<string, { label: string; color: string }> = {
    normal: { label: "壓力正常", color: "var(--status-ok)" },
    warn: { label: "壓力偏高", color: "var(--status-warn)" },
    critical: { label: "壓力危急", color: "var(--status-err)" },
  };
  const pressureFlag = mem && (pressureFlags[mem.pressure_level ?? ""] ?? { label: "壓力未判讀", color: "var(--text-muted)" });
  return (
    <>
      <div className="grid gap-3" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(200px, 1fr))" }}>
        <Tile title="CPU 使用率" value={d.cpu.total_active} unit="%" digits={0}
          sub={`${d.cpu.core_count} 核平均`} series={series["cpu"] ?? EMPTY} />
        <Tile title="GPU 使用率" value={d.gpu.device_util} unit="%" digits={0}
          sub={`${d.gpu.core_count ?? "?"} 核 · ${d.gpu.watts?.toFixed(2) ?? "—"} W`} series={series["gpu"] ?? EMPTY} />
        {groups.cpu && <Tile title="CPU 溫度" value={groups.cpu.avg} unit="°C"
          sub={`最高 ${groups.cpu.max}°C`} series={series["t:cpu"] ?? EMPTY} flag={heat(groups.cpu.max, tempLimits)} />}
        {groups.memory && <Tile title="記憶體溫度" value={groups.memory.avg} unit="°C"
          sub={`最高 ${groups.memory.max}°C`} series={series["t:memory"] ?? EMPTY} flag={heat(groups.memory.max, tempLimits)} />}
        {sys && <Tile title="系統總功耗" value={sys.watts} unit="W" series={series["p:PSTR"] ?? EMPTY} />}
        {bat && <Tile title="電池" value={bat.percent} unit="%" digits={0}
          sub={bat.state_label} />}
        <Tile title="RAM 已用" value={gib(mem?.used_bytes)} unit="GiB" digits={1}
          sub={mem ? `共 ${gib(mem.total_bytes)?.toFixed(1) ?? "—"} GiB` : memoryUnavailable}
          series={series["mem.used"] ?? EMPTY} />
        <Tile title="RAM 可用率" value={mem?.available_percent ?? null} unit="%" digits={0}
          sub={mem ? `${gib(mem.available_bytes)?.toFixed(1) ?? "—"} GiB 可用` : memoryUnavailable}
          series={series["mem.available_pct"] ?? EMPTY} flag={pressureFlag} />
        <Tile title="記憶體壓縮" value={gib(mem?.compressed_bytes)} unit="GiB" digits={1}
          sub={mem ? "壓縮器目前佔用" : memoryUnavailable}
          series={series["mem.compressed"] ?? EMPTY} />
        <Tile title="Swap 已用" value={gib(mem?.swap_used_bytes)} unit="GiB" digits={1}
          sub={mem?.swap_total_bytes != null ? `總量 ${gib(mem.swap_total_bytes)?.toFixed(1)} GiB` : mem ? "系統未回報 swap 用量" : memoryUnavailable}
          series={series["mem.swap"] ?? EMPTY} />
        <Tile title="磁碟可用" value={gib(disk?.available_bytes)} unit="GiB" digits={1}
          sub={disk ? `共 ${gib(disk.total_bytes)?.toFixed(1)} GiB` : diskUnavailable}
          series={series["disk.available"] ?? EMPTY} />
        <Tile title="磁碟使用率" value={disk?.used_percent ?? null} unit="%" digits={0}
          sub={disk ? `已用 ${gib(disk.used_bytes)?.toFixed(1)} GiB` : diskUnavailable}
          series={series["disk.used_pct"] ?? EMPTY} flag={disk && diskFlags[disk.level]} />
      </div>

      <Section title="機身溫度分布">
        <LaptopMap groups={d.temperatures.groups} fans={d.fans} otherCount={Object.keys(d.temperatures.other).length} limits={tempLimits} />
      </Section>

      <Section title="CPU 每核心" note="使用率 · 頻率 · 功耗">
        <CpuCores clusters={d.cpu.clusters} series={series} />
      </Section>

      <Section title="GPU">
        <GpuPanel gpu={d.gpu} temps={groups.gpu} />
      </Section>

      <Section title="電池">
        <BatteryPanel b={d.battery} systemWatts={sys?.watts ?? null} series={series} />
      </Section>

      <Section title="歷史紀錄">
        <HistoryPanel clusters={d.cpu.clusters} />
      </Section>

      <Section title="溫度明細">
        <Rows head={["部位", "平均", "最高", "感測器"]} rows={d.temperatures.groups.map((g) => {
          const h = heat(g.max, tempLimits);
          return [g.label, `${g.avg}°C`, `${g.max}°C${h ? ` ${h.label}` : ""}`, Object.keys(g.sensors).length];
        })} />
        <RawList title="已分組感測器明細" values={Object.assign({}, ...d.temperatures.groups.map((g) => g.sensors))} unit="°" />
        <RawList title="未分類溫度鍵（原始 SMC 名稱）" values={d.temperatures.other} unit="°" />
      </Section>

      <Section title="風扇">
        {d.fans.length === 0 ? (
          <p className="text-xs" style={{ color: "var(--text-muted)" }}>這台機器沒有回報風扇（FNum = 0）。</p>
        ) : (
          <Rows head={["風扇", "轉速", "目標", "範圍", "模式"]} rows={d.fans.map((f) => [
            `F${f.id}`, `${f.rpm} RPM (${f.percent ?? "—"}%)`, f.target ?? "—", `${f.min ?? "—"}–${f.max ?? "—"}`, f.mode === "auto" ? "自動" : "手動設定",
          ])} />
        )}
      </Section>

      <Section title="功耗明細">
        <Rows head={["來源", "項目", "瓦數"]} rows={[
          ...d.power.system.map((p) => ["SMC", p.label, `${p.watts} W`]),
          ...d.power.components.map((p) => ["IOReport", p.label, `${p.watts} W`]),
          ...Object.entries(d.power.clusters).map(([k, v]) => ["IOReport 叢集", k, `${v} W`]),
        ]} />
        {d.power.energy_error && (
          <p className="mt-2 font-mono text-xs" style={{ color: "var(--status-warn)" }}>● 元件功耗無法讀取：{d.power.energy_error}</p>
        )}
        <RawList title="其他 SMC 功耗鍵（原始名稱）" values={d.power.rails} unit="W" />
      </Section>
    </>
  );
}
