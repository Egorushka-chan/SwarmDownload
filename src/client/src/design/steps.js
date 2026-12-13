import { icons } from "./icons.js";
const names = ["Вы", "Анна", "Марк"];
export function explain(step) {
  const inks = ["var(--ice)", "var(--coral)", "var(--gold)"];
  const peers = [
    [115, 232],
    [320, 232],
    [525, 232],
  ];
  const text = (x, y, s) => '<text x="' + x + '" y="' + y + '">' + s + "</text>";
  const badge = (x, y, i, sym, r = 32) =>
    '<circle cx="' +
    x +
    '" cy="' +
    y +
    '" r="' +
    r +
    '" fill="var(--panel)" stroke="' +
    i +
    '"/><svg x="' +
    (x - 14) +
    '" y="' +
    (y - 14) +
    '" width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="' +
    i +
    '" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">' +
    icons[sym] +
    "</svg>";
  function stream(d, i, back = false) {
    return (
      '<g fill="none" stroke="' +
      i +
      '"><path stroke-opacity=".45" d="' +
      d +
      '"/><path d="' +
      d +
      '" pathLength="1" stroke-width="3" stroke-linecap="round" class="packet ' +
      (back ? "reverse" : "") +
      '" stroke-dasharray=".03 .47"/></g>'
    );
  }
  let out = "";
  if (step === 0) {
    peers.forEach(([x, y], j) => {
      const sx = 320 + (j - 1) * 22;
      out += stream("M" + sx + " 68 C" + sx + " 133 " + x + " 110 " + x + " 198", inks[j]);
    });
    out += badge(320, 48, "var(--ice)", "server") + text(320, 110, "Источник");
  } else if (step === 1) {
    peers[1][1] = 62;
    for (let i = 0; i < 3; i++) {
      const a = peers[i],
        b = peers[(i + 1) % 3];
      out += stream("M" + a.join(" ") + " L" + b.join(" "), inks[i]);
      out += stream("M" + a[0] + " " + (a[1] - 11) + " L" + b[0] + " " + (b[1] - 11), inks[(i + 1) % 3], true);
    }
  } else {
    peers.forEach(([x, y], i) => {
      out += badge(x, 60, "var(--ice)", "file") + text(x, 124, "Проверено");
      out += stream("M" + x + " 197 V138", inks[i]);
    });
  }
  peers.forEach(([x, y], i) => {
    out += badge(x, y, inks[i], step === 2 ? "check" : "user") + text(x, y + 63, names[i]);
    for (let k = 0; k < 6; k++) {
      out +=
        '<rect x="' +
        (x - 60 + k * 21) +
        '" y="' +
        (y + 78) +
        '" width="16" height="8" rx="3" fill="' +
        (step === 0 && i !== k % 3 ? "var(--line)" : inks[k % 3]) +
        '"/>';
    }
  });
  return out;
}
