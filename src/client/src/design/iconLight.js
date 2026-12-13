// Cache the geometry in the shared 24-unit icon viewBox. No layout reads per frame.
const outlines = new Map();

export function paintIconLight(light, svg, name, ink, box) {
  if (!light || !box || !svg || !box.width) return;
  let points = outlines.get(name);
  if (!points) {
    points = [];
    for (const shape of svg.querySelectorAll("path, circle")) {
      const length = shape.getTotalLength();
      for (let d = 0; d < length; d += 1.25) points.push(shape.getPointAtLength(d));
    }
    outlines.set(name, points);
  }
  const scale = box.width / 24;
  for (const p of points)
    light.add("grain", box.x + p.x * scale, box.y + p.y * scale, 1.95 * scale, ink, 0.85);
}
