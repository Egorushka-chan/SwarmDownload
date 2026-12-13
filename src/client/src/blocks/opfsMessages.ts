import type { ReceivedBlock } from "./BlockProcessor";

export type ExportProgress = { phase: "assembly" | "verification"; processed: number };

export type BlockSource = "HTTP" | "P2P";
export type Checkpoint = { index: number; sha256: string; source: BlockSource; senderId?: string };
export type OpenStorage = { room: string; size: number; blockSize: number };
export type StorageSnapshot = { checkpoints: Checkpoint[]; sourceFingerprint: string };
export type StorageCommand =
  | { kind: "open"; settings: OpenStorage }
  | { kind: "rememberSource"; fingerprint: string }
  | { kind: "commit"; block: ReceivedBlock; source: BlockSource; senderId?: string }
  | { kind: "read"; index: number }
  | { kind: "export"; output: FileSystemFileHandle; reference: string | null };

export type StorageRequest = { id: number; command: StorageCommand };
export type StorageResponse = { id: number; value: unknown } | { id: number; error: string; integrity: boolean };

/** E1 instrumentation breadcrumbs posted by the worker; not a command/response pair. */
export type E1Breadcrumb = {
  commit?: { stages: number[]; index: number };
  export?: Record<string, number>;
};
export type StorageBreadcrumb = { e1: E1Breadcrumb };
