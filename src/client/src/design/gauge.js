import { seed, mix, tau, cap, vivid, personLight, reduced } from "./display.js";
import { line, point, halo } from "./wave.js";
export const flashDuration = 3600;

export function glow(gauge, fraction, elapsed, dim = false, paused = false) {
  if (reduced.matches || elapsed >= flashDuration) return;
  const aura = gauge.querySelector(".aura");
  aura.style.setProperty("--direct", fraction * 100 + "%");
  aura.style.removeProperty("--emission");
  if (fraction === 1) aura.style.setProperty("--emission", "linear-gradient(90deg,#226fff,#71ccff)");
  const opts = { duration: flashDuration, easing: "linear" };
  const peak = dim ? 0.76 : 1;
  const animations = [
    aura.animate(
      [
        { opacity: 0, transform: "scale(.985,.74)", easing: "ease-out" },
        { opacity: peak, transform: "scale(1,1.22)", offset: 0.23, easing: "ease-in-out" },
        { opacity: peak * 0.65, transform: "scale(1.015,1.46)", offset: 0.48, easing: "ease-out" },
        { opacity: 0, transform: "scale(1.022,1.62)" },
      ],
      opts,
    ),
    aura.firstElementChild.animate(
      [
        { transform: "translateX(-20%) scaleY(.5)", opacity: 0 },
        { transform: "translateX(10%) scaleY(1.44)", opacity: 0.91, offset: 0.21, easing: "ease-in-out" },
        { transform: "translateX(128%) scaleY(1.3)", opacity: 0.43, offset: 0.57 },
        { transform: "translateX(144%) scaleY(.91)", opacity: 0 },
      ],
      opts,
    ),
  ];
  for (const anim of animations) {
    anim.currentTime = elapsed;
    if (paused) anim.pause();
  }
}
function at(r, u) {
  const a = r.curve,
    b = 1 - u,
    d = 3 * b * b * u,
    e = 3 * b * u * u;
  return [
    b * b * b * a[0] + d * a[2] + e * a[4] + u * u * u * a[6],
    b * b * b * a[1] + d * a[3] + e * a[5] + u * u * u * a[7],
  ];
}
const rnd = seed(99845);
const dust = Array.from({ length: 175 }, () => {
  return [rnd(), rnd(), rnd(), rnd(), rnd()];
});
// Absolute amounts may be bytes or equal-sized demo blocks. Rendering never changes the reported values.
export function paintGauge(
  m,
  dt,
  { total, direct, capacity, active, settling, filling, paused, delivery, phase, all, dim, t, roomLight, assembly },
) {
  const { c, w, h } = m.ctx;
  if (!w || !h || !capacity) return;
  const peer = total - direct;
  c.clearRect(0, 0, w, h);
  const W = w,
    H = h,
    R = H / 2;
  const still = reduced.matches;
  const damp = still || paused ? 1 : 1 - Math.exp(-dt * 20);
  m.live = mix(m.live, total / capacity, damp);
  m.seam = mix(m.seam, direct / capacity, damp);
  if (!filling) m.live = 1;
  if (delivery) {
    m.live = total / capacity;
    m.seam = direct / capacity;
  }
  const extent = W * m.live;
  if (extent < 0.15) return;
  const edge = m.seam * W;
  const split = direct > 0 && peer > 0;
  const time = (still ? 0 : t) + m.id * 1.315;

  const energy = active ? 1 : settling ? 0.57 : paused ? 0.2 : 0.48;
  const orbR = Math.min(R * 0.81, extent * 0.235),
    orbX = extent - Math.min(extent / 2, R);
  c.save();
  c.save();
  c.beginPath();
  c.roundRect(0, 0, extent, H, R);
  c.clip();
  const gradient = c.createLinearGradient(0, 0, Math.max(1, extent), 0);
  if (direct)
    gradient.addColorStop(0, settling ? vivid(c, "#235ba1", ".07 .32 .71") : vivid(c, "#1251dc", "0 .215 .99"));
  if (split) {
    const ratio = cap(edge / extent, 0.001, 0.999);
    gradient.addColorStop(
      ratio - 0.0005,
      settling ? vivid(c, "#4b9ad2", ".08 .62 .89") : vivid(c, "#4aafff", "0 .73 1"),
    );
    gradient.addColorStop(
      ratio + 0.0005,
      settling ? vivid(c, "#6159c5", ".35 .26 .86") : vivid(c, "#6053fd", ".32 .14 1"),
    );
  }
  if (peer)
    gradient.addColorStop(1, settling ? vivid(c, "#9373ce", ".61 .375 .89") : vivid(c, "#af75ff", ".75 .31 1"));
  else gradient.addColorStop(1, vivid(c, "#72d7ff", ".14 .87 1"));
  c.fillStyle = gradient;
  c.fillRect(0, 0, W, H);
  const v = c.createLinearGradient(0, 0, 0, H);
  v.addColorStop(0, "#e4faff50");
  v.addColorStop(0.24, "#bbcbff10");
  v.addColorStop(0.63, "#18106108");
  v.addColorStop(1, "#160d802b");
  c.fillStyle = v;
  c.fillRect(0, 0, W, H);
  // Shift the phase forward in flight. Once complete use standing waves only.
  for (let k = 0; k < (all ? 5 : 10); k++) {
    const shift = settling || delivery ? 0.64 * Math.sin(time * 0.96 + k * 0.36) : time * (0.8 + 0.058 * k);
    c.beginPath();
    for (let x = 0; x <= W + 4; x += 7) {
      const u = x / W;
      const y =
        H *
        (0.49 +
          (0.105 + 0.006 * k) * Math.sin(7 * u - shift + k * 0.73) +
          0.105 * Math.cos(13.3 * u - 1.6 * shift + k * 0.65) +
          0.016 * (k - 5));
      if (x === 0) c.moveTo(x, y);
      else c.lineTo(x, y);
    }
    c.strokeStyle = k % 2 ? "#a1f2ff" : "#fff";
    c.lineWidth = k % 3 ? 1.05 : 2.9;
    c.globalAlpha = energy * (k % 3 ? 0.21 : 0.09);
    c.stroke();
    c.lineTo(W + 4, H);
    c.lineTo(0, H);
    c.closePath();
    c.globalAlpha = energy * 0.023;
    c.fillStyle = "#fff";
    c.fill();
  }
  c.globalAlpha = 1;
  if (split) {
    c.strokeStyle = "#e7f2ffe0";
    c.lineWidth = 1.5;
    line(c, edge, 0, edge, H);
  }
  const n = Math.min(dust.length, Math.floor((W * H) / 185));
  for (let k = 0; k < n; k++) {
    const [u, v, a, b, d] = dust[k];
    const offset = settling || delivery ? Math.cos(time * 0.8 + b * tau) * 0.008 : time * (0.07 + 0.21 * a);
    const x = W * ((u + offset + 1) % 1),
      y =
        H *
        (0.07 +
          0.86 * v +
          (settling ? 0.073 : 0.056) * Math.sin(x * 0.025 - time * (settling ? 0.76 : 1.6) + b * tau));
    if (x > extent) continue;
    c.globalAlpha = energy * (0.54 + 0.43 * Math.sin(time * (2 + d) + d * tau));
    c.fillStyle = "#f6fbff";
    const radius = (0.4 + 1.33 * b ** 4) * Math.min(1, H / 30);
    if (roomLight && active && radius > 0.52) {
      const pad = Math.min(x, extent - x, y, H - y),
        r = Math.min(pad, Math.max(2.55, radius * 3.3));
      const dx = Math.max(0, Math.abs(x - extent / 2) - (extent / 2 - R));
      if (r > 1 && Math.hypot(dx, y - R) + r < R && Math.hypot(x - orbX, y - R) > orbR)
        roomLight.add(
          "grain",
          m.area.x + x,
          m.area.y + y,
          r,
          x < edge ? 4 : 5,
          Math.min(1, c.globalAlpha ** 1.65 * 1.28),
        );
    }
    point(c, x, y, radius);
    if (radius > 1.38) halo(c, x, y, 5, "#e3f6ff", 0.62);
  }
  c.globalAlpha = 1;
  if (active && orbR > 0 && !delivery) {
    if (orbR > 1) roomLight?.add("head", m.area.x + orbX, m.area.y + R, orbR * 1.29, peer ? 5 : 4, 0.94);
    halo(c, orbX, R, H * 1.05, "#fff2ff", 0.48);
    c.fillStyle = "#ffffff";
    c.shadowColor = "#eeeaff";
    c.shadowBlur = R * 0.46;
    point(c, orbX, R, orbR);
    c.shadowBlur = 0;
  } else if (assembly != null && !filling && !settling) {
    const x = W * assembly;
    c.strokeStyle = "#ffffffcc";
    c.lineWidth = 2;
    line(c, x, 0, x, H);
  }
  c.restore();
  if (delivery) drawDelivery(c, delivery, W, H, extent, time, settling, roomLight, m.area);
  if (roomLight && !still && phase != null) {
    if (phase >= 0 && phase < 1) {
      const fade = Math.sin(Math.PI * Math.pow(phase, 0.56)) ** 2 * (dim ? 0.62 : 1);
      const width = W - 2 * R;
      if (width > 0)
        for (const dy of [-1, 1]) {
          roomLight.add(
            "rim",
            m.area.x + W / 2,
            m.area.y + R + dy * (R + 1),
            width / 2,
            4,
            fade,
            Math.min(7, H * 0.155),
            1 + phase,
            cap((edge - R) / width, 0, 1),
          );
        }
    }
  }
  c.restore();
}
function drawDelivery(
  c,
  { i, start, fraction, units, ink, live, u },
  W,
  H,
  extent,
  time,
  settling,
  roomLight,
  bound,
) {
  const light = document.documentElement.dataset.theme === "light";
  const pitch = W / units,
    x = start * W,
    span = fraction * W,
    r = H / 2;
  const mid = x + span / 2;
  c.save();
  c.beginPath();
  c.roundRect(0, 0, extent, H, r);
  c.clip();
  c.fillStyle = light ? "#15254785" : "#090b20a8";
  c.fillRect(0, 0, W, H);
  if (span) {
    const width = Math.max(span * 0.73, Math.min(11, pitch * 2.7));
    const mist = c.createLinearGradient(mid - width, 0, mid + width, 0);
    mist.addColorStop(0, ink + "00");
    mist.addColorStop(0.21, ink + "63");
    mist.addColorStop(0.5, ink + "cf");
    mist.addColorStop(0.79, ink + "63");
    mist.addColorStop(1, ink + "00");
    c.fillStyle = mist;
    c.fillRect(0, 0, W, H);
    c.globalCompositeOperation = light ? "source-over" : "screen";
    const length = width * 1.54;
    const glow = c.createLinearGradient(mid - length, 0, mid + length, 0);
    glow.addColorStop(0, ink + "00");
    glow.addColorStop(0.26, ink + "52");
    glow.addColorStop(0.54, light ? ink : "#fffaff");
    glow.addColorStop(0.78, ink + "67");
    glow.addColorStop(1, ink + "00");
    c.strokeStyle = glow;
    const shift = settling ? 0.42 * Math.sin(time * 0.9) : time * 0.63;
    for (let j = 0; j < 12; j++) {
      const a = j * 0.55 + i * 0.83;
      c.beginPath();
      c.moveTo(mid - length, r + H * 0.23 * Math.sin(a + shift));
      c.bezierCurveTo(
        mid - width * 0.6,
        r + H * 0.61 * Math.cos(a + 0.6 * shift),
        mid + width * 0.47,
        r + H * 0.42 * Math.sin(a * 0.83 + shift),
        mid + length,
        r + H * 0.22 * Math.cos(a * 1.4),
      );
      c.globalAlpha = j % 3 ? 0.55 : 0.19;
      c.lineWidth = j % 3 ? 0.91 : H * 0.15;
      c.stroke();
    }
    for (let k = 0; k < Math.min(36, fraction * units * 2); k++) {
      const [v, z, b] = dust[k + 3 * i];
      const dx = mid + (v - 0.5) * width * 1.72;
      const dy = r + H * ((z - 0.5) * 0.61 + 0.052 * Math.sin(shift + 9 * v));
      c.globalAlpha = 0.35 + b * 0.62;
      c.fillStyle = light ? "#fff" : ink;
      point(c, dx, dy, 0.55 + b * 0.93);
    }
  }
  c.restore();
  if (!live) return;
  // No persistent stroke or pulse for a former recipient. During a transfer
  // the filament ends at the newest block of this sender's range.
  const target = Math.min(extent, Math.max(pitch * 0.5, x + span - pitch * 0.5));
  const amp = Math.min(5, H * 0.14);

  const curve = { curve: [0, r, target * 0.34, r - amp, target * 0.73, r + amp, target, r] };
  const path = curve.curve;
  c.save();
  c.lineCap = "round";
  const g = c.createLinearGradient(0, 0, Math.max(1, target), 0);
  g.addColorStop(0, ink);
  g.addColorStop(0.8, ink + "bf");
  g.addColorStop(1, ink + "20");
  c.strokeStyle = g;
  c.lineWidth = 1.6;
  c.beginPath();
  c.moveTo(0, r);
  c.bezierCurveTo(...path.slice(2));
  c.stroke();
  if (u >= 0.52 && !reduced.matches) {
    const k = (u - 0.52) / 0.48;
    const [px, py] = at(curve, k),
      [lx, ly] = at(curve, Math.max(0, k - 0.08));
    c.strokeStyle = "#ffffffda";
    c.lineWidth = 1.7;
    line(c, lx, ly, px, py);
    if (roomLight) {
      if (bound) roomLight.add("packet", bound.x + px, bound.y + py, 10, personLight(i), 0.95);
    }
    halo(c, px, py, 12, ink, 0.96);
    c.fillStyle = "#fff";
    point(c, px, py, 2.1);
  }
  c.restore();
}
