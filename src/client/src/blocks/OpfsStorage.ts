import { BlockIntegrityError, type BlockProcessor, type ReceivedBlock } from "./BlockProcessor";
import type { ExportProgress, BlockSource, Checkpoint, E1Breadcrumb, OpenStorage, StorageBreadcrumb, StorageCommand, StorageResponse, StorageSnapshot } from "./opfsMessages";
import { e1 } from "../perf/e1";

export class OpfsStorage {
  private readonly worker = new Worker(new URL("./opfs.worker.ts", import.meta.url), { type: "module" });
  private readonly pending = new Map<number, { resolve(value: unknown): void; reject(error: Error): void }>();
  private nextId = 0;
  private closed = false;

  constructor(private readonly onCommit: (checkpoint: Checkpoint) => void, onProgress?: (value: ExportProgress) => void) {
    this.worker.onmessage = ({ data }: MessageEvent<StorageResponse | StorageBreadcrumb | { exportProgress: ExportProgress }>) => {
      if ("exportProgress" in data) return onProgress?.(data.exportProgress);
      if ("e1" in data) {
        this.recordE1(data.e1);
        return;
      }
      const request = this.pending.get(data.id);
      if (!request) return;
      this.pending.delete(data.id);
      if ("error" in data) request.reject(data.integrity ? new BlockIntegrityError(data.error) : new Error(data.error));
      else request.resolve(data.value);
    };
    this.worker.onerror = () => this.close(new Error("Не удалось запустить хранилище OPFS."));
  }

  open(settings: OpenStorage): Promise<StorageSnapshot> {
    return this.send({ kind: "open", settings });
  }

  rememberSource(fingerprint: string): Promise<void> {
    return this.send({ kind: "rememberSource", fingerprint });
  }

  processor(source: BlockSource, senderId?: string): BlockProcessor {
    return { process: async (block: ReceivedBlock, signal: AbortSignal) => {
      signal.throwIfAborted();
      const checkpoint = await this.send<Checkpoint>({ kind: "commit", block, source, senderId });
      this.onCommit(checkpoint);
      signal.throwIfAborted();
    } };
  }

  read(index: number): Promise<Uint8Array<ArrayBuffer>> {
    return this.send({ kind: "read", index });
  }

  export(output: FileSystemFileHandle, reference: string | null): Promise<string> {
    return this.send({ kind: "export", output, reference });
  }

  close(error = new Error("Хранилище закрыто.")) {
    this.closed = true;
    this.worker.terminate();
    for (const request of this.pending.values()) request.reject(error);
    this.pending.clear();
  }

  /** Feed worker E1 breadcrumbs into the bounded collector; measurement only. */
  private recordE1(breadcrumb: E1Breadcrumb): void {
    if (breadcrumb.commit) {
      const [t0, t1, t2, t3, t4] = breadcrumb.commit.stages;
      e1.span("worker.hash", "worker", t0, t1, breadcrumb.commit.index);
      e1.span("worker.write", "worker", t1, t2, breadcrumb.commit.index);
      e1.span("worker.flush", "worker", t2, t3, breadcrumb.commit.index);
      e1.span("worker.map", "worker", t3, t4, breadcrumb.commit.index);
      e1.span("worker.commitTotal", "worker", t0, t4, breadcrumb.commit.index);
    }
    if (breadcrumb.export)
      for (const [stage, ms] of Object.entries(breadcrumb.export)) e1.max(`export.${stage}`, "worker", ms);
  }

  private send<T>(command: StorageCommand): Promise<T> {
    if (this.closed) return Promise.reject(new Error("Хранилище закрыто."));
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve: value => resolve(value as T), reject });
      try {
        this.worker.postMessage({ id, command }, command.kind === "commit" ? [command.block.bytes.buffer] : []);
      } catch (error) {
        this.pending.delete(id);
        reject(error);
      }
    });
  }
}
