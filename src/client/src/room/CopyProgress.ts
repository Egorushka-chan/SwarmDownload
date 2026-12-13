import type { Checkpoint, ExportProgress } from "../blocks/opfsMessages";
import { blockRange } from "../blocks/layout";

export type CopyProgress = {
  httpBytes: number;
  peerBytes: number;
  contributors: Record<string, number>;
  receiving: string[];
  httpActive: boolean;
  phase?: ExportProgress["phase"] | null;
  processed?: number;
  issue?: "source" | "integrity" | "storage" | "transfer" | null;
  stage: "checking-source" | "downloading" | "saving" | "completed" | "failed";
};

export function copyProgress(blocks: ReadonlyMap<number, Checkpoint>, size: number, blockSize: number,
  inputs: ReadonlySet<string>, stage: CopyProgress["stage"]): CopyProgress {
  const contributors: Record<string, number> = Object.create(null);
  let httpBytes = 0, peerBytes = 0;
  for (const { index, source, senderId } of blocks.values()) {
    const { length } = blockRange(index, size, blockSize);
    if (source === "HTTP") httpBytes += length;
    else {
      peerBytes += length;
      if (senderId) contributors[senderId] = (contributors[senderId] ?? 0) + length;
    }
  }
  return { httpBytes, peerBytes, contributors, stage, httpActive: inputs.has("HTTP"),
    receiving: [...inputs].filter(id => id !== "HTTP") };
}
