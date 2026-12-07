import { BlockIntegrityError, type BlockProcessor, type ReceivedBlock } from "./BlockProcessor";
import type { BlockSource, Checkpoint, OpenStorage, StorageCommand, StorageResponse, StorageSnapshot } from "./opfsMessages";

export class OpfsStorage {
  private readonly worker = new Worker(new URL("./opfs.worker.ts", import.meta.url), { type: "module" });
  private readonly pending = new Map<number, { resolve(value: unknown): void; reject(error: Error): void }>();
  private nextId = 0;
  private closed = false;

  constructor(private readonly onCommit: (checkpoint: Checkpoint) => void) {
    this.worker.onmessage = ({ data }: MessageEvent<StorageResponse>) => {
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

  processor(source: BlockSource): BlockProcessor {
    return { process: async (block: ReceivedBlock, signal: AbortSignal) => {
      signal.throwIfAborted();
      const checkpoint = await this.send<Checkpoint>({ kind: "commit", block, source });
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
