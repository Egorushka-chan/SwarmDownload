import { probeSourceSize } from "./httpRange";

export type StorageEstimate = { fileBytes: number; opfsAvailable: number | null };

export async function estimateStorage(url: string, roomSize: number | undefined, signal: AbortSignal) {
  const fileBytes = roomSize ?? await probeSourceSize(url, signal);
  const estimate = await navigator.storage?.estimate?.().catch(() => undefined);
  const { quota, usage } = estimate ?? {};
  const opfsAvailable = quota !== undefined && usage !== undefined && Number.isFinite(quota) && Number.isFinite(usage)
    ? Math.max(0, quota - usage) : null;
  return { fileBytes, opfsAvailable };
}
