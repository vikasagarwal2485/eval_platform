import type { TempoAttribute, TempoAttributeValue, TempoTrace } from '../api/types';

export type AttrValue = string | number | boolean;
export type Attributes = Record<string, AttrValue>;

export interface SpanEvent {
  name: string;
  /** offset from the start of the trace, in ms */
  offsetMs: number;
  attributes: Attributes;
}

export interface SpanNode {
  spanId: string;
  parentSpanId: string | null;
  name: string;
  kind: string | null;
  /** `service.name` of the span's resource (Tempo's "service"), or `unknown_service` like the OTel SDKs */
  service: string;
  scope: string | null;
  /** epoch ms of the span's start/end (sub-ms precision kept as a fraction) */
  startMs: number;
  endMs: number;
  /** offset of the span's start from the start of the whole trace, in ms */
  offsetMs: number;
  durationMs: number;
  depth: number;
  attributes: Attributes;
  resourceAttributes: Attributes;
  events: SpanEvent[];
  statusCode: string | null;
  statusMessage: string | null;
  children: SpanNode[];
}

/** What Tempo's search result table shows for one trace, plus the stats its trace-view header shows. */
export interface TraceSummary {
  traceId: string;
  rootService: string;
  rootName: string;
  startMs: number;
  endMs: number;
  durationMs: number;
  spanCount: number;
  services: string[];
  depth: number;
  errorCount: number;
  roots: SpanNode[];
}

function attrValue(v: TempoAttributeValue): AttrValue {
  if (v.stringValue !== undefined) return v.stringValue;
  if (v.intValue !== undefined)
    return typeof v.intValue === 'string' ? Number(v.intValue) : v.intValue;
  if (v.doubleValue !== undefined) return v.doubleValue;
  if (v.boolValue !== undefined) return v.boolValue;
  // a string-array attribute (e.g. `harness.classify.unresolved`), shown as JSON so an empty one reads `[]`
  if (v.arrayValue !== undefined) return JSON.stringify((v.arrayValue.values ?? []).map(attrValue));
  return '';
}

function attrs(list: TempoAttribute[] | undefined): Attributes {
  const out: Attributes = {};
  for (const a of list ?? []) out[a.key] = attrValue(a.value);
  return out;
}

/** Tempo's JSON carries ids base64-encoded; Tempo's own UI (and every other tool) shows them as hex. An id that
 * is already hex, or isn't decodable, is returned unchanged. */
export function idToHex(id: string): string {
  if (/^[0-9a-f]+$/i.test(id) && (id.length === 16 || id.length === 32)) return id.toLowerCase();
  try {
    const bin = atob(id);
    let hex = '';
    for (let i = 0; i < bin.length; i++) hex += bin.charCodeAt(i).toString(16).padStart(2, '0');
    return hex || id;
  } catch {
    return id;
  }
}

/** ns (decimal string) -> epoch ms, keeping sub-ms precision without going through a lossy 19-digit `number` */
function nsToMs(ns: bigint): number {
  return Number(ns / 1000n) / 1000;
}

/** Tempo's trace JSON -> a forest of span trees, ordered by start time.
 * Usually one root (the request's own top-level span); a judge span continuing an earlier phase's trace by id
 * alone (no real parent span id survives that - see backend `app/core/tracing.py`) becomes its own root too,
 * rather than being forced under a parent it was never really nested in. */
export function parseTrace(trace: TempoTrace): SpanNode[] {
  type Raw = SpanNode & { startNs: bigint };
  const flat: Raw[] = [];
  // Tempo's v1 API answers `batches`; the v2 API and raw OTLP answer `resourceSpans` - accept either
  const batches = trace.batches ?? trace.resourceSpans ?? [];
  for (const batch of batches) {
    const resourceAttributes = attrs(batch.resource?.attributes);
    const service = String(resourceAttributes['service.name'] ?? 'unknown_service');
    for (const scopeSpans of batch.scopeSpans ?? []) {
      for (const s of scopeSpans.spans ?? []) {
        const startNs = BigInt(s.startTimeUnixNano);
        const endNs = BigInt(s.endTimeUnixNano);
        flat.push({
          spanId: s.spanId,
          parentSpanId: s.parentSpanId || null,
          name: s.name,
          kind: s.kind ?? null,
          service,
          scope: scopeSpans.scope?.name ?? null,
          startNs,
          startMs: nsToMs(startNs),
          endMs: nsToMs(endNs),
          offsetMs: 0,
          durationMs: Number(endNs - startNs) / 1e6,
          depth: 0,
          attributes: attrs(s.attributes),
          resourceAttributes,
          events: (s.events ?? []).map((e) => ({
            name: e.name,
            offsetMs: nsToMs(BigInt(e.timeUnixNano)), // made relative below, once the trace start is known
            attributes: attrs(e.attributes),
          })),
          statusCode: s.status?.code ?? null,
          statusMessage: s.status?.message || null,
          children: [],
        });
      }
    }
  }
  const byId = new Map(flat.map((s) => [s.spanId, s]));
  const roots: Raw[] = [];
  for (const s of flat) {
    const parent = s.parentSpanId ? byId.get(s.parentSpanId) : undefined;
    (parent ? parent.children : roots).push(s);
  }
  const traceStartMs = flat.length ? Math.min(...flat.map((s) => s.startMs)) : 0;
  const finish = (nodes: Raw[], depth: number) => {
    nodes.sort((a, b) => (a.startNs < b.startNs ? -1 : a.startNs > b.startNs ? 1 : 0));
    for (const n of nodes) {
      n.depth = depth;
      n.offsetMs = n.startMs - traceStartMs;
      for (const e of n.events) e.offsetMs -= traceStartMs;
      finish(n.children as Raw[], depth + 1);
    }
  };
  finish(roots, 0);
  return roots;
}

/** Depth-first (display order) list of every span in a forest. */
export function flattenSpans(roots: SpanNode[]): SpanNode[] {
  const out: SpanNode[] = [];
  const walk = (n: SpanNode) => {
    out.push(n);
    n.children.forEach(walk);
  };
  roots.forEach(walk);
  return out;
}

export function summarizeTrace(traceId: string, trace: TempoTrace): TraceSummary | null {
  const roots = parseTrace(trace);
  const all = flattenSpans(roots);
  if (all.length === 0) return null;
  const startMs = Math.min(...all.map((s) => s.startMs));
  const endMs = Math.max(...all.map((s) => s.endMs));
  // the trace's root is its earliest top-level span (Tempo: "root service" / "root span name")
  const root = roots[0];
  return {
    traceId,
    rootService: root.service,
    rootName: root.name,
    startMs,
    endMs,
    durationMs: endMs - startMs,
    spanCount: all.length,
    services: [...new Set(all.map((s) => s.service))],
    depth: Math.max(...all.map((s) => s.depth)) + 1,
    errorCount: all.filter((s) => s.statusCode === 'STATUS_CODE_ERROR').length,
    roots,
  };
}

/** Span durations span µs to minutes - one fixed unit (like `fmtMs`) rounds a fast span to "0 ms". */
export function fmtSpanDuration(ms: number): string {
  if (ms < 1) return `${Math.round(ms * 1000)}μs`;
  if (ms < 1000) return `${+ms.toFixed(2)}ms`;
  if (ms < 60_000) return `${+(ms / 1000).toFixed(2)}s`;
  return `${Math.floor(ms / 60_000)}m ${Math.round((ms % 60_000) / 1000)}s`;
}

/** Local wall-clock time with milliseconds, e.g. `2026-12-16 14:03:22.517` (Tempo's timestamp format). */
export function fmtTimestamp(epochMs: number): string {
  const d = new Date(epochMs);
  const p = (n: number, w = 2) => String(n).padStart(w, '0');
  return (
    `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ` +
    `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${p(d.getMilliseconds(), 3)}`
  );
}
