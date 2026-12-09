"""Record system memory pressure, CPU load, and LLM-process presence during a room benchmark.

Measurement-only companion for run_ranges_windows.py, mirroring the controls of the
isolated WebRTC matrix (run_dc_matrix.py): system available memory and swap, overall
CPU load, and LLM-process presence sampled on a fixed interval. One JSON object per
line on stdout; redirect to a file and analyze after the benchmark.
"""

import argparse
import json
import re
import time

import psutil

LLM_PATTERN = re.compile(r"(lm[ -]?studio|ollama|llama\.exe|lmstudio)", re.I)
MIB = 1024**2


def llm_processes():
    found = []
    for proc in psutil.process_iter(["name", "pid"]):
        try:
            name = proc.info["name"] or ""
            if LLM_PATTERN.search(name):
                found.append({"name": name, "pid": proc.info["pid"],
                              "rssMiB": round(proc.memory_info().rss / MIB, 1)})
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return found


def sample(start, cpu_percent):
    memory = psutil.virtual_memory()
    swap = psutil.swap_memory()
    return dict(t=round(time.time() - start, 3), wall=time.time(),
                availableMiB=round(memory.available / MIB, 1),
                totalMiB=round(memory.total / MIB, 1),
                memoryUsedPercent=memory.percent,
                swapUsedMiB=round(swap.used / MIB, 1),
                swapTotalMiB=round(swap.total / MIB, 1),
                cpuPercent=cpu_percent,
                llmProcesses=llm_processes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=float, default=2700)
    parser.add_argument('--interval', type=float, default=2.0)
    args = parser.parse_args()
    start = time.time()
    psutil.cpu_percent(interval=None)  # prime the rolling window
    first = True
    while time.time() - start < args.seconds:
        stamp = time.time()
        row = sample(start, psutil.cpu_percent(interval=None))
        row['cpuPercent'] = round(row['cpuPercent'], 1)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        first = False
        delay = args.interval - (time.time() - stamp)
        if delay > 0:
            time.sleep(delay)


if __name__ == '__main__':
    main()
