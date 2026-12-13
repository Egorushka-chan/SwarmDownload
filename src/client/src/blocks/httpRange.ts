import { blockHash, blockRange } from "./layout";

export class SourceAccessError extends Error {
  constructor(status: number) {
    super(`Источник отклонил ссылку (HTTP ${status}). Введите новую личную ссылку.`);
  }
}

export async function probeSourceSize(url: string, signal: AbortSignal) {
  const { size, body } = await openRange(url, { start: 0, end: 0 }, signal);
  await body.cancel().catch(() => undefined);
  return size;
}

export async function fetchBlock(
  url: string, index: number, blockSize: number, signal: AbortSignal, knownSize?: number
) {
  const request = knownSize === undefined ? { start: 0, end: blockSize - 1 }
    : blockRange(index, knownSize, blockSize);
  const { size, end, body } = await openRange(url, request, signal, knownSize);
  let bytes!: Uint8Array<ArrayBuffer>;
  await readBlocks(body, request.start, end, blockSize, value => {
    bytes = value;
    return Promise.resolve(true);
  });
  return { size, bytes, sha256: await blockHash(bytes) };
}

export async function fetchRange(
  url: string, first: number, endBlock: number, size: number, blockSize: number, signal: AbortSignal,
  commit: (bytes: Uint8Array<ArrayBuffer>, index: number, speed: number) => Promise<boolean>,
  activity?: (active: boolean) => void
) {
  const start = blockRange(first, size, blockSize).start;
  const end = blockRange(endBlock - 1, size, blockSize).end;
  const started = performance.now();
  const { body } = await openRange(url, { start, end }, signal, size);
  activity?.(true);
  await readBlocks(body, start, end, blockSize, (bytes, offset) => {
    const speed = (offset + bytes.length - start) * 1000 / Math.max(1, performance.now() - started);
    return commit(bytes, offset / blockSize, speed);
  }).finally(() => activity?.(false));
}

async function openRange(url: string, request: { start: number; end: number }, signal: AbortSignal, knownSize?: number) {
  const range = `${request.start}-${request.end}`;
  let response: Response;
  try {
    response = await fetch(url, {
      headers: { Range: `bytes=${range}` },
      credentials: "omit", referrerPolicy: "no-referrer", cache: "no-store", signal
    });
  } catch {
    signal.throwIfAborted();
    throw new Error(`Диапазон ${range} недоступен. Проверьте ссылку и CORS источника.`);
  }

  const match = /^bytes (\d+)-(\d+)\/(\d+)$/.exec(response.headers.get("Content-Range") ?? "");
  const size = Number(match?.[3]);
  const start = Number(match?.[1]);
  const end = Number(match?.[2]);
  if (response.status !== 206 || !response.body || !Number.isSafeInteger(size) || size < 1 ||
      (knownSize !== undefined && size !== knownSize) ||
      start !== request.start || start >= size || end !== Math.min(size - 1, request.end)) {
    await response.body?.cancel().catch(() => undefined);
    if ([401, 403, 410].includes(response.status)) throw new SourceAccessError(response.status);
    throw new Error(`Failed · Некорректный HTTP ${response.status} или Content-Range для ${range}.`);
  }

  return { size, end, body: response.body };
}

async function readBlocks(body: ReadableStream<Uint8Array>, start: number, end: number, blockSize: number,
  commit: (bytes: Uint8Array<ArrayBuffer>, offset: number) => Promise<boolean>) {
  const reader = body.getReader();
  let offset = start;
  let length = 0;
  let bytes = new Uint8Array(Math.min(blockSize, end - offset + 1));
  let complete = false;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      for (let position = 0; position < value.length;) {
        if (offset > end) throw new Error("Длина диапазона превышена.");
        const part = Math.min(value.length - position, bytes.length - length);
        bytes.set(value.subarray(position, position + part), length);
        position += part;
        length += part;
        if (length === bytes.length) {
          const next = offset + length;
          if (!await commit(bytes, offset)) return;
          offset = next;
          length = 0;
          if (offset <= end) bytes = new Uint8Array(Math.min(blockSize, end - offset + 1));
        }
      }
    }
    if (offset !== end + 1) throw new Error(`Получен неполный диапазон ${start}-${end}.`);
    complete = true;
  } finally {
    if (!complete) await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}
