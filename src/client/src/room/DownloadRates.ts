const windowMs = 8000;

export class DownloadRates {
  private readonly started = performance.now();
  private readonly samples: { time: number; bytes: number; peer: boolean }[] = [];

  add(bytes: number, peer: boolean) {
    const now = performance.now();
    this.prune(now);
    this.samples.push({ time: now, bytes, peer });
  }

  read() {
    const now = performance.now();
    this.prune(now);
    let bytes = 0;
    let peerBytes = 0;
    for (const sample of this.samples) {
      bytes += sample.bytes;
      if (sample.peer) peerBytes += sample.bytes;
    }
    const seconds = Math.max(1, Math.min(windowMs, now - this.started) / 1000);
    return { committed: bytes / seconds, peer: peerBytes / seconds };
  }

  private prune(now: number) {
    while (this.samples[0]?.time < now - windowMs) this.samples.shift();
  }
}
