"use client";

import Link from "next/link";
import { useState } from "react";
import { localTime } from "@/lib/console";
import { HealthChart } from "./HealthChart";
import {
  formatMetricValue,
  isOverLimit,
  metricStatusLabel,
  type HealthErrorRow,
  type HealthFirst,
  type HealthMetric,
  type HealthMetricKey,
  type HealthSource,
} from "./HealthTypes";

const INITIAL_ERROR_LIMIT = 5;

export function HealthFocus({
  first,
  focusMetric,
  split,
}: {
  first: HealthFirst;
  focusMetric: HealthMetric | null;
  split: boolean;
}) {
  const warn = first.over_limit;
  const focusDetail =
    focusMetric?.detail &&
    !first.summary.includes(focusMetric.detail) &&
    !first.title.includes(focusMetric.detail)
      ? focusMetric.detail
      : null;
  return (
    <section
      aria-label="先處理哪一件"
      data-over-limit={warn ? "true" : "false"}
      className="grid min-w-0 items-center rounded-[20px] bg-[color-mix(in_srgb,var(--accent)_65%,black)] p-[22px] text-accent-bg lg:p-7"
    >
      <div className={focusMetric ? `grid min-w-0 items-center gap-5 ${split ? "xl:grid-cols-2" : "lg:grid-cols-2"}` : "space-y-2"}>
        <div className="min-w-0 space-y-2 text-base">
          {warn && <p className="text-sm font-semibold text-status-warn">先處理這件</p>}
          <h2 className="text-2xl font-semibold tracking-tight text-white xl:text-3xl">{first.title}</h2>
          <p className="leading-relaxed">{first.summary}</p>
          {focusDetail && <p className="text-sm text-accent-bg tabular-nums">{focusDetail}</p>}
          <div className="pt-2">
            <Link
              href={first.href}
              className="inline-flex min-h-11 items-center rounded-xl bg-surface px-5 text-sm font-semibold text-accent transition-colors hover:bg-accent-bg"
            >
              {first.action_label}
            </Link>
          </div>
        </div>
        {focusMetric && (
          <div className="min-w-0">
            <HealthChart
              label={focusMetric.label}
              series={focusMetric.series}
              unit={focusMetric.unit}
              limit={focusMetric.limit}
              criticalLimit={focusMetric.critical_limit}
              limitLabel={focusMetric.limit_label}
              overLimit={warn}
              dark
              height={116}
            />
          </div>
        )}
      </div>
    </section>
  );
}

export function HealthMetricCard({
  metricKey,
  metric,
}: {
  metricKey: HealthMetricKey;
  metric: HealthMetric;
}) {
  const warn = isOverLimit(metric.status);
  const statusText = metricStatusLabel(metricKey, metric.status);
  const valueText = formatMetricValue(metricKey, metric);
  return (
    <Link
      href={metric.href}
      data-metric={metricKey}
      data-status={metric.status}
      className={`block min-w-0 rounded-2xl bg-surface p-4 transition-colors hover:bg-surface-2/40 sm:p-5 ${
        warn ? "border-2 border-status-warn" : "border border-border"
      }`}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-base font-semibold text-text">{metric.label}</h2>
        <span className={`text-sm font-medium tabular-nums ${warn ? "text-status-warn" : "text-muted"}`}>
          {metric.value === null ? "讀不到" : `${valueText}，${statusText}`}
        </span>
      </div>
      <p className="mt-1 mb-3 text-xs text-muted tabular-nums">
        {metric.detail || (metric.value === null ? "目前無法讀取感測器" : "過去 24 小時紀錄")}
      </p>
      <HealthChart
        label={metric.label}
        series={metric.series}
        unit={metric.unit}
        limit={metric.limit}
        criticalLimit={metric.critical_limit}
        limitLabel={metric.limit_label}
        overLimit={warn}
        height={76}
      />
    </Link>
  );
}

export function HealthErrors({
  errors,
  errorsSource,
  crashesSource,
}: {
  errors: HealthErrorRow[] | null;
  errorsSource?: HealthSource;
  crashesSource?: HealthSource;
}) {
  const [expanded, setExpanded] = useState(false);
  const issues: string[] = [];
  if (errorsSource && !errorsSource.ok) {
    issues.push(errorsSource.reason || "讀不到最近 7 天的錯誤紀錄");
  } else if (errors === null) {
    issues.push("讀不到最近 7 天的錯誤紀錄");
  }
  if (crashesSource && !crashesSource.ok) {
    issues.push(crashesSource.reason || "讀不到當機紀錄");
  }
  const rows = errors ?? [];
  const visible = expanded ? rows : rows.slice(0, INITIAL_ERROR_LIMIT);
  const hasMore = rows.length > INITIAL_ERROR_LIMIT && !expanded;

  return (
    <section aria-label="最近 7 天的當機與錯誤" className="rounded-2xl border border-border bg-surface p-5">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-base font-semibold text-text">最近 7 天的當機與錯誤</h2>
        <Link href="/ops/health/errors" className="text-sm font-medium text-accent hover:underline">
          看全部紀錄
        </Link>
      </div>
      {issues.map((reason) => (
        <p key={reason} role="status" className={`text-sm text-muted ${rows.length > 0 ? "mb-2" : ""}`}>
          {reason}
        </p>
      ))}
      {rows.length === 0 && issues.length === 0 ? (
        <p className="text-sm text-muted">沒有</p>
      ) : rows.length > 0 ? (
        <>
          <ul className="divide-y divide-border">
            {visible.map((row, index) => (
              <li key={`${row.kind ?? "error"}-${row.at}-${index}`}>
                <Link
                  href={row.href}
                  className="flex flex-col gap-1 py-3 transition-colors hover:bg-surface-2 sm:flex-row sm:items-baseline sm:gap-4"
                >
                  <time dateTime={row.at} className="shrink-0 font-mono text-xs text-muted tabular-nums sm:text-sm">
                    {localTime(row.at)}
                  </time>
                  <div className="min-w-0 flex-1">
                    <p className="text-sm text-text [overflow-wrap:anywhere]">{row.reason}</p>
                    {row.name && (
                      <p
                        className={`mt-0.5 text-xs text-muted [overflow-wrap:anywhere] ${
                          row.kind === "jetsam" ? "" : "font-mono"
                        }`}
                      >
                        {row.name}
                      </p>
                    )}
                  </div>
                </Link>
              </li>
            ))}
          </ul>
          {hasMore && (
            <button
              type="button"
              onClick={() => setExpanded(true)}
              className="mt-3 inline-flex min-h-10 items-center rounded-xl border border-border px-4 text-sm font-medium text-accent transition-colors hover:bg-surface-2"
            >
              看更多
            </button>
          )}
        </>
      ) : null}
    </section>
  );
}
