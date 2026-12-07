/** Storage and transfer adapters must agree on byte offsets and the expected digest. */
export interface ReceivedBlock {
  readonly offset: number;
  readonly bytes: Uint8Array;
  readonly expectedSha256: string;
}

/** Replaceable processing strategy shared by HTTP and peer receivers.
 * Resolve only after verified bytes are committed; reject on failure.
 */
export interface BlockProcessor {
  process(block: ReceivedBlock, signal: AbortSignal): Promise<void>;
}

export class BlockIntegrityError extends Error {}
