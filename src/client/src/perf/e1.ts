/**
 * E1 instrumentation for the performance audit. Measurement only: records
 * pipeline latencies with bounded memory and does not change application
 * behavior. The test harness reads window.__e1.dump() after each download.
 *
 * Labels keep peer connections independent: "A"/"B"/"C" name the remote peer
 * of a DataChannel connection, "http" names the source fetch path, "worker"
 * names stages inside the OPFS worker.
 */

const SAMPLE_CAPACITY = 4096;

type Aggregate = { count: number; totalMs: number; maxMs: number; max: number; samples: number[][] };

export class E1Collector {
  private spans = new Map<string, Aggregate>();

  private aggregate(name: string): Aggregate {
    let agg = this.spans.get(name);
    if (agg === undefined) this.spans.set(name, agg = { count: 0, totalMs: 0, maxMs: 0, max: 0, samples: [] });
    return agg;
  }

  /** Record a duration span between two performance.now() timestamps. */
  span(name: string, label: string, start: number, end: number, block?: number): void {
    const agg = this.aggregate(`${name}#${label}`);
    const ms = end - start;
    agg.count += 1;
    agg.totalMs += ms;
    if (ms > agg.maxMs) agg.maxMs = ms;
    if (agg.samples.length < SAMPLE_CAPACITY)
      agg.samples.push(block === undefined ? [start, end] : [start, end, block]);
  }

  /** Record a point-in-time event as a zero-duration span. */
  event(name: string, label: string, time: number, block?: number): void {
    this.span(name, label, time, time, block);
  }

  /** Record a gauge observation, e.g. DataChannel bufferedAmount. */
  max(name: string, label: string, value: number): void {
    const agg = this.aggregate(`${name}#${label}`);
    agg.count += 1;
    if (value > agg.max) agg.max = value;
  }

  dump(): { origin: number; now: number; spans: Record<string, Aggregate> } {
    const spans: Record<string, Aggregate> = {};
    for (const [name, agg] of this.spans) spans[name] = { ...agg, samples: agg.samples.slice() };
    return { origin: performance.timeOrigin, now: performance.now(), spans };
  }
}

export const e1 = new E1Collector();

declare global {
  interface Window { __e1?: E1Collector }
}

if (typeof window !== "undefined") window.__e1 = e1;