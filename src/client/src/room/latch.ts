export class Latch<T> {
  private resolve!: (value: T) => void;
  private readonly promise = new Promise<T>(resolve => { this.resolve = resolve; });

  set(value: T) { this.resolve(value); }

  wait(signal: AbortSignal): Promise<T> {
    signal.throwIfAborted();
    return new Promise((resolve, reject) => {
      const canceled = () => reject(signal.reason);
      signal.addEventListener("abort", canceled, { once: true });
      void this.promise.then(value => {
        signal.removeEventListener("abort", canceled);
        resolve(value);
      });
    });
  }
}

export class Pulse {
  private next = new Latch<void>();

  wait(signal: AbortSignal) { return this.next.wait(signal); }

  notify() {
    this.next.set();
    this.next = new Latch<void>();
  }
}
