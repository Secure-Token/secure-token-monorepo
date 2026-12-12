export type Metric = { key: string; formula: string; numerator: number; denominator: number; value: number | null };

/** A KPI ratio as "NN% (num/den)"; an empty denominator is "n/a", never 0%. */
export function formatMetric(metric: Metric | undefined): string {
  if (!metric || metric.value === null) return "n/a";
  return `${Math.round(metric.value * 100)}% (${metric.numerator}/${metric.denominator})`;
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString(undefined, {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

export function formatNumber(value: number | null | undefined): string {
  return value === null || value === undefined ? "not reported" : value.toLocaleString();
}
