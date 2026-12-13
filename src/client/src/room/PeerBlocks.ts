import type { ReceivedBlock } from "../blocks/BlockProcessor";
import { sha256Pattern } from "../blocks/layout";
import { e1 } from "../perf/e1";
import { Latch } from "./latch";

const FRAME = 64 * 1024;
const BUFFER_LIMIT = 1024 * 1024;

type Control =
  | { type: "ready" }
  | { type: "block"; index: number; sha256: string }
  | { type: "accept" | "skip" | "busy" | "ack" | "reject" | "want"; index: number }
  | { type: "have"; index: number; available: boolean };

type Incoming = { index: number; block: ReceivedBlock; received: number; firstFrame: number };
type Receiver = {
  range(index: number, sha256: string): { start: number; length: number; sha256: string } | "skip" | "busy";
  receiving(active: boolean): void;
  commit(block: ReceivedBlock, index: number): Promise<boolean>;
  want(index: number): boolean;
};

export class PeerBlocks {
  private readonly remoteReady = new Latch<void>();
  private receiver?: Receiver;
  private offer?: { index: number; answer: Latch<"accept" | "skip" | "busy"> };
  private ack?: { index: number; done: Latch<void> };
  private incoming?: Incoming;
  private readonly queries = new Map<number, Latch<boolean>>();
  private pendingBytes = 0;
  private queue = Promise.resolve();

  constructor(
    private readonly channel: RTCDataChannel,
    private readonly signal: AbortSignal,
    private readonly fail: (error: Error) => void,
    private readonly frameSize: () => number,
    private readonly label: string
  ) {
    channel.bufferedAmountLowThreshold = BUFFER_LIMIT / 2;
    channel.addEventListener("message", ({ data }: MessageEvent<unknown>) => {
      if (signal.aborted) return;
      const size = data instanceof ArrayBuffer ? data.byteLength : typeof data === "string" ? data.length : Infinity;
      if (size > FRAME || this.pendingBytes + size > 5 * 1024 * 1024) {
        this.fail(new Error("Недопустимый объём сообщений DataChannel."));
        return;
      }
      this.pendingBytes += size;
      this.queue = this.queue.then(async () => {
        if (!signal.aborted) await this.receive(data);
      }).catch(error => {
        this.fail(error instanceof Error ? error : new Error("Ошибка DataChannel."));
      }).finally(() => { this.pendingBytes -= size; });
    });
  }

  async ready(receiver: Receiver, signal: AbortSignal) {
    this.receiver = receiver;
    this.send({ type: "ready" });
    await this.remoteReady.wait(signal);
  }

  async requestCopy(index: number, signal: AbortSignal) {
    const reply = new Latch<boolean>();
    this.queries.set(index, reply);
    try {
      this.send({ type: "want", index });
      return await reply.wait(AbortSignal.any([signal, this.signal]));
    } finally {
      this.queries.delete(index);
    }
  }

  async sendBlock(index: number, sha256: string, read: () => Promise<Uint8Array<ArrayBuffer>>, signal: AbortSignal) {
    const t0 = performance.now();
    const answer = new Latch<"accept" | "skip" | "busy">();
    this.offer = { index, answer };
    this.send({ type: "block", index, sha256 });
    const response = await answer.wait(signal);
    const t1 = performance.now();
    e1.span("send.offer", this.label, t0, t1, index);
    if (response !== "accept") return response === "skip";
    const bytes = await read();
    const done = new Latch<void>();
    this.ack = { index, done };
    const frame = Math.min(FRAME, this.frameSize());
    for (let offset = 0; offset < bytes.length; offset += frame) {
      signal.throwIfAborted();
      e1.max("send.buffered", this.label, this.channel.bufferedAmount);
      if (this.channel.bufferedAmount > BUFFER_LIMIT) {
        const drain = new Latch<void>();
        const drained = () => drain.set();
        this.channel.addEventListener("bufferedamountlow", drained, { once: true });
        try { await drain.wait(signal); }
        finally { this.channel.removeEventListener("bufferedamountlow", drained); }
      }
      this.channel.send(bytes.subarray(offset, offset + frame));
    }
    const t2 = performance.now();
    e1.span("send.frames", this.label, t1, t2, index);
    await done.wait(signal);
    const t3 = performance.now();
    e1.span("send.ack", this.label, t2, t3, index);
    e1.span("send.block", this.label, t0, t3, index);
    return true;
  }

  private send(message: Control) {
    this.channel.send(JSON.stringify(message));
  }

  private async receive(data: unknown) {
    if (typeof data === "string") {
      const message = JSON.parse(data) as Control;
      switch (message.type) {
        case "ready":
          this.remoteReady.set();
          return;
        case "ack":
        case "reject":
          if (message.index !== this.ack?.index) break;
          this.ack.done.set();
          this.ack = undefined;
          return;
        case "want":
          if (!this.receiver || !Number.isSafeInteger(message.index)) break;
          this.send({ type: "have", index: message.index, available: this.receiver.want(message.index) });
          return;
        case "have":
          if (typeof message.available !== "boolean") break;
          this.queries.get(message.index)?.set(message.available);
          return;
        case "accept":
        case "skip":
        case "busy":
          if (message.index !== this.offer?.index) break;
          this.offer.answer.set(message.type);
          this.offer = undefined;
          return;
        case "block": {
          if (!this.receiver || this.incoming || !sha256Pattern.test(message.sha256)) break;
          const range = this.receiver.range(message.index, message.sha256);
          if (typeof range === "string") {
            this.send({ type: range, index: message.index });
            return;
          }
          const { start, length, sha256 } = range;
          this.incoming = { index: message.index, received: 0, firstFrame: 0,
            block: { offset: start, bytes: new Uint8Array(length), expectedSha256: sha256 } };
          this.send({ type: "accept", index: message.index });
          return;
        }
      }
    } else if (data instanceof ArrayBuffer && this.incoming && this.receiver) {
      const incoming = this.incoming;
      if (incoming.received === 0) {
        incoming.firstFrame = performance.now();
        this.receiver.receiving(true);
      }
      const { block, received, index } = incoming;
      const length = block.bytes.length;
      const next = received + data.byteLength;
      if (data.byteLength < 1 || next > length) throw new Error(`Failed · Некорректная длина блока ${index} из DataChannel.`);
      block.bytes.set(new Uint8Array(data), received);
      incoming.received = next;
      if (next === length) {
        this.receiver.receiving(false);
        e1.span("dc.assemble", this.label, incoming.firstFrame, performance.now(), index);
        const tCommit = performance.now();
        const accepted = await this.receiver.commit(block, index);
        e1.span("dc.commit", this.label, tCommit, performance.now(), index);
        this.incoming = undefined;
        this.send({ type: accepted ? "ack" : "reject", index });
        e1.event("dc.ackSent", this.label, performance.now(), index);
      }
      return;
    }
    throw new Error("Некорректное сообщение DataChannel.");
  }
}
