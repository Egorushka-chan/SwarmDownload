import { displayEngine, drawingContext, vivid, seed, cap, tau, reduced } from "./display.js";
const $ = (s) => document.querySelector(s);
const root = document.documentElement;
export function surface(canvas) {
  const { width: w, height: h } = canvas.getBoundingClientRect(),
    ratio =
      canvas.id === "art"
        ? Math.min(4, Math.max(2.5, devicePixelRatio * 1.6), Math.sqrt(4e6 / Math.max(1, w * h)))
        : Math.min(2, devicePixelRatio || 1);
  canvas.width = Math.round(w * ratio);
  canvas.height = Math.round(h * ratio);
  const c = drawingContext(canvas);
  if (!c) return null;
  c.setTransform(canvas.width / (w || 1), 0, 0, canvas.height / (h || 1), 0, 0);
  return { c, w, h };
}
let light = false,
  tones = [],
  art,
  artPlate,
  artDust = [];
export function line(c, x, y, xx, yy) {
  c.beginPath();
  c.moveTo(x, y);
  c.lineTo(xx, yy);
  c.stroke();
}
export function point(c, x, y, r) {
  c.beginPath();
  c.arc(x, y, r, 0, tau);
  c.fill();
}
export function halo(c, x, y, r, ink, alpha = 1) {
  const g = c.createRadialGradient(x, y, 0, x, y, r);
  g.addColorStop(0, ink);
  g.addColorStop(1, ink.startsWith("color(") ? ink.slice(0, -1) + " / 0)" : ink + "00");
  c.save();
  c.globalAlpha *= alpha;
  c.fillStyle = g;
  c.fillRect(x - r, y - r, 2 * r, 2 * r);
  c.restore();
}
export function palette(day) {
  return day
    ? ["#0966a8", "#bd323c", "#94560c", "#086765", "#7748af", "#116392", "#b82b60", "#446f07", "#5651bb", "#ac4b16"]
    : [
        "#86cfff",
        "#ff8078",
        "#ffbf62",
        "#67eddc",
        "#cb96ff",
        "#60d8fa",
        "#ff91c0",
        "#b1e673",
        "#958fff",
        "#ff9860",
      ];
}
export function makeArt() {
  light = root.dataset.theme === "light";
  tones = palette(light);
  const canvas = $("#art");

  art = surface(canvas);
  if (!art) return;
  artPlate = document.createElement("canvas");
  artPlate.width = canvas.width;
  artPlate.height = canvas.height;
  const c = drawingContext(artPlate);
  if (!c) {
    art = null;
    return;
  }
  c.scale(canvas.width / 1000, canvas.height / 520);
  const random = seed(812);
  artDust = [];
  // Phase offsets fold the ribbons across each other like a braid.
  const bands = [
    [0, 0, 116, 1.08],
    [2, -1.23, 46, 0.72],
    [1, -0.77, 58, 0.87],
    [0, 0.57, 64, 0.82],
  ];
  function strand(x, f, phase, scale) {
    const u = x / 860,
      rot = 6.9 * u - 1.42 + phase;
    const field = (0.3 + 0.74 * Math.pow(Math.sin(Math.PI * u), 2)) * (1 + 0.18 * Math.cos(3 * u));
    const rise = 261 - 48 * u;
    const flow = 116 * Math.sin(rot + 0.25 * Math.cos(9 * u)) * scale;
    const ribbon = f * (102 * Math.cos(1.33 * rot - 0.2) + 34 * Math.cos(3.1 * rot)) + Math.sin(4 * f + rot) * 18;
    return rise + field * (flow + ribbon) + 70 * Math.cos(9 * u + 0.85 + phase * 0.6) + f * 28;
  }
  if (!light) {
    halo(c, 468, 242, 245, "#174caf", 0.13);
    halo(c, 599, 303, 206, "#4553be", 0.1);
  }
  for (const [color, phase, count, scale] of bands) {
    const base = light ? tones[color] : vivid(c, tones[color], [".18 .723 1", "1 .24 .14", "1 .63 .035"][color]);
    const fade = (a) => (base.startsWith("#") ? base + a : base.slice(0, -1) + " / " + parseInt(a, 16) / 255 + ")");
    for (let j = 0; j < count; j++) {
      const v = (j / count) * 2 - 1;
      const f = v + random() * 0.01 + Math.sin(j * 0.19) * 0.014;
      const wide = random() < 0.09;
      const glow = Math.cos(f * 13 + phase);
      const randomAlpha = random();
      const g = c.createLinearGradient(0, 0, 865, 0);
      g.addColorStop(0, fade("00"));
      g.addColorStop(0.15, fade("4f"));
      g.addColorStop(0.33, base);
      g.addColorStop(0.55, !light && glow > 0.65 ? ["#bbebff", "#ffb8a4", "#ffe096"][color] : base);
      g.addColorStop(0.7, base);
      g.addColorStop(1, fade("6b"));
      c.strokeStyle = g;
      c.lineWidth = wide ? 1.55 : 0.81;
      c.globalAlpha = (light ? 0.71 : 1) * (0.055 + randomAlpha * 0.3 + Math.pow(Math.abs(glow), 16) * 0.47);
      c.beginPath();
      for (let x = 0; x <= 1000; x += 1) {
        const y = strand(x, f, phase, scale);
        if (!x) c.moveTo(x, y);
        else c.lineTo(x, y);
      }
      c.stroke();
      if (j % 2 === 0) {
        const x = 150 + random() * 700;
        const breadth = random() < 0.8 ? 36 : 178;
        const y = strand(x, f, phase, scale) + (random() - 0.5) * breadth;
        const r = 0.33 + random() * 1.32;

        c.globalAlpha = (0.28 + random() * 0.72) * (light ? 0.7 : 1);
        c.fillStyle = base;
        point(c, x, y, r);
        if (r > 1.3) halo(c, x, y, 6, base, 0.43);
      }
      if (j % 2 === 0)
        artDust.push({
          color,
          x: random(),
          f,
          phase,
          scale,
          base,
          len: 2 + random() * 24,
          d: 0.015 + random() * 0.04,
          a: 0.3 + random() * 0.64,
        });
    }
  }
  art.strand = strand;
}
export function drawArt(time) {
  if (!art) return;
  const { c, w, h, strand } = art;
  if (!w || !h) return;
  const gleam = displayEngine.wave(w, h);
  c.clearRect(0, 0, w, h);
  c.drawImage(artPlate, 0, 0, w, h);
  c.save();
  c.scale(w / 1000, h / 520);
  c.lineCap = "round";
  for (const d of artDust) {
    const x = ((d.x + time * d.d) % 1) * 900;
    if (x < 85 || x > 850) continue;
    const y = strand(x, d.f, d.phase, d.scale);
    c.globalAlpha = d.a * cap((x - 85) / 145, 0, 1);
    c.strokeStyle = d.base;
    c.lineWidth = 1.55;
    if (gleam && d.a > 0.61) {
      const peak = c.globalAlpha * (0.9 + 0.1 * Math.cos(d.x * 86 + time * 2));
      gleam.add("spark", (x * w) / 1000, (y * h) / 520, 3.8, d.color, peak);
      if (d.a > 0.76)
        for (let k = 1; k <= 12; k++) {
          const q = x - (k * d.len) / 12;
          gleam.add(
            "thread",
            (q * w) / 1000,
            (strand(q, d.f, d.phase, d.scale) * h) / 520,
            1.45,
            d.color,
            peak * (1 - k / 13) * 0.75,
          );
        }
    }
    line(c, x - d.len, strand(x - d.len, d.f, d.phase, d.scale), x, y);
    c.fillStyle = light ? d.base : "#fff";
    point(c, x, y, 1.1);
    halo(c, x, y, 5, d.base, 0.57);
  }
  c.restore();
  displayEngine.end(gleam);
}

export function mountWave(canvas) {
  const resources = new AbortController(),
    options = { signal: resources.signal };
  let frame,
    visible = false,
    last = -Infinity;
  function paint(time) {
    frame = undefined;
    if (!visible || !canvas.isConnected) return;
    if (time - last >= 32) {
      drawArt(time / 1000);
      last = time;
    }
    if (!reduced.matches) frame = requestAnimationFrame(paint);
  }
  function refresh() {
    cancelAnimationFrame(frame);
    if (!visible) return;
    last = -Infinity;
    makeArt();
    paint(performance.now());
  }
  const resize = new ResizeObserver(refresh);
  const observer = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    refresh();
  });
  resize.observe(canvas);
  observer.observe(canvas);
  window.addEventListener("displaychange", refresh, options);
  reduced.addEventListener("change", refresh, options);
  return () => {
    resources.abort();
    resize.disconnect();
    observer.disconnect();
    cancelAnimationFrame(frame);
    art = artPlate = null;
    artDust = [];
  };
}
