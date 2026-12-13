import { line, point, halo } from "./wave.js";
import { mobile, personLight } from "./display.js";

export function route(x, y, a, b, i, dest, kind, vertical = false) {
  const dx = a - x,
    dy = b - y;
  const curve = vertical
    ? [x, y, x, y + dy * 0.57, a, b - dy * 0.54, a, b]
    : [x, y, x + dx * 0.5, y, x + dx * 0.55, b, a, b];
  return { i, dest, kind, curve, vertical };
}
export function at(r, u) {
  const a = r.curve,
    b = 1 - u,
    d = 3 * b * b * u,
    e = 3 * b * u * u;
  return [
    b * b * b * a[0] + d * a[2] + e * a[4] + u * u * u * a[6],
    b * b * b * a[1] + d * a[3] + e * a[5] + u * u * u * a[7],
  ];
}
export function paintSignal({roomLight, light, dense}, c, r, time, ink, strength, packets, ribbon = false) {
  const a = r.curve,
    isSource = r.kind === "origin";
  c.save();
  c.lineCap = "round";
  c.strokeStyle = ink;
  if (isSource) c.setLineDash([2.5, 4]);
  if (ribbon) {
    const amp = (dense ? 10 : 18) * (mobile.matches ? 0.41 : 1);
    c.lineWidth = 0.85;
    for (let j = 0; j < 18; j++) {
      const f = j / 8.5 - 1,
        k = Math.sin(time * 1.6 + r.i + f * 2);
      const y = amp * (f * (1.9 + 0.3 * k) + 0.33 * k);
      c.globalAlpha = strength * 0.24;
      c.beginPath();
      c.moveTo(a[0], a[1]);
      if (r.vertical) c.bezierCurveTo(a[2] + y, a[3], a[4] - y, a[5], a[6], a[7]);
      else c.bezierCurveTo(a[2], a[3] + y, a[4], a[5] - y * 1.3, a[6], a[7] + f * 2);
      c.stroke();
    }
  }
  c.lineWidth = isSource ? 1.1 : ribbon ? 1.7 : 1.15;
  c.globalAlpha = strength;
  c.beginPath();
  c.moveTo(a[0], a[1]);
  c.bezierCurveTo(...a.slice(2));
  c.stroke();
  c.setLineDash([]);
  for (let k = 0; k < packets; k++) {
    const u = (time * (0.43 + 0.035 * (r.i % 4)) + 0.32 * r.i + 0.073 * r.dest + k / packets) % 1;
    const [x, y] = at(r, u);
    const [b, d] = at(r, Math.max(0, u - (ribbon ? 0.084 : 0.046)));
    c.globalAlpha = strength * Math.sin(u * Math.PI) ** 0.45;
    roomLight?.add("packet", x, y, ribbon ? 9 : 6, isSource ? 0 : personLight(r.i), c.globalAlpha);
    c.lineWidth = ribbon ? 2.45 : 1.7;
    line(c, b, d, x, y);
    halo(c, x, y, ribbon ? 8 : 5, ink, 0.65);
    c.fillStyle = light ? ink : "#f5fcff";
    point(c, x, y, ribbon ? 1.8 : 1.32);
  }
  c.restore();
}
