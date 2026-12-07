export type SourceLayout = {
  size: number;
  firstSha256: string;
  controlBlock: number | null;
  controlSha256: string | null;
  complete: boolean;
};

export type Slot = "A" | "B" | "C";

export function blockCount(size: number, blockSize: number) {
  return Math.ceil(size / blockSize);
}

export function blockRange(index: number, size: number, blockSize: number) {
  if (!Number.isSafeInteger(index) || index < 0 || index >= blockCount(size, blockSize))
    throw new Error("Недопустимый номер блока.");
  const start = index * blockSize;
  const length = Math.min(blockSize, size - start);
  return { start, length, end: start + length - 1 };
}

export const sha256Pattern = /^[a-f0-9]{64}$/;
export function hex(bytes: Uint8Array) {
  return Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
}

export async function blockHash(bytes: Uint8Array<ArrayBuffer>) {
  return hex(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)));
}
