import { Pulse } from "./latch";

type Recovery = { index: number; sha256: string; peer?: string; state: "peer" | "http" | "failed" };
type RequestCopy = (index: number) => Promise<boolean>;

export class BlockRecovery {
  private readonly pending = new Map<number, Recovery>();
  private readonly peers = new Map<string, RequestCopy>();

  constructor(private readonly changed: Pulse, private readonly failed: (index: number) => void) {}

  attach(id: string, request: RequestCopy) {
    this.peers.set(id, request);
    return () => {
      this.peers.delete(id);
      for (const recovery of this.pending.values()) {
        if (recovery.state === "peer" && recovery.peer === id) this.useHttp(recovery);
      }
    };
  }

  expected(index: number, sender: string, offered: string) {
    const recovery = this.pending.get(index);
    if (!recovery) return offered;
    if (recovery.state === "peer" && recovery.peer === sender) return recovery.sha256;
    return null;
  }

  rejected(index: number, sha256: string, sender: string) {
    if (this.pending.has(index)) {
      this.fail(index);
      return;
    }
    const recovery: Recovery = { index, sha256, state: "peer" };
    this.pending.set(index, recovery);
    const alternate = [...this.peers].find(([id]) => id !== sender);
    if (!alternate) {
      this.useHttp(recovery);
      return;
    }
    const [id, request] = alternate;
    recovery.peer = id;
    void request(index).catch(() => false).then(available => {
      if (!available && this.pending.get(index) === recovery && recovery.state === "peer") this.useHttp(recovery);
    });
  }

  get nextHttp() {
    return [...this.pending.values()].find(recovery => recovery.state === "http");
  }

  has(index: number) { return this.pending.has(index); }

  rejectedInRange(first: number, end: number) {
    return [...this.pending.values()].find(({ index, state }) => state === "failed" && first <= index && index < end);
  }

  accept(index: number) {
    this.pending.delete(index);
    this.changed.notify();
  }

  fail(index: number) {
    this.pending.get(index)!.state = "failed";
    this.failed(index);
    this.changed.notify();
  }

  private useHttp(recovery: Recovery) {
    recovery.state = "http";
    this.changed.notify();
  }
}
