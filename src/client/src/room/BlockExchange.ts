import type { OpfsStorage } from "../blocks/OpfsStorage";
import { BlockIntegrityError } from "../blocks/BlockProcessor";
import { e1 } from "../perf/e1";
import type { Checkpoint } from "../blocks/opfsMessages";
import type { Route } from "./PeerConnection";
import type { Pulse } from "./latch";
import type { RoomConnection, RoomPeer } from "./RoomConnection";
import type { BlockRecovery } from "./BlockRecovery";

type Range = { start: number; end: number; length: number };
export type PeerReceipt = Checkpoint & { start: number; end: number; route: Route | null; peer: string };

type Exchange = {
  storage: OpfsStorage;
  known: ReadonlyMap<number, Checkpoint>;
  receiving: Set<number>;
  blocksChanged: Pulse;
  range(index: number): Range;
  events: { received(receipt: PeerReceipt): void; activity(sender: string, active: boolean): void };
  session: RoomConnection;
  recovery: BlockRecovery;
  signal: AbortSignal;
};

export async function exchangeBlocks({ peer, member, blocks }: RoomPeer, exchange: Exchange) {
  const { storage, known, receiving, range, events, session, blocksChanged, recovery } = exchange;
  const signal = AbortSignal.any([exchange.signal, peer.signal]);
  const p2p = storage.processor("P2P", member.id);
  let pending: number | undefined;
  let detach: (() => void) | undefined;
  function release() {
    if (pending !== undefined) receiving.delete(pending);
    pending = undefined;
  }
  try {
    await peer.waitForChannel(signal);
    const channel = await blocks.wait(signal);
    const wanted = new Set<number>();
    await channel.ready({
      receiving: active => events.activity(member.id, active),
      range: (index, sha256) => {
        const bounds = range(index);
        const expected = recovery.expected(index, member.id, sha256);
        if (known.has(index) || expected === null) return "skip";
        if (receiving.has(index)) return "busy";
        receiving.add(index);
        pending = index;
        return { ...bounds, sha256: expected };
      },
      commit: async (block, index) => {
        try {
          const firstCopy = !known.has(index);
          const tWorker = performance.now();
          await p2p.process(block, signal);
          const tRpc = performance.now();
          if (recovery.has(index)) recovery.accept(index);
          await session.commitPeer(index);
          e1.span("commit.worker", member.slot, tWorker, tRpc, index);
          e1.span("commit.rpc", member.slot, tRpc, performance.now(), index);
          if (firstCopy) {
            const { start, end } = range(index);
            events.received({ index, sha256: block.expectedSha256, source: "P2P", start, end,
              route: await peer.route(), peer: member.slot });
          }
          return true;
        } catch (error) {
          if (!(error instanceof BlockIntegrityError)) throw error;
          recovery.rejected(index, block.expectedSha256, member.id);
          return false;
        } finally {
          release();
        }
      },
      want(index) {
        if (!known.has(index)) return false;
        wanted.add(index);
        blocksChanged.notify();
        return true;
      }
    }, signal);
    detach = recovery.attach(member.id, index => channel.requestCopy(index, signal));

    const offered = new Set<number>();
    while (true) {
      signal.throwIfAborted();
      let deferred = false;
      for (const { index, sha256 } of known.values()) {
        for (const request of wanted) {
          const copy = known.get(request)!;
          if (await channel.sendBlock(request, copy.sha256, () => storage.read(request), signal)) {
            wanted.delete(request);
            offered.add(request);
          } else deferred = true;
        }
        if (offered.has(index)) continue;
        if (await channel.sendBlock(index, sha256, () => storage.read(index), signal)) offered.add(index);
        else deferred = true;
      }
      if (wanted.size > 0 && !deferred) continue;
      if (deferred) {
        const retry = AbortSignal.timeout(250);
        await blocksChanged.wait(AbortSignal.any([signal, retry])).catch(error => {
          if (!retry.aborted || signal.aborted) throw error;
        });
      } else {
        await blocksChanged.wait(signal);
      }
    }
  } catch (error) {
    if (!signal.aborted) peer.close(error instanceof Error ? error : undefined);
  } finally {
    events.activity(member.id, false);
    detach?.();
    release();
  }
}
