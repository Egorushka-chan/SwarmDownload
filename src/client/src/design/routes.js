import { route, paintSignal } from "./signals.js";
import { paintIconLight } from "./iconLight";
import { displayEngine, reduced } from "./display";
import { paintGauge, glow, flashDuration } from "./gauge";
import { palette, surface } from "./wave";

// Measure on layout or data changes. Frames only paint active inputs and the completion glow.
export function mountRoutes(root) {
  const canvas = root.querySelector(".paths"),
    ctx = canvas.getContext("2d");
  const meters = new Map();
  let frame,
    visible = false,
    lines = [],
    heads = [],
    width,
    height,
    last = -Infinity;
  const completed = new Map();
  function draw(now) {
    if (now - last < 30 && !reduced.matches) {
      frame = requestAnimationFrame(draw);
      return;
    }
    const dt = Math.min(0.09, Math.max(0, (now - last) / 1000));
    last = now;
    ctx?.clearRect(0, 0, width, height);
    const light = displayEngine.begin(root, width, height);
    if (ctx && lines.length) {
      const scene = { roomLight: light, light: document.documentElement.dataset.theme === "light" };
      const time = reduced.matches ? 1 : now / 1000;
      for (const { path, ink, direct } of lines)
        paintSignal(scene, ctx, path, time, ink, direct ? 0.9 : 0.74, direct ? 2 : 1, direct);
    }
    let moving = lines.length > 0;
    for (const { meter, values, finish, status, svg, box } of heads) {
      paintIconLight(light, svg, status.dataset.iconName, Number(status.dataset.ink), box);
      if (!meter.ctx) continue;
      const phase = (now - finish) / flashDuration;
      const t = now / 1000;
      if (values.delivery) values.delivery.u = t % 1;
      paintGauge(meter, dt, { ...values, phase, t, roomLight: light });
      moving ||= values.total > 0 && !values.paused;
    }
    displayEngine.end(light);
    if (moving && !reduced.matches) frame = requestAnimationFrame(draw);
  }
  function measure() {
    if (reduced.matches) for (const effect of root.getAnimations({ subtree: true })) effect.cancel();
    cancelAnimationFrame(frame);
    if (!visible) return;
    const bounds = root.getBoundingClientRect();
    width = bounds.width;
    height = bounds.height;
    const ratio = Math.min(2, devicePixelRatio);
    const w = Math.round(width * ratio),
      h = Math.round(height * ratio);
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    ctx?.setTransform(ratio, 0, 0, ratio, 0, 0);
    const rect = (node) => {
      const r = node.getBoundingClientRect();
      return { x: r.x - bounds.x, y: r.y - bounds.y + r.height / 2, w: r.width, h: r.height };
    };
    lines = [];
    heads = [];
    const server = rect(root.querySelector(".orbit"));
    const members = [...root.querySelectorAll("[data-member]")];
    const now = performance.now();
    const capacity = Number(root.dataset.size) || 0;
    const units = Math.ceil(capacity / Number(root.dataset.blockSize));
    const selected = root.dataset.selected;
    const tones = palette(document.documentElement.dataset.theme === "light");
    const bars = [...root.querySelectorAll(".track")];
    for (const key of completed.keys())
      if (!members.some((node) => node.dataset.member === key)) completed.delete(key);
    for (const key of meters.keys()) if (!bars.some((bar) => bar.dataset.copy === key)) meters.delete(key);
    for (const bar of bars) {
      const { copy, inputs, httpActive, finished } = bar.dataset;
      const { x, y, h } = rect(bar);
      const parent = bar.closest(".copyBar");
      const { stage, http, p2p, peer } = parent.dataset;
      const direct = Number(http) || 0,
        total = direct + (Number(p2p) || 0);
      let meter = meters.get(copy);
      if (!meter || meter.gauge !== bar) {
        meter = { id: peer.charCodeAt(0) - 65, gauge: bar, live: 0, seam: 0 };
        meters.set(copy, meter);
      }
      meter.area = { x, y: y - h / 2 };
      const layer = bar.querySelector("canvas");
      if (
        !meter.ctx ||
        Math.round(meter.ctx.w) !== bar.clientWidth ||
        Math.round(meter.ctx.h) !== bar.clientHeight
      ) {
        meter.ctx = surface(layer);
        bar.querySelector(".fallback").hidden = !!meter.ctx;
      }
      if (finished === "true" && !completed.has(copy)) {
        completed.set(copy, now);
        glow(bar, direct / capacity, 0);
      }
      if (finished !== "true") completed.delete(copy);
      const active = httpActive === "true" || !!inputs;
      const values = {
        direct,
        total,
        capacity,
        active,
        settling: finished === "true" || stage === "saving",
        filling: total < capacity,
        paused: stage === "failed",
        all: root.dataset.mine !== "true",
      };
      if (selected && capacity) {
        const i = members.findIndex((n) => n.dataset.member === selected);
        if (i >= 0) {
          const fromHttp = selected === copy;
          let before = 0,
            count = direct;
          if (!fromHttp) {
            before = direct;
            count = 0;
            for (const sender of parent.querySelectorAll("[data-sender]")) {
              if (sender.dataset.sender === selected) {
                count = Number(sender.dataset.bytes);
                break;
              }
              before += Number(sender.dataset.bytes);
            }
          }
          values.delivery = {
            i,
            start: before / capacity,
            fraction: count / capacity,
            units,
            ink: tones[members[i].closest(".peer").dataset.slot.charCodeAt(0) - 65],
            live: fromHttp ? httpActive === "true" : inputs.split(" ").includes(selected),
          };
        }
      }
      const status = parent.querySelector(".copyStatus");
      const svg = status.querySelector(".glyph svg");
      const r = rect(svg);
      const box = { x: r.x, y: r.y - r.h / 2, width: r.w };
      heads.push({ meter, values, finish: completed.get(copy), status, svg, box });
      for (const node of members) {
        const id = node.dataset.member;
        if (selected && selected !== id) continue;
        const direct = copy === id;
        if (direct ? httpActive !== "true" : !inputs.split(" ").includes(id)) continue;
        const avatar = rect(node);
        const peerNode = node.closest(".peer");
        const person = rect(peerNode);
        const i = peerNode.dataset.slot.charCodeAt(0) - 65;
        const ink = tones[i];
        const stacked = server.y < avatar.y && server.x + server.w >= avatar.x;
        if (direct) {
          const path = route(server.x + server.w, server.y, avatar.x, avatar.y, i, i, "origin");
          if (stacked) {
            const bottom = server.y + server.h / 2;
            path.curve = [server.x + server.w / 2, bottom, 2, bottom + 12, 2, avatar.y, avatar.x, avatar.y];
          }
          lines.push({ path, ink });
        }
        const startX = stacked ? avatar.x + avatar.w : person.x + person.w;
        const path = route(startX, avatar.y, x, y, i, meter.id, "in");
        lines.push({ path, ink, direct });
      }
    }
    draw(now);
  }
  const resize = new ResizeObserver(measure),
    observer = new MutationObserver(measure);
  const viewport = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    measure();
  });
  observer.observe(root, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: [
      "data-size",
      "data-icon-name",
      "data-ink",
      "data-stage",
      "data-mine",
      "data-inputs",
      "data-http-active",
      "data-finished",
      "data-selected",
      "data-progress",
    ],
  });
  resize.observe(root);
  viewport.observe(root);
  window.addEventListener("displaychange", measure);
  reduced.addEventListener("change", measure);
  return () => {
    resize.disconnect();
    viewport.disconnect();
    observer.disconnect();
    cancelAnimationFrame(frame);
    window.removeEventListener("displaychange", measure);
    reduced.removeEventListener("change", measure);
  };
}
