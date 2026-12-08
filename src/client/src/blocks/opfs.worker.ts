/// <reference lib="webworker" />
import { sha256 } from "@noble/hashes/sha2.js";
import { blockCount, blockHash, blockRange, hex, sha256Pattern } from "./layout";
import type { BlockSource, Checkpoint, OpenStorage, StorageCommand, StorageRequest, StorageResponse } from "./opfsMessages";
import { BlockIntegrityError, type ReceivedBlock } from "./BlockProcessor";

const worker = self as unknown as DedicatedWorkerGlobalScope;

class OpfsFile {
  private constructor(
    private readonly settings: OpenStorage,
    private readonly payload: FileSystemSyncAccessHandle,
    private readonly mapFile: FileSystemFileHandle,
    private readonly sourceFile: FileSystemFileHandle
  ) {}

  private readonly blocks = new Map<number, Checkpoint>();
  // E1 instrumentation accumulator; bounded by construction, never exposes file contents.
  private exportReadMs = 0;

  static async open(settings: OpenStorage) {
    const root = await navigator.storage.getDirectory();
    const dir = await root.getDirectoryHandle(`swarm-${settings.room}`, { create: true });
    const dataFile = await dir.getFileHandle("payload", { create: true });
    const mapFile = await dir.getFileHandle("map.json", { create: true });
    const sourceFile = await dir.getFileHandle("source.sha256", { create: true });
    const payload = await dataFile.createSyncAccessHandle();
    const storage = new OpfsFile(settings, payload, mapFile, sourceFile);
    try {
      await storage.restore();
      return storage;
    } catch (error) {
      payload.close();
      throw error;
    }
  }

  private async restore() {
    const text = await (await this.mapFile.getFile()).text();
    const saved: Checkpoint[] = text ? JSON.parse(text) : [];
    for (const entry of saved) {
      const { index, sha256, source } = entry;
      if (!Number.isSafeInteger(index) || index < 0 || index >= this.count ||
          !sha256Pattern.test(sha256) || (source !== "HTTP" && source !== "P2P")) continue;
      const { start, length } = this.range(index);
      if (start + length > this.payload.getSize()) continue;
      const bytes = this.readAt(start, length);
      if (await blockHash(bytes) === sha256) this.blocks.set(index, entry);
    }
  }

  async snapshot() {
    return { checkpoints: [...this.blocks.values()], sourceFingerprint: await (await this.sourceFile.getFile()).text() };
  }

  async rememberSource(fingerprint: string) {
    const writable = await this.sourceFile.createWritable();
    try {
      await writable.write(fingerprint);
      await writable.close();
    } catch (error) {
      await writable.abort().catch(() => undefined);
      throw error;
    }
  }

  async commit(block: ReceivedBlock, source: BlockSource) {
    const t0 = performance.now();
    const index = block.offset / this.settings.blockSize;
    const { start, length } = this.range(index);
    const bytes = new Uint8Array(block.bytes.buffer as ArrayBuffer, block.bytes.byteOffset, block.bytes.byteLength);
    const hashed = await blockHash(bytes);
    const t1 = performance.now();
    if (block.offset !== start || bytes.length !== length || hashed !== block.expectedSha256) {
      throw new BlockIntegrityError(`Failed · Некорректная длина или SHA-256 блока ${index}.`);
    }
    const previous = this.blocks.get(index);
    if (previous?.sha256 === block.expectedSha256) return previous;
    if (previous) throw new Error(`Failed · Блок ${index} уже записан с другим SHA-256.`);

    if (this.payload.write(bytes, { at: start }) !== length)
      throw new Error(`Не удалось полностью записать блок ${index}.`);
    const t2 = performance.now();
    this.payload.flush();
    const t3 = performance.now();

    const checkpoint = { index, sha256: block.expectedSha256, source };
    const journal = [...this.blocks.values(), checkpoint];
    const writable = await this.mapFile.createWritable();
    try {
      await writable.write(JSON.stringify(journal));
      await writable.close();
    } catch (error) {
      await writable.abort().catch(() => undefined);
      throw error;
    }
    const t4 = performance.now();
    worker.postMessage({ e1: { commit: { stages: [t0, t1, t2, t3, t4], index } } });
    this.blocks.set(index, checkpoint);
    return checkpoint;
  }

  read(index: number) {
    if (!this.blocks.has(index)) throw new Error(`Блок ${index} отсутствует в карте OPFS.`);
    const { start, length } = this.range(index);
    return this.readAt(start, length);
  }

  async export(output: FileSystemFileHandle, reference: string | null) {
    const t0 = performance.now();
    if (this.blocks.size !== this.count || this.payload.getSize() !== this.settings.size)
      throw new Error("Failed · Карта OPFS не покрывает весь файл.");

    const digest = sha256.create();
    let expected = "";
    let digestMs = 0;
    const verified = this.stream().pipeThrough(new TransformStream<Uint8Array<ArrayBuffer>, Uint8Array<ArrayBuffer>>({
      transform(bytes, controller) {
        const started = performance.now();
        digest.update(bytes);
        digestMs += performance.now() - started;
        controller.enqueue(bytes);
      },
      flush() {
        expected = hex(digest.digest());
        // A failed check rejects the pipe and aborts the pending file replacement.
        if (reference !== null && reference !== expected)
          throw new Error(`Failed · SHA-256 собранного файла ${expected} расходится с ожидаемым.`);
      }
    }));
    const pipeStarted = performance.now();
    await verified.pipeTo(await output.createWritable());
    const pipeEnded = performance.now();
    const saved = await output.getFile();
    if (saved.size !== this.settings.size)
      throw new Error("Failed · Длина или SHA-256 сохранённого файла расходится с проверенной копией.");
    const hashStarted = performance.now();
    const verifiedAgain = await hashStream(saved.stream());
    const hashEnded = performance.now();
    if (verifiedAgain !== expected)
      throw new Error("Failed · Длина или SHA-256 сохранённого файла расходится с проверенной копией.");
    worker.postMessage({ e1: { export: {
      totalMs: performance.now() - t0, pipeMs: pipeEnded - pipeStarted, digestMs,
      readMs: this.exportReadMs, hashMs: hashEnded - hashStarted, blocks: this.count } } });
    return expected;
  }

  private readAt(start: number, length: number) {
    const bytes = new Uint8Array(length);
    if (this.payload.read(bytes, { at: start }) !== length)
      throw new Error("Не удалось прочитать сохранённый диапазон.");
    return bytes;
  }

  private stream() {
    let index = 0;
    return new ReadableStream<Uint8Array<ArrayBuffer>>({
      pull: controller => {
        if (index === this.count) controller.close();
        else {
          const started = performance.now();
          controller.enqueue(this.read(index++));
          this.exportReadMs += performance.now() - started;
        }
      }
    });
  }

  private get count() {
    return blockCount(this.settings.size, this.settings.blockSize);
  }

  private range(index: number) {
    return blockRange(index, this.settings.size, this.settings.blockSize);
  }
}

async function hashStream(stream: ReadableStream<Uint8Array>) {
  const digest = sha256.create();
  const reader = stream.getReader();
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) return hex(digest.digest());
      digest.update(value);
    }
  } finally {
    reader.releaseLock();
  }
}

let storage: OpfsFile | undefined;
async function execute(command: StorageCommand) {
  if (command.kind === "open") {
    if (storage) throw new Error("Хранилище уже открыто.");
    storage = await OpfsFile.open(command.settings);
    return storage.snapshot();
  }
  if (!storage) throw new Error("Хранилище ещё не открыто.");
  switch (command.kind) {
    case "rememberSource": return storage.rememberSource(command.fingerprint);
    case "commit": return storage.commit(command.block, command.source);
    case "read": return storage.read(command.index);
    case "export": return storage.export(command.output, command.reference);
  }
}

let queue = Promise.resolve();
worker.onmessage = ({ data }: MessageEvent<StorageRequest>) => {
  const respond = async () => {
    const { id, command } = data;
    try {
      const value = await execute(command);
      const message: StorageResponse = { id, value };
      if (value instanceof Uint8Array) worker.postMessage(message, [value.buffer]);
      else worker.postMessage(message);
    } catch (error) {
      const message: StorageResponse = { id, error: error instanceof Error ? error.message : "Ошибка OPFS.",
        integrity: error instanceof BlockIntegrityError };
      worker.postMessage(message);
    }
  };
  // Reads only address committed blocks and use explicit offsets.
  if (data.command.kind === "read") void respond();
  else queue = queue.then(respond);
};
