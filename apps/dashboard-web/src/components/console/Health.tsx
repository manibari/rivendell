"use client";

import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { localTime } from "@/lib/console";
import { HealthErrors, HealthFocus, HealthMetricCard } from "./HealthCards";
import type { HealthMetricKey, HealthPayload } from "./HealthTypes";

type View = { data?: HealthPayload; message?: string };

const SOURCE_LABELS: Record<string, string> = {
  sensors: "系統感測器",
  history: "過去 24 小時紀錄",
  errors: "最近 7 天的錯誤紀錄",
  crashes: "當機紀錄",
};

const METRIC_ORDER: HealthMetricKey[] = ["disk", "memory", "temperature"];

function failedSources(payload: HealthPayload): string[] {
  return Object.entries(payload.sources)
    .filter(([, source]) => !source.ok)
    .map(([key, source]) => source.reason || `讀不到${SOURCE_LABELS[key] ?? "健康資料"}`);
}

function useHealth(): View {
  const [view, setView] = useState<View>({});

  useEffect(() => {
    const controller = new AbortController();
    const init = { signal: controller.signal, cache: "no-store" as const };
    let pending = false;
    let due = 0;

    async function read(force = false) {
      if (pending || document.hidden || (!force && Date.now() < due)) return;
      pending = true;
      due = Date.now() + 60000;
      try {
        const data = await apiFetch<HealthPayload>("/api/console/health", init);
        if (!controller.signal.aborted) {
          setView({ data });
        }
      } catch (error) {
        if (controller.signal.aborted) return;
        const reason = error instanceof Error ? error.message : "";
        if (/^API (401|403):/.test(reason)) {
          setView({ message: "沒有權限查看這個頁面" });
        } else {
          setView((old) => ({ ...old, message: "讀不到健康資料" }));
        }
      } finally {
        pending = false;
      }
    }

    void read();
    const timer = window.setInterval(() => void read(true), 60000);
    const onVisible = () => void read();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, []);

  return view;
}

export default function Health() {
  const { data, message } = useHealth();
  if (!data) {
    return <p role="status" className="text-sm text-muted">{message || "正在讀取系統健康狀態..."}</p>;
  }

  const warnings = failedSources(data);
  const focusMetric = data.first.metric ? data.metrics[data.first.metric] : null;
  const visibleMetrics = data.first.metric
    ? METRIC_ORDER.filter((metricKey) => metricKey !== data.first.metric)
    : METRIC_ORDER;
  const split = data.first.over_limit && visibleMetrics.length === 2 && data.sources.sensors?.ok === true;
  const cardColumns = split ? "lg:grid-cols-1" : visibleMetrics.length === 3 ? "lg:grid-cols-3" : "";
  const heading = data.over_limit_count > 0 ? `${data.over_limit_count} 件要處理` : "系統健康";

  return (
    <div className="min-w-0 space-y-3 text-sm tabular-nums [overflow-wrap:anywhere]">
      <header className="flex flex-wrap items-end justify-between gap-2 pb-1">
        <h1 className="text-[26px] leading-tight font-semibold tracking-tight lg:text-[32px]">{heading}</h1>
        <p className="text-muted">
          過去 24 小時 · {localTime(data.read_at)} 讀取
        </p>
      </header>
      {message && (
        <p role="alert" className="text-muted">
          {message}，更新失敗，顯示上次讀取的資料
        </p>
      )}
      {warnings.map((text) => (
        <p key={text} role="status" className="text-muted">
          {text}
        </p>
      ))}

      <div className={split ? "grid grid-cols-1 gap-3 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]" : "space-y-3"}>
        <HealthFocus first={data.first} focusMetric={focusMetric} split={split} />

        <section
          aria-label="硬體狀態"
          className={`grid grid-cols-1 gap-3 md:grid-cols-2 ${cardColumns}`}
        >
          {visibleMetrics.map((metricKey) => (
            <HealthMetricCard
              key={metricKey}
              metricKey={metricKey}
              metric={data.metrics[metricKey]}
            />
          ))}
        </section>
      </div>

      <HealthErrors
        errors={data.errors}
        errorsSource={data.sources.errors}
        crashesSource={data.sources.crashes}
      />
    </div>
  );
}
