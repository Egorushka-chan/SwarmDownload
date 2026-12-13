"use strict";

// Same bulk framing and backpressure as the audit's isolated DataChannel benchmark.
const FRAME = 64 * 1024;
const HIGH_WATER = 1024 * 1024;
const peers = new Map();
const status = document.getElementById("status");
const token = location.hash.slice(1);
let slot;
let total;

async function exchange(body, timeout = 12000) {
  const response = await fetch("/session", {
    method: "POST",
    headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(timeout),
  });
  if (!response.ok) throw new Error("Сеанс недоступен (" + response.status + ").");
  return response.json();
}

// Each word depends on its offset, session phase and direction. Compare all
// bytes on delivery, including on LAN HTTP origins without Web Crypto.
function word(index, seed) {
  return (Math.imul(index ^ seed, 0x9e3779b1) ^ index >>> 14) >>> 0;
}

function seed(from, to, phase) {
  return (from.charCodeAt(0) << 16) | (to.charCodeAt(0) << 8) | phase;
}

function attach(peer, dc) {
  peer.dc = dc;
  dc.binaryType = "arraybuffer";
  dc.bufferedAmountLowThreshold = HIGH_WATER / 2;
  dc.onmessage = ({ data }) => {
    const now = performance.now();
    if (!(data instanceof ArrayBuffer) || !data.byteLength || data.byteLength % 4 ||
        data.byteLength > FRAME || peer.bytes + data.byteLength > total) {
      peer.error = "Некорректный кадр от " + peer.remote;
      return;
    }
    if (peer.last !== null) peer.gaps.push(now - peer.last);
    else peer.first = now;
    peer.last = now;
    const view = new Uint32Array(data);
    const offset = peer.bytes / 4;
    for (let i = 0; i < view.length; i++) {
      if (view[i] !== word(offset + i, peer.rxSeed)) {
        peer.error = "Ошибка целостности от " + peer.remote + ", смещение " + ((offset + i) * 4);
        return;
      }
    }
    peer.bytes += data.byteLength;
  };
}

function connect(remote, phase, offerer) {
  const pc = new RTCPeerConnection({ iceServers: [] });
  const peer = { pc, remote, bytes: 0, first: null, last: null, gaps: [],
    rxSeed: seed(remote, slot, phase), txSeed: seed(slot, remote, phase) };
  peers.set(remote, peer);
  if (offerer) {
    attach(peer, pc.createDataChannel("bench"));
    // The audit opens this channel with pings disabled for the bulk comparison.
    pc.createDataChannel("ctl");
  } else {
    pc.ondatachannel = ({ channel }) => { if (channel.label === "bench") attach(peer, channel); };
  }
  return peer;
}

async function description(pc, offerer) {
  await pc.setLocalDescription(await (offerer ? pc.createOffer() : pc.createAnswer()));
  await until(() => pc.iceGatheringState === "complete", 10000, "сбор ICE-кандидатов");
  return pc.localDescription.sdp;
}

async function until(condition, timeout, label) {
  const deadline = performance.now() + timeout;
  while (!condition()) {
    if (performance.now() > deadline) throw new Error("Истекло время ожидания (" + label + ").");
    await new Promise(resolve => setTimeout(resolve, 25));
  }
}

async function route(peer) {
  const stats = await peer.pc.getStats();
  const transport = [...stats.values()].find(row => row.type === "transport" && row.selectedCandidatePairId);
  const pair = transport && stats.get(transport.selectedCandidatePairId);
  if (!pair) throw new Error("Нет выбранной пары ICE для " + peer.remote);
  const candidate = id => {
    const row = stats.get(id);
    return { type: row.candidateType, protocol: row.protocol, address: row.address ?? null, port: row.port };
  };
  return { id: pair.id, local: candidate(pair.localCandidateId), remote: candidate(pair.remoteCandidateId),
    bytesReceived: pair.bytesReceived, bytesSent: pair.bytesSent };
}

async function send(peer) {
  const { dc, pc } = peer;
  const frame = Math.min(FRAME, pc.sctp.maxMessageSize || 16 * 1024) & ~3;
  if (frame < 4) throw new Error("Согласованный размер кадра слишком мал.");
  const block = new Uint32Array(frame / 4);
  for (let offset = 0; offset < total;) {
    if (dc.bufferedAmount > HIGH_WATER) {
      await new Promise((resolve, reject) => {
        const signal = AbortSignal.timeout(10000);
        const drain = () => resolve();
        dc.addEventListener("bufferedamountlow", drain, { once: true, signal });
        signal.addEventListener("abort", () => reject(new Error("Очередь " + peer.remote + " не освободилась.")));
      });
    }
    const count = Math.min(block.length, (total - offset) / 4);
    for (let i = 0; i < count; i++) block[i] = word(offset / 4 + i, peer.txSeed);
    dc.send(block.subarray(0, count));
    offset += count * 4;
  }
}

const actions = {
  reset({ size, phase }) {
    for (const peer of peers.values()) peer.pc.close();
    peers.clear();
    total = size;
    status.textContent = "Проверка " + phase + ". Оставьте вкладку открытой.";
  },
  offer({ remote, phase }) {
    return description(connect(remote, phase, true).pc, true);
  },
  async answer({ remote, phase, sdp }) {
    const { pc } = connect(remote, phase, false);
    await pc.setRemoteDescription({ type: "offer", sdp });
    return description(pc, false);
  },
  complete({ remote, sdp }) {
    return peers.get(remote).pc.setRemoteDescription({ type: "answer", sdp });
  },
  async ready() {
    if (peers.size !== 2) throw new Error("Ожидалось два соседа.");
    await until(() => [...peers.values()].every(peer => peer.dc?.readyState === "open"), 12000, "DataChannel");
    for (const peer of peers.values()) peer.before = await route(peer);
    return Object.fromEntries([...peers].map(([label, peer]) => [label, peer.before]));
  },
  async transfer() {
    const group = [...peers.values()];
    const visibility = document.visibilityState;
    const sent = Promise.all(group.map(send));
    const received = until(() => {
      const error = group.find(peer => peer.error)?.error;
      if (error) throw new Error(error);
      return group.every(peer => peer.bytes === total);
    }, 35000, "доставка всех данных");
    await Promise.all([sent, received]);
    return { visibility, visibilityEnd: document.visibilityState, peers: Object.fromEntries(await Promise.all(
      group.map(async peer => [peer.remote, {
        bytes: peer.bytes, receiveMs: peer.last - peer.first, gapsMs: peer.gaps,
        before: peer.before, after: await route(peer),
      }])
    )) };
  },
  finish() {
    for (const peer of peers.values()) peer.pc.close();
    peers.clear();
    status.textContent = "Проверка завершена. Вкладку можно закрыть.";
  },
};

async function main() {
  if (!token) throw new Error("Откройте ссылку приглашения целиком.");
  ({ slot } = await exchange({ hello: {
    userAgent: navigator.userAgent,
    versions: (await navigator.userAgentData?.getHighEntropyValues(["fullVersionList"]))?.fullVersionList ?? null,
  } }));
  status.textContent = "Подключено. Оставьте вкладку открытой и видимой.";
  let reply = null;
  while (true) {
    const task = await exchange({ reply });
    reply = null;
    if (!task) continue;
    try {
      reply = { id: task.id, result: await actions[task.action](task.args) ?? null };
    } catch (error) {
      reply = { id: task.id, error: error.message };
    }
    if (task.action === "finish") {
      await exchange({ reply, finished: true });
      return;
    }
  }
}

main().catch(error => {
  status.textContent = error.message;
  for (const peer of peers.values()) peer.pc.close();
});
