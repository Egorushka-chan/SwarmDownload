import type { CopyProgress } from "./CopyProgress";
import { HubConnectionBuilder, type HubConnection } from "@microsoft/signalr";
import type { Slot, SourceLayout } from "../blocks/layout";
import { PeerConnection, type PeerSignal, type Route } from "./PeerConnection";
import { PeerBlocks } from "./PeerBlocks";
import { Latch } from "./latch";

export type Participant = {
  id: string; name: string; slot: Slot; sourceVerified: boolean; digest: string | null;
  httpBytesPerSecond: number | null; progress?: CopyProgress | null;
};
export type RangeLease = { id: string; participantId: string; firstBlock: number; endBlock: number; stopRequested: boolean };
export type RoomSnapshot = {
  id: string;
  reference: string | null;
  source: SourceLayout | null;
  participants: Participant[];
  blockSize: number;
  revision: number;
  assignments: RangeLease[];
  recovering: boolean;
};
export type DiagnosticIds = { roomId: string; participantId: string };
export type DownloadStage = "ready" | "preflight" | "checking-source" | "downloading" | "saving" | "completed";
export type ErrorStage = Exclude<DownloadStage, "ready" | "completed">;
export type DownloadErrorCode = "SOURCE_ACCESS" | "SOURCE_CHECK_FAILED" | "STORAGE_CHECK_FAILED" |
  "BLOCK_INTEGRITY" | "TRANSFER_FAILED" | "SAVE_FAILED" | "PEER_DIGEST_MISMATCH";
type JoinedRoom = { room: RoomSnapshot; ice: RTCConfiguration; participantId: string; resumeProof: string;
  diagnostics: DiagnosticIds };
type RunningRange = { id: string; nextBlock: number; endBlock: number };
export class RangeRevoked extends Error {}
type WorkRecovery = {
  saved: Set<number>; rejected: Set<number>; speed: number; sourceAvailable: boolean;
  range: RunningRange | null; digest: string | null;
};
export type Entrance = { name: string } & (
  { invitation: string } | { key: string; reference: string | null });
type Events = {
  room(room: RoomSnapshot, participantId: string): void;
  route(id: string, route: Route | null): void;
  transport(connected: boolean): void;
};

export type RoomPeer = { member: Participant; peer: PeerConnection; blocks: Latch<PeerBlocks> };
type SignallingPeer = RoomPeer & { queue: Promise<void> };

export class RoomConnection {
  private readonly hub: HubConnection = new HubConnectionBuilder().withUrl("/room").build();
  private readonly lifetime = new AbortController();
  private joined?: JoinedRoom;
  private room?: RoomSnapshot;
  private readonly peers = new Map<string, SignallingPeer>();
  private readonly peerListeners = new Set<(peer: RoomPeer) => void>();
  private readonly roomListeners = new Set<() => void>();
  private readonly signals: { from: string; signal: PeerSignal }[] = [];
  private progress?: CopyProgress;
  private publishing = false;
  private closed = false;
  private connected = false;
  private reconnecting = false;
  private replay?: (() => Promise<unknown>)[];
  private deferredRoom?: RoomSnapshot;
  private name = "";
  private sourceVerified = false;
  private work?: WorkRecovery;
  private running?: { id: string; controller: AbortController };

  constructor(private readonly events: Events) {
    this.hub.on("RoomChanged", (room: RoomSnapshot) => {
      if (this.reconnecting) {
        if (!this.deferredRoom || room.revision >= this.deferredRoom.revision) this.deferredRoom = room;
      } else this.update(room);
    });
    this.hub.on("PeerSignal", (from: string, kind: PeerSignal["kind"], payload: PeerSignal["payload"]) => {
      this.signals.push({ from, signal: { kind, payload } as PeerSignal });
      this.receiveSignals();
    });
    this.hub.onclose(() => {
      if (this.closed || !this.joined || this.reconnecting) return;
      this.connected = false;
      this.reconnecting = true;
      this.events.transport(false);
      void this.reconnect();
    });
  }

  get signal() { return this.lifetime.signal; }
  get snapshot() { return this.room!; }
  get online() { return this.connected; }
  get diagnostics() { return this.joined!.diagnostics; }

  onRoom(listener: () => void) {
    this.roomListeners.add(listener);
    return () => { this.roomListeners.delete(listener); };
  }

  onPeer(listener: (peer: RoomPeer) => void) {
    this.peerListeners.add(listener);
    for (const peer of this.peers.values()) listener(peer);
    return () => { this.peerListeners.delete(listener); };
  }

  async enter(entrance: Entrance) {
    await this.hub.start();
    this.joined = "invitation" in entrance
      ? await this.hub.invoke<JoinedRoom>("Join", entrance.invitation, entrance.name)
      : await this.hub.invoke<JoinedRoom>("Create", entrance.name, entrance.key, entrance.reference);
    this.name = entrance.name;
    this.connected = true;
    this.update(this.joined.room);
  }

  selectSource(size: number, firstSha256: string) {
    return this.hub.invoke<SourceLayout>("SelectSource", size, firstSha256);
  }

  async verifySource(size: number, firstSha256: string, controlSha256: string | null) {
    await this.hub.invoke<void>("VerifySource", size, firstSha256, controlSha256);
    this.sourceVerified = true;
  }

  async beginWork(saved: number[], speed: number) {
    this.work = { saved: new Set(saved), rejected: new Set(), speed, sourceAvailable: true, range: null, digest: null };
    await this.workCall(() => this.hub.invoke("BeginWork", saved, speed));
  }

  setSourceAvailability(available: boolean, speed = 0) {
    if (this.work) {
      this.work.sourceAvailable = available;
      if (available) this.work.speed = speed;
      else this.work.range = null;
    }
    return this.workCall(() => this.hub.invoke("SetSourceAvailability", available, speed));
  }

  startRange(lease: RangeLease) {
    if (this.work) this.work.range = { id: lease.id, nextBlock: lease.firstBlock, endBlock: lease.endBlock };
    const controller = new AbortController();
    this.running = { id: lease.id, controller };
    return controller.signal;
  }

  async commitHttp(lease: string, index: number, speed: number) {
    const work = this.work!;
    if (!work.rejected.has(index)) work.saved.add(index);
    work.speed = speed;
    if (work.range?.id === lease) work.range.nextBlock = index + 1;
    const update = await this.workCall(async () => {
      if (this.snapshot.assignments.some(job => job.id === lease))
        return this.hub.invoke<RoomSnapshot>("CommitHttpBlock", lease, index, speed);
      if (!work.rejected.has(index)) await this.hub.invoke("CommitPeerBlock", index);
    });
    if (!update) return false;
    this.update(update);
    return this.snapshot.assignments.some(job => job.id === lease && job.stopRequested);
  }

  commitPeer(index: number) {
    this.work?.saved.add(index);
    return this.workCall(() => this.hub.invoke("CommitPeerBlock", index));
  }

  rejectBlock(index: number, unstartedLease: string | null = null) {
    this.work?.rejected.add(index);
    return this.workCall(() => this.hub.invoke("RejectBlock", index, unstartedLease));
  }

  endWork(lease: string) {
    if (this.running?.id === lease) this.running = undefined;
    if (this.work?.range?.id === lease) this.work.range = null;
    return this.workCall(async () => {
      if (this.snapshot.assignments.some(job => job.id === lease)) await this.hub.invoke("EndWork", lease);
    });
  }

  cancelWork() {
    this.work = undefined;
    return this.workCall(() => this.hub.invoke<void>("CancelWork"));
  }

  reportDigest(digest: string) {
    if (this.work) this.work.digest = digest;
    return this.workCall(() => this.hub.invoke<void>("ReportDigest", digest));
  }

  // Keep only the newest snapshot while SignalR is busy. UI updates never delay a block ACK.
  reportProgress(progress: CopyProgress) {
    this.progress = progress;
    if (this.connected && !this.publishing) void this.publishProgress();
  }

  private async publishProgress() {
    this.publishing = true;
    try {
      while (this.connected && this.progress && !this.closed) {
        const sent = this.progress;
        await this.hub.invoke("ReportProgress", sent);
        if (sent === this.progress) break;
      }
    } catch {
      // Resume republishes the full state. Older servers still support the transfer.
    } finally { this.publishing = false; }
  }

  reportDownloadError(stage: ErrorStage, code: DownloadErrorCode) {
    if (this.connected) void this.hub.invoke("ReportDownloadError", stage, code).catch(() => undefined);
  }

  close() {
    this.closed = true;
    this.lifetime.abort(new Error("Вы вышли из комнаты."));
    for (const { peer } of this.peers.values()) peer.close();
    void this.hub.stop();
  }

  private async workCall<T>(call: () => Promise<T>) {
    if (!this.connected) {
      this.replay?.push(call);
      return;
    }
    try { return await call(); }
    catch (error) {
      if (this.hub.state === "Connected") throw error;
      // The next Resume carries the locally committed state.
    }
  }

  private async reconnect() {
    while (!this.closed) {
      try {
        await this.hub.start();
        const previous = this.joined!;
        const peers = new Set([...this.peers.values()].filter(({ peer }) => peer.open).map(({ member }) => member.id));
        for (const { participantId } of this.snapshot.assignments) {
          if (participantId !== previous.participantId) peers.add(participantId);
        }
        const work = this.work;
        const range = work?.range;
        const state = work && { ...work, saved: [...work.saved], rejected: [...work.rejected],
          range: range && range.nextBlock < range.endBlock ? { ...range } : null };
        this.deferredRoom = undefined;
        this.replay = [];
        const slot = previous.room.participants.find(member => member.id === previous.participantId)!.slot;
        const admission = await this.hub.invoke<JoinedRoom>("Resume", previous.room.id,
          previous.participantId, this.name, slot, previous.resumeProof, [...peers], this.sourceVerified, state ?? null);
        this.joined = admission;
        this.room = admission.room;
        if (state?.range && !admission.room.assignments.some(job => job.id === state.range?.id) &&
            this.running?.id === state.range.id) {
          this.running.controller.abort(new RangeRevoked());
          this.running = undefined;
          if (this.work?.range?.id === state.range.id) this.work.range = null;
        }
        while (this.replay.length) {
          const call = this.replay.shift()!;
          await call();
        }
        const latest = this.deferredRoom ?? admission.room;
        this.connected = true;
        this.reconnecting = false;
        this.replay = undefined;
        this.update(latest);
        this.events.transport(true);
        if (this.progress) this.reportProgress(this.progress);
        return;
      } catch {
        this.replay = undefined;
        await this.hub.stop();
        await new Promise(resolve => window.setTimeout(resolve, 1000));
      }
    }
  }

  private update(room: RoomSnapshot) {
    if (!this.room || room.revision >= this.room.revision) this.room = room;
    if (!this.joined) return;
    const id = this.joined.participantId;
    this.events.room(this.room, id);
    for (const [other, { peer }] of this.peers) {
      if (this.room.recovering) continue;
      if (this.room.participants.some(member => member.id === other)) continue;
      peer.close();
      this.peers.delete(other);
    }
    const position = this.room.participants.findIndex(member => member.id === id);
    this.room.participants.forEach((member, index) => {
      if (member.id !== id && !this.peers.has(member.id)) this.connectPeer(member, position < index);
    });
    this.receiveSignals();
    for (const listener of this.roomListeners) listener();
  }

  private connectPeer(member: Participant, offer: boolean) {
    const blocks = new Latch<PeerBlocks>();
    const peer = new PeerConnection(this.joined!.ice,
      signal => this.connected ? this.hub.invoke("Signal", member.id, signal.kind, signal.payload) : Promise.resolve(),
      channel => blocks.set(new PeerBlocks(channel, peer.signal, error => peer.close(error), () => peer.maxMessageSize, member.slot)),
      route => this.events.route(member.id, route));
    const binding = { member, peer, blocks, queue: Promise.resolve() };
    this.peers.set(member.id, binding);
    for (const listener of this.peerListeners) listener(binding);
    if (offer)
      void peer.offer().catch(() => peer.close(new Error("Не удалось открыть WebRTC DataChannel.")));
  }

  private receiveSignals() {
    if (!this.joined || this.reconnecting) return;
    for (const { from, signal } of this.signals.splice(0)) {
      const binding = this.peers.get(from);
      if (!binding) continue;
      const { peer } = binding;
      binding.queue = binding.queue.then(async () => {
        if (!peer.signal.aborted) await peer.receive(signal);
      }).catch(() => peer.close(new Error("Не удалось применить сигнал WebRTC.")));
    }
  }
}

export function displayError(error: unknown) {
  if (!(error instanceof Error)) return "Операция завершилась ошибкой.";
  const hubError = /HubException: (.+)/.exec(error.message);
  return hubError?.[1] ?? error.message;
}
