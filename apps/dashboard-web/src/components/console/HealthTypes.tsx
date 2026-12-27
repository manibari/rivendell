export type HealthStatus = "normal" | "warn" | "critical" | "unavailable";

export type HealthPoint = {
  ts: number;
  value: number | null;
};

export type HealthMetricKey = "disk" | "memory" | "temperature";

export type HealthMetric = {
  label: string;
  status: HealthStatus;
  value: number | null;
  avg?: number | null;
  max?: number | null;
  group_label?: string | null;
  unit: string;
  detail: string;
  limit: number | null;
  critical_limit: number | null;
  limit_label: string | null;
  href: string;
  series: HealthPoint[] | null;
};

export type HealthFirst = {
  status: HealthStatus;
  over_limit: boolean;
  metric: HealthMetricKey | null;
  title: string;
  summary: string;
  href: string;
  action_label: string;
};

export type HealthErrorRow = {
  kind?: "error" | "jetsam" | "panic";
  name: string;
  at: string;
  reason: string;
  href: string;
};

export type HealthSource = {
  ok: boolean;
  reason: string;
};

export type HealthPayload = {
  read_at: string;
  over_limit_count: number;
  first: HealthFirst;
  metrics: Record<HealthMetricKey, HealthMetric>;
  history: { hours: number; status: "ok" | "empty"; collector_running: boolean } | null;
  errors: HealthErrorRow[] | null;
  sources: Record<string, HealthSource>;
};

export function isOverLimit(status: HealthStatus): boolean {
  return status === "warn" || status === "critical";
}

export function metricStatusLabel(key: HealthMetricKey, status: HealthStatus): string {
  if (status === "unavailable") return "讀不到";
  if (status === "normal") return "正常";
  if (key === "temperature") return status === "critical" ? "過熱" : "偏高";
  if (key === "memory") return status === "critical" ? "壓力危急" : "壓力偏高";
  return status === "critical" ? "危急" : "偏高";
}

export function formatMetricValue(key: HealthMetricKey, metric: HealthMetric): string {
  if (metric.value === null) return "讀不到";
  if (key === "memory") return `可用 ${Math.round(metric.value)}%`;
  if (key === "disk") return `${Math.round(metric.value)}%`;
  return `${metric.value.toFixed(1)}${metric.unit}`;
}
