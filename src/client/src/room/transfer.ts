import { fetchBlock, fetchRange, SourceAccessError } from "../blocks/httpRange";
import { blockCount, blockHash, blockRange, type SourceLayout } from "../blocks/layout";
import { OpfsStorage } from "../blocks/OpfsStorage";
import { BlockIntegrityError } from "../blocks/BlockProcessor";
import type { Checkpoint, ExportProgress } from "../blocks/opfsMessages";
import { exchangeBlocks, type PeerReceipt } from "./BlockExchange";
import { BlockRecovery } from "./BlockRecovery";
import { e1 } from "../perf/e1";
import { Pulse } from "./latch";
import { RangeRevoked, type ErrorStage, type Participant, type RoomConnection, type RoomSnapshot } from "./RoomConnection";

export type TransferEvents = {
  status(message: string): void;
  stage(stage: ErrorStage): void;
  exportProgress?(value: ExportProgress): void;
  layout(count: number): void;
  checkpoint(checkpoint: Checkpoint, newlySavedBytes: number): void;
  activity(sender: string, active: boolean): void;
  received(receipt: PeerReceipt): void;
  replacement(submit: ((url: string) => void) | null): void;
  sourceError(error: unknown): void;
  integrityError(start: number, end: number): void;
};

async function checkSource(session: RoomConnection, url: string, blockSize: number, signal: AbortSignal) {
  const firstStarted = performance.now();
  const first = await fetchBlock(url, 0, blockSize, signal);
  const firstDuration = performance.now() - firstStarted;
  const layout = await session.selectSource(first.size, first.sha256);
  const controlIndex = layout.controlBlock;
  const controlStarted = performance.now();
  const control = controlIndex === null ? null : await fetchBlock(url, controlIndex, blockSize, signal, layout.size);
  const speed = 1000 * (first.bytes.length + (control?.bytes.length ?? 0)) /
    Math.max(1, firstDuration + (control ? performance.now() - controlStarted : 0));
  await session.verifySource(layout.size, first.sha256, control?.sha256 ?? null);
  return { first, control, layout, speed };
}

function fingerprintSource(url: string) {
  return blockHash(new TextEncoder().encode(url));
}

export async function transfer(
  session: RoomConnection, room: RoomSnapshot, member: Participant, url: string,
  output: FileSystemFileHandle, events: TransferEvents
) {
  const { blockSize } = room;
  const lifetime = new AbortController();
  const signal = AbortSignal.any([session.signal, lifetime.signal]);
  const known = new Map<number, Checkpoint>();
  const receiving = new Set<number>();
  const blocksChanged = new Pulse();
  const workChanged = new Pulse();
  let fileSize = 0;
  const record = (entry: Checkpoint, restored = false) => {
    const newlySaved = !restored && !known.has(entry.index);
    known.set(entry.index, entry);
    events.checkpoint(entry, newlySaved ? blockRange(entry.index, fileSize, blockSize).length : 0);
    blocksChanged.notify();
    workChanged.notify();
  };
  const storage = new OpfsStorage(record, events.exportProgress);
  const stopRoomListener = session.onRoom(() => workChanged.notify());
  let stopExchange: (() => void) | undefined;
  let startedWork = false;
  signal.addEventListener("abort", () => {
    stopExchange?.();
    stopRoomListener();
    storage.close();
  }, { once: true });

  try {
    events.stage("checking-source");
    events.status("Проверка контрольных блоков");
    const http = storage.processor("HTTP");
    const openLayout = async (layout: SourceLayout) => {
      fileSize = layout.size;
      events.layout(blockCount(layout.size, blockSize));
      const restored = await storage.open({ room: room.id, size: layout.size, blockSize });
      for (const saved of restored.checkpoints) record(saved, true);
      return restored.sourceFingerprint;
    };
    const saveControls = async (checked: Awaited<ReturnType<typeof checkSource>>, fingerprint: string) => {
      const { first, control, layout } = checked;
      await http.process({ offset: 0, bytes: first.bytes, expectedSha256: first.sha256 }, signal);
      if (control !== null && layout.controlBlock !== null) {
        const { start } = blockRange(layout.controlBlock, layout.size, blockSize);
        await http.process({ offset: start, bytes: control.bytes, expectedSha256: control.sha256 }, signal);
      }
      await storage.rememberSource(fingerprint);
    };
    let layout = room.source?.complete ? room.source : null;
    const restoredFingerprint = layout && await openLayout(layout);
    const fingerprint = await fingerprintSource(url);
    let speed = 0;
    if (layout && restoredFingerprint === fingerprint && known.get(0)?.sha256 === layout.firstSha256 &&
        (layout.controlBlock === null || known.get(layout.controlBlock)?.sha256 === layout.controlSha256)) {
      await session.verifySource(layout.size, layout.firstSha256, layout.controlSha256);
    } else {
      const checked = await checkSource(session, url, blockSize, signal);
      if (!layout) await openLayout(checked.layout);
      await saveControls(checked, fingerprint);
      layout = checked.layout;
      speed = checked.speed;
    }

    const { size } = layout;
    const count = blockCount(size, blockSize);
    const range = (index: number) => blockRange(index, size, blockSize);
    const recovery = new BlockRecovery(workChanged, index => {
      const { start, end } = range(index);
      events.integrityError(start, end);
      void session.rejectBlock(index).catch(() => undefined);
    });
    await session.beginWork([...known.keys()], speed);
    startedWork = true;
    stopExchange = session.onPeer(binding => {
      void exchangeBlocks(binding, { storage, known, receiving, blocksChanged, range, events, session, recovery, signal });
    });

    events.stage("downloading");
    events.status("Загрузка и обмен блоками");
    let finishedLease: string | undefined;
    let source: string | null = url;
    let candidate: string | undefined;
    async function pauseSource(error: SourceAccessError) {
      source = null;
      await session.setSourceAvailability(false);
      events.status("Обмен блоками продолжается через WebRTC");
      events.sourceError(error);
      events.replacement(next => {
        candidate = next;
        workChanged.notify();
      });
    }
    while (true) {
      signal.throwIfAborted();
      if (candidate) {
        const next = candidate;
        candidate = undefined;
        events.sourceError(null);
        try {
          const checked = await checkSource(session, next, blockSize, signal);
          await saveControls(checked, await fingerprintSource(next));
          await session.setSourceAvailability(true, checked.speed);
          source = next;
          candidate = undefined;
          events.replacement(null);
          events.status("Загрузка и обмен блоками");
        } catch (error) {
          signal.throwIfAborted();
          events.sourceError(error);
          if (candidate) continue;
        }
      }
      const retry = recovery.nextHttp;
      if (source && retry) {
        try {
          const block = await fetchBlock(source, retry.index, blockSize, signal, size);
          await http.process({ offset: range(retry.index).start, bytes: block.bytes, expectedSha256: retry.sha256 }, signal);
          recovery.accept(retry.index);
          await session.commitPeer(retry.index);
        } catch (error) {
          if (error instanceof BlockIntegrityError) recovery.fail(retry.index);
          else if (error instanceof SourceAccessError) await pauseSource(error);
          else throw error;
        }
        continue;
      }
      const job = session.snapshot.assignments.find(lease => lease.participantId === member.id);
      if (source && session.online && job && job.id !== finishedLease) {
        const rejected = recovery.rejectedInRange(job.firstBlock, job.endBlock);
        if (rejected) {
          await session.rejectBlock(rejected.index, job.id);
          continue;
        }
        const rangeSignal = AbortSignal.any([signal, session.startRange(job)]);
        try {
          await fetchRange(source, job.firstBlock, job.endBlock, size, blockSize, rangeSignal, async (bytes, index, rate) => {
            if (!recovery.rejectedInRange(index, index + 1)) {
              const tHash = performance.now();
              const sha256 = await blockHash(bytes);
              const tProcess = performance.now();
              await http.process({ offset: range(index).start, bytes, expectedSha256: sha256 }, signal);
              e1.span("http.blockHash", "http", tHash, tProcess, index);
              e1.span("http.workerCommit", "http", tProcess, performance.now(), index);
            }
            const tRpc = performance.now();
            const stop = await session.commitHttp(job.id, index, rate);
            e1.span("http.rpc", "http", tRpc, performance.now(), index);
            return !stop || index + 1 === job.endBlock;
          }, active => events.activity("HTTP", active));
          finishedLease = job.id;
          await session.endWork(job.id);
        } catch (error) {
          if (rangeSignal.reason instanceof RangeRevoked) {
            finishedLease = job.id;
            continue;
          }
          if (!(error instanceof SourceAccessError)) throw error;
          await pauseSource(error);
        }
      } else if (known.size === count) {
        break;
      } else {
        await workChanged.wait(signal);
      }
    }
    stopRoomListener();
    events.replacement(null);
    events.sourceError(null);

    events.stage("saving");
    events.status("Проверка SHA-256 и сохранение копии");
    const peerDigest = session.snapshot.participants.find(other => other.digest)?.digest ?? null;
    const digest = await storage.export(output, room.reference ?? peerDigest);
    await session.reportDigest(digest);
    return { digest };
  } catch (error) {
    events.replacement(null);
    lifetime.abort(error);
    if (startedWork && !session.signal.aborted) await session.cancelWork().catch(() => undefined);
    throw error;
  }
}
