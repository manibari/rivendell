"use client";

import { useState } from "react";
import { localTime } from "@/lib/console";
import type { HealthPoint } from "./HealthTypes";

const MAX_POINTS = 120;
const CHART_W = 300;

function formatPointValue(value: number, unit: string): string {
  if (unit === "%") return `${Math.round(value)}%`;
  return `${value.toFixed(1)}${unit}`;
}

export function HealthChart({
  label,
  series,
  unit,
  limit,
  criticalLimit = null,
  limitLabel,
  overLimit,
  dark = false,
  height = 84,
}: {
  label: string;
  series: HealthPoint[] | null;
  unit: string;
  limit: number | null;
  criticalLimit?: number | null;
  limitLabel: string | null;
  overLimit: boolean;
  dark?: boolean;
  height?: number;
}) {
  const [hoverIndex, setHoverIndex] = useState<number | null>(null);

  if (series === null) {
    return (
      <div
        className={`flex items-center justify-center rounded-xl text-xs ${
          dark ? "bg-surface/10 text-accent-bg" : "bg-surface-2 text-muted"
        }`}
        style={{ height }}
      >
        讀不到過去 24 小時紀錄
      </div>
    );
  }

  const capped = series.length > MAX_POINTS ? series.slice(-MAX_POINTS) : series;
  const validPoints = capped
    .map((point, index) => ({ ...point, index }))
    .filter((point): point is { ts: number; value: number; index: number } => point.value !== null);

  if (validPoints.length === 0) {
    return (
      <div
        className={`flex items-center justify-center rounded-xl text-xs ${
          dark ? "bg-surface/10 text-accent-bg" : "bg-surface-2 text-muted"
        }`}
        style={{ height }}
      >
        過去 24 小時沒有紀錄
      </div>
    );
  }

  const values = validPoints.map((point) => point.value);
  const limits = [limit, criticalLimit].filter((item): item is number => item !== null && item !== undefined);
  const rawMin = Math.min(...values, ...limits);
  const rawMax = Math.max(...values, ...limits);
  const lo = unit === "%" ? Math.max(0, Math.floor(rawMin - 8)) : Math.floor(rawMin - 5);
  const hi = unit === "%" ? Math.min(100, Math.ceil(rawMax + 8)) : Math.ceil(rawMax + 5);
  const span = hi - lo || 1;
  const padY = 6;
  const totalSlots = Math.max(capped.length - 1, 1);

  const coordX = (index: number) => (capped.length === 1 ? CHART_W / 2 : (index / totalSlots) * CHART_W);
  const coordY = (val: number) => padY + (1 - (val - lo) / span) * (height - padY * 2);

  const segments: { ts: number; value: number; index: number }[][] = [];
  let current: { ts: number; value: number; index: number }[] = [];
  for (let index = 0; index < capped.length; index += 1) {
    const entry = capped[index];
    if (entry.value === null) {
      if (current.length) {
        segments.push(current);
        current = [];
      }
    } else {
      current.push({ ts: entry.ts, value: entry.value, index });
    }
  }
  if (current.length) segments.push(current);

  const stroke = overLimit ? "var(--status-warn)" : dark ? "#d1ddd5" : "var(--accent-soft)";
  const dashColor = dark ? "rgba(255,255,255,0.72)" : "var(--border-strong)";

  const pickNearest = (clientX: number, rect: DOMRect) => {
    const ratio = rect.width > 0 ? (clientX - rect.left) / rect.width : 0;
    const targetSlot = Math.max(0, Math.min(totalSlots, ratio * totalSlots));
    let nearest = validPoints[0];
    let bestDist = Math.abs(nearest.index - targetSlot);
    for (const candidate of validPoints) {
      const dist = Math.abs(candidate.index - targetSlot);
      if (dist < bestDist) {
        bestDist = dist;
        nearest = candidate;
      }
    }
    setHoverIndex(nearest.index);
  };

  const hovered = hoverIndex === null ? null : validPoints.find((point) => point.index === hoverIndex) ?? null;

  return (
    <div className="min-w-0">
      <svg
        viewBox={`0 0 ${CHART_W} ${height}`}
        width="100%"
        height={height}
        preserveAspectRatio="none"
        role="img"
        aria-label={`${label}過去 24 小時走勢`}
        className="block w-full cursor-crosshair"
        onMouseMove={(event) => pickNearest(event.clientX, event.currentTarget.getBoundingClientRect())}
        onPointerMove={(event) => pickNearest(event.clientX, event.currentTarget.getBoundingClientRect())}
        onMouseLeave={() => setHoverIndex(null)}
      >
        {limit !== null && (
          <line
            x1={0}
            x2={CHART_W}
            y1={coordY(limit)}
            y2={coordY(limit)}
            stroke={dashColor}
            strokeDasharray="4 4"
            strokeWidth={1.2}
            vectorEffect="non-scaling-stroke"
          />
        )}
        {criticalLimit !== null && criticalLimit !== undefined && criticalLimit !== limit && (
          <line
            x1={0}
            x2={CHART_W}
            y1={coordY(criticalLimit)}
            y2={coordY(criticalLimit)}
            stroke={dashColor}
            strokeDasharray="2 3"
            strokeWidth={1.2}
            vectorEffect="non-scaling-stroke"
          />
        )}
        {segments.map((segment, segIndex) => {
          const linePath = segment
            .map((point, ptIndex) => `${ptIndex ? "L" : "M"}${coordX(point.index).toFixed(1)},${coordY(point.value).toFixed(1)}`)
            .join(" ");
          const firstX = coordX(segment[0].index).toFixed(1);
          const lastX = coordX(segment[segment.length - 1].index).toFixed(1);
          const areaPath = `${linePath} L${lastX},${height} L${firstX},${height} Z`;
          return (
            <g key={segIndex}>
              {segment.length > 1 && <path d={areaPath} fill={stroke} fillOpacity={0.18} />}
              {segment.length > 1 ? (
                <path
                  d={linePath}
                  fill="none"
                  stroke={stroke}
                  strokeWidth={2.2}
                  strokeLinejoin="round"
                  vectorEffect="non-scaling-stroke"
                />
              ) : (
                <circle cx={coordX(segment[0].index)} cy={coordY(segment[0].value)} r={3} fill={stroke} />
              )}
            </g>
          );
        })}
        {hovered && (
          <line
            x1={coordX(hovered.index)}
            x2={coordX(hovered.index)}
            y1={0}
            y2={height}
            stroke={dashColor}
            strokeWidth={1}
            vectorEffect="non-scaling-stroke"
          />
        )}
      </svg>
      <div
        className={`mt-1.5 flex min-h-5 items-center justify-between gap-2 text-xs tabular-nums ${
          dark ? "text-accent-bg" : "text-muted"
        }`}
      >
        <span>
          {hovered
            ? `${localTime(new Date(hovered.ts * 1000).toISOString())} · ${formatPointValue(hovered.value, unit)}`
            : limitLabel
              ? `虛線是${limitLabel}`
              : "過去 24 小時"}
        </span>
        {!hovered && validPoints.length > 0 && (
          <span>
            {formatPointValue(Math.min(...values), unit)}–{formatPointValue(Math.max(...values), unit)}
          </span>
        )}
      </div>
    </div>
  );
}
