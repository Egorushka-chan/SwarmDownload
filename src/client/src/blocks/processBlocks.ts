import type { BlockProcessor, ReceivedBlock } from "./BlockProcessor";

/** Wait for each strategy call before pulling more data from the producer. */
export async function processBlocks(
  source: AsyncIterable<ReceivedBlock>,
  processor: BlockProcessor,
  signal: AbortSignal
): Promise<void> {
  signal.throwIfAborted();
  for await (const block of source) {
    signal.throwIfAborted();
    await processor.process(block, signal);
  }
}
