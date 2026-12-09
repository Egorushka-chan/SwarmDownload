"""Summarize run_ranges_windows.py evidence: phases, P2P connections, exports, memory.

Reads one or more evidence JSONs produced by run_ranges_windows.py (with E1 dumps
and --measure-resources) and prints a compact measurement report. Optionally reads
observe_system.py JSONL files for system memory pressure, CPU load, and LLM presence.
Measurement-only: does not touch application code or evidence files.
"""

import argparse
import json
import statistics
import sys
from pathlib import Path

BLOCK = 4 * 1024**2
MIB = 1024**2


def block_bytes(index, size):
    return min(size, (index + 1) * BLOCK) - index * BLOCK


def agg(spans, name):
    return spans.get(name)


def mean_ms(aggregate):
    return aggregate['totalMs'] / aggregate['count'] if aggregate and aggregate['count'] else None


def giB(value):
    return round(value / 1024**3, 3) if value is not None else None


def summarize_run(run):
    size = run['size']
    lines = []
    lines.append(f"mode={run['mode']} size={size:,}B limits={run['originLimitsBytesPerSecond']}"
                 f" lastCopy={run['lastCopySeconds']}s")
    for slot, version in sorted(run['browsers'].items()):
        lines.append(f"  browser {slot}: {version['product']}")
    verified = all(digest == run['expectedSha256'] for digest in run['savedSha256'].values())
    lines.append(f"  sha256 expected={run['expectedSha256'][:16]}… savedMatch={verified} slots={sorted(run['savedSha256'])}")
    totals = run['totals']
    lines.append(f"  http requests total={totals['totalRequests']} work={totals['workRequests']}"
                 f" control={totals['controlRequests']} workBytes={totals['workBytes']:,}"
                 f" repeatedWorkBytes={totals['repeatedWorkBytes']}"
                 f" controlBytes={totals['controlBytes']:,} repeatedControlBytes={totals['repeatedControlBytes']}")
    routes = sorted({json.dumps(receipt['route'], sort_keys=True)
                     for participant in run['participants'].values() for receipt in participant['receipts']})
    lines.append(f"  routes: {routes}")

    http = run['http']
    for slot, participant in sorted(run['participants'].items()):
        timeline = participant['timeline']
        receipts = participant['receipts']
        own_work = [row for row in http if row['browser'] == slot and not row['control']]
        http_end = max((row['finished'] for row in own_work), default=None)
        own_bytes = sum(row['sent'] for row in own_work)
        last_receipt = max((receipt['received'] for receipt in receipts), default=None)
        tail = round(last_receipt - http_end, 1) if http_end is not None and last_receipt is not None else None
        lines.append(f"  {slot}: joined={participant['joinedSeconds']}s httpShare={giB(own_bytes)}GiB"
                     f" httpEnd={http_end and round(http_end, 1)}s lastReceipt={last_receipt and round(last_receipt, 1)}s"
                     f" p2pTail={tail}s exporting={timeline['exporting']}s saved={timeline['saved']}s"
                     f" receipts={len(receipts)} httpBlocks={len(participant['httpBlocks'])}")

    resources = run.get('resources') or {}
    for slot, row in sorted(resources.items()):
        lines.append(f"  {slot} resources: peakWorkingSet={giB(row['peakWorkingSetBytes'])}GiB"
                     f" baseline={giB(row['baselineWorkingSetBytes'])}GiB peakDisk={giB(row['peakDiskBytes'])}GiB"
                     f" samples={row['samples']} medianInterval={row['medianIntervalSeconds']}s")

    spans_of = {slot: participant['e1']['spans'] for slot, participant in run['participants'].items()
                if participant.get('e1')}
    for slot, spans in sorted(spans_of.items()):
        commit = agg(spans, 'worker.commitTotal#worker')
        lines.append(f"  {slot} commitChain: mean={mean_ms(commit) and round(mean_ms(commit), 1)}ms"
                     f" max={commit and round(commit['maxMs'], 1)}ms n={commit and commit['count']}")

    if run['mode'] not in ('solo',):
        lines.append('  per-connection dc.assemble (receiver ← remote label):')
        for slot, spans in sorted(spans_of.items()):
            for name, data in sorted(spans.items()):
                if not name.startswith('dc.assemble#'):
                    continue
                label = name.split('#', 1)[1]
                durations = [end - start for start, end, *_ in data['samples']]
                bytes_total = sum(block_bytes(sample[2], size) for sample in data['samples'] if len(sample) > 2)
                seconds = sum(durations) / 1000
                rate = bytes_total / seconds / MIB if seconds else 0.
                mean = statistics.mean(durations) if durations else 0.
                lines.append(f"    {slot}<-{label}: n={data['count']} mean={mean:.0f}ms"
                             f" rate={rate:.1f}MiB/s max={data['maxMs']:.0f}ms")
            for name in ('send.offer', 'send.ack', 'send.buffered'):
                rows = []
                for key in sorted(spans):
                    if not key.startswith(f'{name}#'):
                        continue
                    label = key.split('#', 1)[1]
                    data = spans[key]
                    if name == 'send.buffered':
                        rows.append(f"{label}:max={data['max']:,}B")
                    else:
                        rows.append(f"{label}:mean={mean_ms(data) and round(mean_ms(data), 1)}ms")
                lines.append(f"    {name} {', '.join(rows)}")

    for slot, spans in sorted(spans_of.items()):
        parts = []
        for stage in ('totalMs', 'digestMs', 'hashMs', 'pipeMs', 'readMs'):
            data = agg(spans, f'export.{stage}#worker')
            parts.append(f"{stage}={data['max'] / 1000:.1f}s" if data and data['max'] else f"{stage}=n/a")
        lines.append(f"  {slot} export: {', '.join(parts)}")

    work_all = [row for row in http if not row['control']]
    last_http = max(row['finished'] for row in work_all)
    last_receipt_all = max((receipt['received'] for participant in run['participants'].values()
                            for receipt in participant['receipts']), default=None)
    if last_receipt_all is not None and run['mode'] != 'solo':
        lines.append(f"  global: httpGroupEnd={last_http:.1f}s lastReceipt={last_receipt_all:.1f}s"
                     f" p2pTail={last_receipt_all - last_http:.1f}s")
    return lines


def summarize_system(path):
    rows = []
    with open(path, encoding='utf-8') as handle:
        for line in handle:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    if not rows:
        return ['(no valid samples)']
    cpu = sorted(row['cpuPercent'] for row in rows)
    llm = sorted({process['name'] for row in rows for process in row['llmProcesses']})
    p95 = cpu[min(len(cpu) - 1, int(len(cpu) * 0.95))]
    return [f"samples={len(rows)} minAvailable={min(r['availableMiB'] for r in rows):,.0f}MiB"
            f" maxMemoryUsed={max(r['memoryUsedPercent'] for r in rows):.1f}%"
            f" maxSwapUsed={max(r['swapUsedMiB'] for r in rows):,.0f}MiB"
            f" cpu median={statistics.median(cpu):.1f}% p95={p95:.1f}% max={cpu[-1]:.1f}%"
            f" llmProcesses={llm or 'none'}"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('evidence', nargs='+', type=Path)
    parser.add_argument('--system', nargs='*', type=Path, default=[])
    args = parser.parse_args()
    for path in args.evidence:
        result = json.loads(path.read_text(encoding='utf-8-sig'))
        print(f"== {path.name} complete={result.get('complete')}"
              + (f" speedup={result['speedup']}x" if 'speedup' in result else ''), flush=True)
        for run in result['runs']:
            for line in summarize_run(run):
                print(line, flush=True)
        for path_system in args.system:
            print(f"== system {path_system.name}: {' | '.join(summarize_system(path_system))}", flush=True)


if __name__ == '__main__':
    sys.exit(main())
