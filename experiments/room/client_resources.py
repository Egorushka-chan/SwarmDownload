"""Sample Windows browser process trees and bytes occupied by isolated work directories."""

import os
import threading
import time
from contextlib import suppress
from statistics import median

import psutil


def directory_bytes(path):
    total = 0
    with suppress(FileNotFoundError):
        with os.scandir(path) as entries:
            for entry in entries:
                with suppress(FileNotFoundError):
                    if entry.is_dir(follow_symlinks=False):
                        total += directory_bytes(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
    return total


class ClientResources:
    def __init__(self, process_ids, work):
        self.browsers = {slot: psutil.Process(pid) for slot, pid in process_ids.items()}
        self.work = work
        self.samples = {slot: [] for slot in process_ids}
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.sample, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()

    def sample(self):
        while not self.stop.is_set():
            for slot, browser in self.browsers.items():
                rss = 0
                with suppress(psutil.NoSuchProcess):
                    for process in [browser, *browser.children(recursive=True)]:
                        with suppress(psutil.NoSuchProcess):
                            rss += process.memory_info().rss
                profile = directory_bytes(self.work / f'profile-{slot}')
                output = directory_bytes(self.work / slot)
                self.samples[slot].append((time.time(), rss, profile, output))
            self.stop.wait(.5)

    def report(self, started, saved):
        result = {}
        for slot, samples in self.samples.items():
            if slot not in saved:
                continue
            baseline = next(row for row in reversed(samples) if row[0] <= started)
            active = [row for row in samples if started <= row[0] <= saved[slot]]
            assert active, f'No client samples for {slot}'
            times = [baseline[0], *(row[0] for row in active), saved[slot]]
            intervals = [(b - a) for a, b in zip(times, times[1:])]
            final_disk = next((row for row in samples if row[0] >= saved[slot]), active[-1])
            disk = [*active, final_disk]
            result[slot] = dict(
                samples=len(active),
                medianIntervalSeconds=round(median(intervals), 3),
                maximumIntervalSeconds=round(max(intervals), 3),
                baselineWorkingSetBytes=baseline[1],
                peakWorkingSetBytes=max(row[1] for row in active),
                baselineDiskBytes=baseline[2] + baseline[3],
                peakDiskBytes=max(row[2] + row[3] for row in disk),
                peakProfileBytes=max(row[2] for row in disk),
                peakOutputDirectoryBytes=max(row[3] for row in disk),
                finalDiskSampleDelaySeconds=round(final_disk[0] - saved[slot], 3))
        return result
