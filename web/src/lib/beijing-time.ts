const beijingOffsetMs = 8 * 60 * 60 * 1000;
const timestampPattern = /^(\d{4}[-/]\d{2}[-/]\d{2})[T ](\d{2}:\d{2})(?::(\d{2})([.,]\d+)?)?\s*(Z|UTC|GMT|[+-]\d{2}:?\d{2})?$/i;
const logTimestampPattern = /\b(\d{4}-\d{2}-\d{2})([T ])(\d{2}:\d{2}:\d{2})([.,]\d+)?(Z|[+-]\d{2}:?\d{2}|[ \t]+(?:UTC|GMT))(?![\w:])/gi;

export function parseBeijingTimestamp(value?: string | number | Date | null): number {
  if (typeof value === "number") return new Date(value).getTime();
  if (value instanceof Date) return value.getTime();
  if (typeof value !== "string") return NaN;
  const parts = value.trim().match(timestampPattern);
  if (!parts) return NaN;
  const [, date, hourMinute, seconds = "00", fraction = "", zone = "+08:00"] = parts;
  const offset = /^(UTC|GMT)$/i.test(zone) ? "Z" : zone.toUpperCase();
  return Date.parse(`${date.replace(/\//g, "-")}T${hourMinute}:${seconds}${fraction.replace(",", ".")}${offset}`);
}

export function beijingIsoTimestamp(value = new Date()): string {
  return new Date(value.getTime() + beijingOffsetMs).toISOString().replace(/Z$/, "+08:00");
}

export function formatBeijingTime(
  value?: string | number | Date | null,
  { date = true, milliseconds = false, seconds = true, preserveFraction = false } = {},
): string {
  const time = parseBeijingTimestamp(value);
  if (!Number.isFinite(time)) return "—";
  const iso = beijingIsoTimestamp(new Date(time));
  const sourceFraction = preserveFraction && typeof value === "string" ? value.trim().match(timestampPattern)?.[4] : undefined;
  const fraction = sourceFraction?.replace(",", ".") ?? (milliseconds ? iso.slice(19, 23) : "");
  const clock = seconds ? iso.slice(11, 19) + fraction : iso.slice(11, 16);
  return date ? `${iso.slice(0, 10)} ${clock}` : clock;
}

export function formatBeijingLog(log: string): string {
  return log.replace(logTimestampPattern, (original, date, separator, clock, fraction = "", zone) => {
    const time = parseBeijingTimestamp(`${date}T${clock}${fraction}${zone}`);
    if (!Number.isFinite(time)) return original;
    const iso = beijingIsoTimestamp(new Date(time));
    return `${iso.slice(0, 10)}${separator}${iso.slice(11, 19)}${fraction}+08:00`;
  });
}
