export const dash = '—';

export function fmtMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return dash;
  return ms >= 10_000
    ? `${(ms / 1000).toFixed(1)} s`
    : ms >= 1000
      ? `${(ms / 1000).toFixed(2)} s`
      : `${Math.round(ms)} ms`;
}
export function fmtNum(n: number | null | undefined, digits = 1): string {
  return n === null || n === undefined ? dash : n.toFixed(digits);
}
export function fmtPct(v: number | null | undefined, digits = 0): string {
  return v === null || v === undefined ? dash : `${(v * 100).toFixed(digits)}%`;
}
export function fmtBytes(b: number | null | undefined): string {
  if (b === null || b === undefined) return dash;
  const gb = b / 1024 ** 3;
  return gb >= 1 ? `${gb.toFixed(1)} GB` : `${(b / 1024 ** 2).toFixed(0)} MB`;
}
/** Every timestamp the backend stores is UTC, but SQLite hands some back without a zone (`2026-12-19T05:51:18`),
 * which a browser would read as local time - so one page showed UTC wall-clock beside another's local time.
 * A timestamp with no zone is UTC. */
export function parseUtc(iso: string): Date {
  const zoned = /(Z|[+-]\d{2}:?\d{2})$/i.test(iso) || !/\d{2}:\d{2}/.test(iso);
  return new Date(zoned ? iso : `${iso.replace(' ', 'T')}Z`);
}
export function fmtDate(iso: string | null | undefined): string {
  return iso ? parseUtc(iso).toLocaleString() : dash;
}
export function fmtDuration(startIso: string | null, endIso: string | null): string {
  if (!startIso || !endIso) return dash;
  const s = (parseUtc(endIso).getTime() - parseUtc(startIso).getTime()) / 1000;
  return s >= 90 ? `${Math.floor(s / 60)}m ${Math.round(s % 60)}s` : `${s.toFixed(1)} s`;
}
export const titleCase = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
