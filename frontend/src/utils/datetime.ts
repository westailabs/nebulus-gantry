const HAS_TIMEZONE = /(?:Z|[+-]\d{2}:?\d{2})$/i;
const NAIVE_ISO_DATETIME =
  /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/;

/**
 * Parse API timestamps for display in the viewer's local timezone.
 *
 * Gantry stores UTC. Older responses omitted the offset, and JavaScript
 * treats those naive ISO strings as local time. Naive values are UTC.
 */
export function parseApiDate(value: string): Date {
  const trimmed = value.trim();
  if (!trimmed) return new Date(NaN);
  if (HAS_TIMEZONE.test(trimmed)) return new Date(trimmed);
  if (NAIVE_ISO_DATETIME.test(trimmed)) {
    const iso = trimmed.includes('T') ? trimmed : trimmed.replace(' ', 'T');
    return new Date(`${iso}Z`);
  }
  return new Date(trimmed);
}

export function formatLocalTime(value: string): string {
  const date = parseApiDate(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

export function formatLocalDateTime(value: string): string {
  const date = parseApiDate(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString();
}
