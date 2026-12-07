import type { ReceivedBlock } from "./BlockProcessor";

export type BlockSource = "HTTP" | "P2P";
export type Checkpoint = { index: number; sha256: string; source: BlockSource };
export type OpenStorage = { room: string; size: number; blockSize: number };
export type StorageSnapshot = { checkpoints: Checkpoint[]; sourceFingerprint: string };
export type StorageCommand =
  | { kind: "open"; settings: OpenStorage }
  | { kind: "rememberSource"; fingerprint: string }
  | { kind: "commit"; block: ReceivedBlock; source: BlockSource }
  | { kind: "read"; index: number }
  | { kind: "export"; output: FileSystemFileHandle; reference: string | null };

export type StorageRequest = { id: number; command: StorageCommand };
export type StorageResponse = { id: number; value: unknown } | { id: number; error: string; integrity: boolean };
