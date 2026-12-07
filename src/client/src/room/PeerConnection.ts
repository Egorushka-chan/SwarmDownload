import { Latch } from "./latch";

export type PeerSignal =
  | { kind: "offer" | "answer"; payload: RTCSessionDescriptionInit }
  | { kind: "ice"; payload: RTCIceCandidateInit };

export type Route = {
  local: string;
  remote: string;
  protocol: string;
  relayProtocol: string | null;
};

export function routeName(route: Route) {
  return [route.local, route.remote].includes("relay") ? "TURN" : "Напрямую";
}

export class PeerConnection {
  private readonly rtc: RTCPeerConnection;
  private readonly candidates: RTCIceCandidateInit[] = [];
  private readonly opened = new Latch<RTCDataChannel>();
  private readonly lifetime = new AbortController();
  private channel?: RTCDataChannel;
  private statsTimer: number;

  constructor(
    ice: RTCConfiguration,
    private readonly send: (signal: PeerSignal) => Promise<void>,
    private readonly onChannel: (channel: RTCDataChannel) => void,
    onRoute: (route: Route | null) => void
  ) {
    this.rtc = new RTCPeerConnection(ice);
    this.rtc.onicecandidate = event => {
      if (event.candidate) void this.send({ kind: "ice", payload: event.candidate.toJSON() }).catch(this.fail);
    };
    this.rtc.ondatachannel = event => this.attach(event.channel);
    this.rtc.onconnectionstatechange = () => {
      if (this.rtc.connectionState === "failed")
        this.close(new Error("Не удалось установить WebRTC-соединение."));
    };
    this.statsTimer = window.setInterval(() => {
      if (this.channel?.readyState === "open")
        void this.route().then(onRoute).catch(this.fail);
    }, 500);
    this.signal.addEventListener("abort", () => onRoute(null), { once: true });
  }

  get signal() { return this.lifetime.signal; }
  get open() { return this.channel?.readyState === "open" && !this.signal.aborted; }
  get maxMessageSize() { return this.rtc.sctp?.maxMessageSize || 16 * 1024; }

  async offer() {
    this.attach(this.rtc.createDataChannel("swarm-blocks"));
    await this.rtc.setLocalDescription(await this.rtc.createOffer());
    await this.send({ kind: "offer", payload: this.rtc.localDescription!.toJSON() });
  }

  async receive(signal: PeerSignal) {
    if (signal.kind === "ice") {
      if (this.rtc.remoteDescription) await this.rtc.addIceCandidate(signal.payload);
      else this.candidates.push(signal.payload);
      return;
    }
    await this.rtc.setRemoteDescription(signal.payload);
    for (const candidate of this.candidates.splice(0)) await this.rtc.addIceCandidate(candidate);
    if (signal.kind === "offer") {
      await this.rtc.setLocalDescription(await this.rtc.createAnswer());
      await this.send({ kind: "answer", payload: this.rtc.localDescription!.toJSON() });
    }
  }

  waitForChannel(signal: AbortSignal) {
    return this.opened.wait(AbortSignal.any([signal, this.signal]));
  }

  async route(): Promise<Route | null> {
    const report = await this.rtc.getStats();
    for (const transport of report.values()) {
      if (transport.type !== "transport" || !transport.selectedCandidatePairId) continue;
      const pair = report.get(transport.selectedCandidatePairId);
      const local = pair && report.get(pair.localCandidateId);
      const remote = pair && report.get(pair.remoteCandidateId);
      if (local?.candidateType && remote?.candidateType)
        return { local: local.candidateType, remote: remote.candidateType,
          protocol: local.protocol, relayProtocol: local.relayProtocol ?? null };
    }
    return null;
  }

  close(reason = new Error("Соединение с участником закрыто.")) {
    if (this.signal.aborted) return;
    this.lifetime.abort(reason);
    window.clearInterval(this.statsTimer);
    this.rtc.close();
  }

  private fail = () => this.close(new Error("Не удалось согласовать WebRTC-соединение."));

  private attach(channel: RTCDataChannel) {
    if (this.channel || channel.label !== "swarm-blocks") {
      channel.close();
      return;
    }
    this.channel = channel;
    channel.binaryType = "arraybuffer";
    this.onChannel(channel);
    const open = () => this.opened.set(channel);
    if (channel.readyState === "open") open();
    else channel.addEventListener("open", open, { once: true });
    channel.addEventListener("close", () => this.close(), { once: true });
  }
}
