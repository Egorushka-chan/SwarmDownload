import { displayEngine, sceneRange, wideScene, seed, cap, tau, mix, reduced } from "./display.js";
const $ = (s) => document.querySelector(s),
  $$ = (s) => [...document.querySelectorAll(s)];
const root = document.documentElement;
const names = ["Вы", "Анна", "Марк"];
const say = (msg) => {
  $("#status").textContent = msg;
};
let playing = !reduced.matches;
// Один поток вершин для линий и точек. Сеть не требует внешней графики.
// Если WebGL недоступен, те же позиции выводятся через Canvas 2D.
function graphOutput(canvas) {
  const gl = canvas.getContext("webgl", {
    antialias: true,
    alpha: true,
    premultipliedAlpha: true,
    depth: false,
    stencil: false,
  });
  const ctx = gl ? null : canvas.getContext("2d");
  if (!gl && !ctx) throw new Error("Графика недоступна");
  let ratio = 1,
    w = 0,
    h = 0,
    light = false,
    loc,
    buf;
  let data = new Float32Array(8 * 131072),
    cursor = 0,
    split = 0;
  let palette = [];
  function link() {
    const prog = gl.createProgram();
    function attach(type, src) {
      const sh = gl.createShader(type);
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(sh));
      gl.attachShader(prog, sh);
      gl.deleteShader(sh);
    }
    attach(
      gl.VERTEX_SHADER,
      `
      attribute vec2 pos;
      attribute vec4 tone;
      attribute vec2 glyph;
      uniform vec3 viewport;
      varying vec4 color;
      varying vec3 shape;
      void main(){
        gl_Position=vec4((pos/viewport.xy*2.-1.)*vec2(1.,-1.),0.,1.);
        float r=glyph.x*viewport.z;
        gl_PointSize=ceil(2.*r+1.);
        shape=vec3(r,glyph.y,gl_PointSize);
        color=tone;
      }`,
    );
    attach(
      gl.FRAGMENT_SHADER,
      `
      precision mediump float;
      varying vec4 color;
      varying vec3 shape;
      void main(){
        float a=color.a;
        if(shape.x>0.0){
          float r=length(gl_PointCoord-vec2(.5))*shape.z;
          if(shape.y>.5){
            float d=max(0.,1.-r/shape.x);
            a*=d*d*d;
          }else{
            a*=clamp(shape.x+.5-r,0.,1.);
          }
        }
        gl_FragColor=vec4(color.rgb*a,a);
      }`,
    );
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(prog));
    gl.useProgram(prog);
    loc = gl.getUniformLocation(prog, "viewport");
    buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    for (const [name, n, start] of [
      ["pos", 2, 0],
      ["tone", 4, 8],
      ["glyph", 2, 24],
    ]) {
      const a = gl.getAttribLocation(prog, name);
      gl.enableVertexAttribArray(a);
      gl.vertexAttribPointer(a, n, gl.FLOAT, false, 32, start);
    }
    gl.disable(gl.DEPTH_TEST);
    gl.enable(gl.BLEND);
  }
  if (gl) {
    link();
    canvas.addEventListener("webglcontextlost", (e) => e.preventDefault());
    canvas.addEventListener("webglcontextrestored", () => {
      link();
      canvas.dispatchEvent(new Event("restoregraph"));
    });
  }
  function resize(W, H, day, inks) {
    w = W;
    h = H;
    light = day;
    ratio = Math.min(gl ? 1.8 : 1.35, Math.max(1.25, devicePixelRatio), Math.sqrt(3.2e6 / (w * h)));
    canvas.width = Math.round(w * ratio);
    canvas.height = Math.round(h * ratio);
    basePalette = null;
    cachedSpace = null;
    palette = inks.map((hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255));
    if (ctx) ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  }
  function emit(x, y, i, opacity, r = 0, halo = 0) {
    if (cursor === data.length) {
      const next = new Float32Array(data.length * 2);
      next.set(data);
      data = next;
    }
    const rgb = palette[i];
    data[cursor++] = x;
    data[cursor++] = y;
    data[cursor++] = rgb[0];
    data[cursor++] = rgb[1];
    data[cursor++] = rgb[2];
    data[cursor++] = Math.min(1, opacity);
    data[cursor++] = r;
    data[cursor++] = halo;
  }
  function line(a, b, i, alpha, width = 0.65) {
    const value = alpha * width * (gl ? ratio : 1) * (light ? 1.27 : 1);
    if (value < 0.006) return;
    emit(a[0], a[1], i, value);
    emit(b[0], b[1], i, value);
    if (wideScene() && i < 3 && !light) {
      const blend = 0.24 + 0.23 * Math.sin(b[0] * 0.013 + b[1] * 0.021);
      for (let j = 0; j < 3; j++) data[cursor - 6 + j] = mix(palette[i][j], palette[3][j], blend);
    }
  }
  function raster() {
    ctx.clearRect(0, 0, w, h);
    ctx.globalCompositeOperation = light ? "source-over" : "lighter";
    const rgb = palette.map((p) => "rgb(" + p.map((n) => Math.round(n * 255)).join(",") + ")");
    const color = (i) =>
      rgb[
        data[i + 7] > 1
          ? 4
          : palette.findIndex((p) => Math.abs(p[0] - data[i + 2]) < 0.001 && Math.abs(p[1] - data[i + 3]) < 0.001)
      ] || rgb[0];
    for (let i = 0; i < split; i += 16) {
      ctx.globalAlpha = Math.min(1, data[i + 5] * 1.3);
      ctx.lineWidth = 0.78;
      ctx.strokeStyle = color(i);
      ctx.beginPath();
      ctx.moveTo(data[i], data[i + 1]);
      ctx.lineTo(data[i + 8], data[i + 9]);
      ctx.stroke();
    }
    for (let i = split; i < cursor; i += 8) {
      const x = data[i],
        y = data[i + 1],
        r = data[i + 6];
      ctx.globalAlpha = data[i + 5];
      ctx.fillStyle = color(i);
      if (data[i + 7]) {
        const fade = ctx.createRadialGradient(x, y, 0, x, y, r);
        fade.addColorStop(0, color(i));
        fade.addColorStop(0.4, color(i).replace(")", ",.25)"));
        fade.addColorStop(1, "transparent");
        ctx.fillStyle = fade;
        ctx.fillRect(x - r, y - r, 2 * r, 2 * r);
      } else point(ctx, x, y, r);
    }
  }
  function flush() {
    if (!gl) raster();
    else if (!gl.isContextLost()) {
      gl.viewport(0, 0, canvas.width, canvas.height);
      gl.uniform3f(loc, w, h, ratio);
      gl.blendFunc(gl.ONE, light ? gl.ONE_MINUS_SRC_ALPHA : gl.ONE);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.bufferData(gl.ARRAY_BUFFER, data.subarray(0, cursor), gl.STREAM_DRAW);
      gl.drawArrays(gl.LINES, 0, split / 8);
      gl.drawArrays(gl.POINTS, split / 8, (cursor - split) / 8);
    }
    cursor = split = 0;
  }
  let cachedSpace, basePalette;
  function colorize() {
    if (!basePalette) basePalette = palette;
    if (cachedSpace === sceneRange) return;
    cachedSpace = sceneRange;
    if (gl && "drawingBufferColorSpace" in gl) gl.drawingBufferColorSpace = wideScene() ? "display-p3" : "srgb";
    const wide = wideScene() && gl?.drawingBufferColorSpace === "display-p3";
    palette = !wide
      ? basePalette
      : light
        ? [
            [0, 0.31, 0.78],
            [0.83, 0.1, 0.11],
            [0.71, 0.41, 0],
            [0.09, 0.29, 0.56],
            [0.4, 0.75, 1],
          ]
        : [
            [0.095, 0.68, 1],
            [1, 0.205, 0.135],
            [1, 0.635, 0.055],
            [0.79, 0.925, 1],
            [0.02, 0.29, 0.87],
          ];
  }
  return {
    dispose() {
      gl?.getExtension("WEBGL_lose_context")?.loseContext();
    },
    resize,
    colorize,
    line,
    emit,
    flush,
    beginPoints() {
      split = cursor;
    },
    accelerated: !!gl,
  };
}

// Движение рассчитывается один раз на узел. Полосы нитей, окончания
// связей, вспышки и подписи используют одну и ту же координату.
function illustration(scene, signal) {
  const plate = $("#field"),
    labels = $$("#peaks button"),
    renderer = graphOutput(plate);
  const sin = Math.sin,
    cos = Math.cos,
    PI = Math.PI;
  const normal = () => rnd() + rnd() + rnd() - 1.5;
  const near = (a, b, u) => [mix(a[0], b[0], u), mix(a[1], b[1], u)];
  const len = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
  const c = null;
  let W,
    H,
    k,
    day,
    rnd,
    entropy,
    hubs,
    vertices,
    edges,
    bonds,
    lights,
    stars,
    paths,
    flights,
    interactive,
    inks,
    amplitude,
    small;
  let cache = "",
    elapsed = 0,
    focusNode = -1;
  const cursor = { x: 0, y: 0, tx: 0, ty: 0, weight: 0, over: false };
  function capture(p, range = 0) {
    if (!p.origin) {
      p.origin = [...p];
      p.drift = range;
      p.phase = entropy() * tau;
      p.speed = 0.48 + entropy() * 0.45;
      p.engage = 0;
      vertices.push(p);
    } else if (range) p.drift = range;
  }
  function wire(_, points, i, alpha, width = 0.68) {
    for (const p of points) capture(p);
    edges.push({ points, i, alpha, width });
  }
  function bond(a, b, i, alpha, width) {
    capture(a);
    capture(b);
    bonds.push({ a, b, i, alpha, width, cycle: 0.38 + entropy() * 0.81, delay: entropy() * tau, rest: len(a, b) });
  }
  function cloud(_, q, r, i, a) {
    capture(q);
    lights.push([q, r, typeof i === "string" ? 4 : i, a, 1]);
  }
  function dot(_, q, r, i, a) {
    capture(q);
    lights.push([q, r, i, a, 0]);
  }
  function lightAt(_, p, i, s, a = 1) {
    cloud(c, p, s * 9, i, 0.28 * a);
    cloud(c, p, s * 3, i, 0.52 * a);
    dot(c, p, s, day ? i : 3, a);
  }
  function particle(pts, i, s = 1.1, t = 3, group = i) {
    flights.push({ pts, i, s: s * k, t, group, offset: rnd() });
  }
  function sample(p, u) {
    const t = cap(u, 0, 0.999999) * (p.length - 1),
      h = Math.floor(t);
    return near(p[h], p[h + 1], t - h);
  }
  // Между узлами идут пучки волокон переменной толщины. Их концы
  // сходятся в общих точках, поперечные связи создают сетчатый рисунок.
  function filament(a, b, i, width, bow, amount, power = 1) {
    const d = len(a, b),
      ux = (b[0] - a[0]) / d,
      uy = (b[1] - a[1]) / d;
    const n = Math.max(6, Math.floor(d / (20 * k)));
    const mid = normal() * width * 0.65,
      spin = rnd() * tau;
    function curve(u, h, phase, shred) {
      const amp = sin(u * PI),
        off = amp * (bow + h * (0.6 + 0.38 * sin(phase + u * 5)) + mid * sin(u * 6 + spin) + shred * normal());
      return [a[0] + u * d * ux - off * uy, a[1] + u * d * uy + off * ux];
    }
    for (let j = 0; j < amount; j++) {
      const phase = rnd() * tau,
        spread = width * normal(),
        pts = [];
      for (let z = 0; z <= n; z++) pts.push(curve(z / n, spread, phase, width * (0.018 + rnd() * 0.16)));
      pts[0] = a;
      pts[n] = b;
      wire(c, pts, i, (0.026 + rnd() ** 3 * 0.13) * power, 0.38 + rnd() * 0.42);
      if (j % 15 === 0) particle(pts, i, 0.65 + rnd() * 0.92, 1.9 + rnd() * 3);
      if (j < amount * 0.74) {
        const u = rnd() * 0.85;
        wire(c, [sample(pts, u), sample(pts, u + 0.15)], 3, 0.09 * power, 0.5);
      }
    }
    const lattice = [];
    for (let j = 0; j < amount * 2.7; j++) {
      const u = rnd(),
        h = width * normal() * 1.7;
      const q = curve(u, h, rnd() * tau, width * 0.19);
      lattice.push({ u, q });
      const size = (0.32 + rnd() ** 4 * 1.17) * k;
      capture(q, 0.33);
      dot(c, q, size, i, power * (0.3 + rnd() * 0.54));
      if (size > 1.17 * k) lightAt(c, q, i, size * 0.78, 0.52 * power);
      if (j % 5 === 0) wire(c, [q, rnd() < 0.5 ? a : b], i, 0.078 * power, 0.58);
      if (j % 8 === 0) stars.push([q, i, size, rnd() * tau]);
    }
    lattice.sort((a, b) => a.u - b.u);
    for (let j = 0; j < lattice.length; j++) {
      const p = lattice[j].q;
      for (let m = 1; m <= 3 && j + m < lattice.length; m++) {
        const q = lattice[j + m].q;
        if (len(p, q) < width * 1.4) bond(p, q, i, (0.08 + rnd() * 0.17) * power, 0.48);
      }
    }
  }
  function constellation(small) {
    const span = small ? 1.1 * W : Math.min(W * 0.66, H * 1.55),
      high = small ? H : Math.min(H, span * 1.3);
    const X = small ? -W * 0.11 : W * 0.735 - span * 0.54,
      Y = small ? 0 : H * 0.54 - high * 0.5;
    const pt = (x, y) => [X + x * span, Y + y * high];
    const A = pt(0.355, 0.448),
      B = pt(0.686, 0.272),
      C = pt(0.661, 0.706),
      O = pt(0.558, 0.504);
    if (small) {
      A[0] = W * 0.235;
      B[0] = W * 0.719;
      B[1] = H * 0.302;
      C[0] = W * 0.626;
      C[1] = H * 0.67;
    }
    hubs = [A, B, C];
    labels.forEach((b, j) => {
      b.style.left = hubs[j][0] + "px";
      b.style.top = hubs[j][1] + "px";
    });
    const u = Math.min(span / 920, high / 755) * 1.1;
    cloud(c, O, 415 * u, day ? "#83c6ff" : "#1560bd", day ? 0.13 : 0.27);
    for (const [j, p] of hubs.entries()) cloud(c, p, 234 * u, j, day ? 0.09 : 0.15);
    const V = [
      A,
      B,
      C,
      O,
      pt(0.512, 0.235),
      pt(0.43, 0.64),
      pt(0.824, 0.498),
      pt(0.86, 0.202),
      pt(0.235, 0.786),
      pt(0.274, 0.23),
      pt(0.683, 0.868),
      pt(0.85, 0.802),
      pt(0.495, 0.08),
      pt(0.16, 0.562),
      pt(0.74, 0.396),
      pt(0.57, 0.734),
      pt(0.851, 0.623),
      pt(0.55, 0.41),
    ];
    V.forEach((v, j) => capture(v, j < 3 ? 0.28 : 0.49));
    const branches = [
      [0, 3, 0, 87, 9, 122],
      [3, 1, 1, 65, 41, 54],
      [1, 4, 1, 34, 8, 32],
      [4, 0, 0, 45, 9, 63],
      [0, 5, 0, 50, 24, 51],
      [5, 3, 0, 48, 20, 50],
      [3, 2, 2, 56, -17, 82],
      [5, 2, 0, 40, 28, 40],
      [2, 15, 2, 28, 5, 24],
      [3, 14, 0, 46, -7, 44],
      [14, 1, 1, 28, 8, 24],
      [0, 1, 0, 53, -50, 28],
      [4, 3, 0, 65, 6, 56],
      [17, 0, 0, 31, 16, 19],
      [17, 1, 1, 36, -16, 20],
      [17, 2, 2, 42, 3, 28],
      [2, 6, 2, 55, 26, 32],
      [14, 6, 0, 40, 12, 24],
      [6, 16, 0, 34, 16, 18],
      [16, 2, 2, 28, 7, 23],
      [6, 7, 1, 56, -5, 20],
      [7, 1, 1, 32, 1, 41],
      [2, 11, 2, 36, -34, 29],
      [2, 10, 2, 32, 12, 29],
      [15, 10, 0, 35, 3, 16],
      [15, 5, 0, 44, -2, 31],
      [8, 5, 0, 42, 18, 65],
      [13, 0, 0, 36, 13, 39],
      [9, 0, 0, 58, 14, 38],
      [9, 4, 0, 39, -14, 22],
      [12, 4, 0, 28, -6, 32],
      [12, 1, 1, 66, -13, 28],
      [3, 6, 0, 25, -35, 19],
      [5, 13, 0, 51, -13, 13],
      [11, 10, 2, 25, 11, 15],
      [9, 12, 0, 28, -15, 18],
      [8, 13, 0, 24, 17, 14],
    ];
    for (let z = 0; z < branches.length; z++) {
      const [a, b, i, w, bow, n] = branches[z];
      filament(V[a], V[b], i, w * u, bow * u, n, z < 18 ? 1 : 0.76);
    }
    const outer = [
      [9, 0.07, -0.03],
      [12, 0.28, -0.05],
      [12, 0.65, -0.07],
      [1, 0.77, -0.15],
      [7, 1.12, -0.04],
      [7, 1.04, 0.24],
      [6, 1.13, 0.37],
      [16, 1.16, 0.5],
      [11, 1.06, 1.1],
      [10, 0.54, 1.1],
      [8, 0.02, 1],
      [8, 0.31, 1.04],
      [13, -0.11, 0.41],
      [13, -0.1, 0.72],
      [0, -0.05, 0.08],
      [5, 0.32, 1.07],
      [11, 1.02, 0.68],
      [6, 1.06, 0.02],
    ];
    for (const [j, x, y] of outer) {
      const i = [1, 7].includes(j) ? 1 : [10, 11].includes(j) ? 2 : 0;
      const a = V[j],
        b = pt(x, y),
        m = near(a, b, 0.505);
      m[0] += normal() * 56 * u;
      m[1] += normal() * 66 * u;
      filament(a, m, i, (24 + rnd() * 52) * u, normal() * 25 * u, 15 + Math.floor(rnd() * 24), 0.64);
      filament(m, b, i, (48 + rnd() * 70) * u, normal() * 53 * u, 17, 0.4);
      lightAt(c, m, i, (1 + rnd() * 1.4) * k, 0.74);
    }
    // Соседние и дальние связи между облаками точек.
    const nodes = [];
    for (let j = 0; j < 1750; j++) {
      const origin = V[Math.floor(rnd() * V.length)];
      const x = origin[0] + normal() * span * 0.35,
        y = origin[1] + normal() * high * 0.38;
      const p = [x, y],
        i = x < O[0] ? 0 : y < O[1] ? 1 : 2;
      if (x < 0 || x > W || y < 0 || y > H) continue;
      nodes.push([p, i]);
      capture(p, 1);
      p.color = i;
      interactive.push(p);
      const s = (0.28 + rnd() ** 5 * 1.6) * k;
      dot(c, p, s, i, rnd() * 0.68 + 0.2);
      if (s > 1.3 * k) lightAt(c, p, i, s * 0.58, 0.64);
      if (rnd() < 0.54) wire(c, [origin, p], i, 0.065 + rnd() * 0.058, 0.46);
    }
    for (let j = 0; j < nodes.length; j++) {
      const [p, i] = nodes[j];
      for (let m = j + 1; m < Math.min(nodes.length, j + 180); m++) {
        const q = nodes[m][0],
          d = Math.abs(q[1] - p[1]) + Math.abs(q[0] - p[0]);
        if (d < span * 0.088) bond(p, q, i, 0.085 + rnd() * 0.22, 0.59);
      }
    }
    for (const [idx, p] of V.entries()) {
      const n = idx < 4 ? 134 : 39,
        i = [1, 7, 14].includes(idx) ? 1 : [2, 10, 11, 15].includes(idx) ? 2 : 0;
      for (let j = 0; j < n; j++) {
        const a = rnd() * tau,
          r = (4 + rnd() ** 2 * (idx < 4 ? 186 : 86)) * u;
        const q = [p[0] + cos(a) * r, p[1] + sin(a) * r];
        capture(q, 0.53);
        bond(p, q, i, 0.1 + rnd() * 0.24, 0.44);
        dot(c, q, (0.3 + rnd() ** 4 * 1.3) * k, i, rnd() * 0.74);
        if (idx < 3 && j % 3 === 0) paths.push({ p: [p, q], i });
      }
      lightAt(c, p, i, (idx < 4 ? 3.3 : 1.75) * k, 0.91);
      cloud(c, p, (idx < 4 ? 53 : 29) * u, i, 0.26);
    }
    for (let j = 0; j < 3; j++) {
      for (let z = 0; z < 20; z++) {
        const dest = z < 10 ? O : hubs[(j + 1 + (z % 2)) % 3],
          mid = near(hubs[j], dest, 0.52);
        mid[0] += normal() * 85 * u;
        mid[1] += normal() * 85 * u;
        paths.push({ p: [hubs[j], mid, dest], i: j });
      }
    }
  }

  function build() {
    const width = scene.clientWidth,
      height = scene.clientHeight;
    if (!width || !height) return;
    const pale = root.dataset.theme === "light",
      compact = innerWidth <= 760;
    const key = [width, height, pale, compact, devicePixelRatio].join("/");
    if (cache === key) return;
    cache = key;
    W = width;
    H = height;
    day = pale;
    small = compact;
    k = cap(Math.min(W / 1410, H / 770), 0.74, 1.65);
    amplitude = Math.min(small ? 2.45 : 5.2 * k, H * 0.011);
    inks = day
      ? ["#0963b8", "#d3373c", "#c17b00", "#20578d", "#83c6ff"]
      : ["#63bcff", "#ff665e", "#ffad45", "#e2f5ff", "#1560bd"];
    renderer.resize(W, H, day, inks);
    vertices = [];
    edges = [];
    bonds = [];
    lights = [];
    flights = [];
    stars = [];
    paths = [];
    interactive = [];
    rnd = seed(1458);
    entropy = seed(7205);
    constellation(small);
    paths.forEach((route) => route.p.forEach((q) => capture(q)));
    cursor.weight = 0;
    cursor.over = false;
    mapRoutes();
    draw(0);
  }
  function ease(u) {
    u = cap(u, 0, 1);
    return u * u * (3 - 2 * u);
  }
  // Узлы смещаются независимо. У основных нитей неподвижный каркас.
  function move(dt) {
    const z = elapsed,
      s = amplitude;
    const lag = 1 - Math.exp(-dt * 30);
    cursor.x += lag * (cursor.tx - cursor.x);
    cursor.y += lag * (cursor.ty - cursor.y);
    cursor.weight += (1 - Math.exp(-dt * 12)) * ((cursor.over ? 1 : 0) - cursor.weight);
    const radius = small ? 96 : 176 * k,
      r2 = radius * radius;
    for (const p of vertices) {
      const d = p.drift;
      if (!d) continue;
      const a = p.phase + z * p.speed * 0.63;
      let X = p.origin[0] + s * d * cos(a),
        Y = p.origin[1] + s * d * 0.78 * sin(a * 0.86 + p.phase);
      if (cursor.weight > 0.001) {
        const dx = cursor.x - X,
          dy = cursor.y - Y,
          d2 = dx * dx + dy * dy;
        if (d2 < r2) {
          const force = 0.027 * cursor.weight * (1 - d2 / r2) ** 2 * d;
          X += force * dx;
          Y += force * dy;
        }
      }
      p[0] = X;
      p[1] = Y;
    }
    for (let i = 0; i < 3; i++) {
      const p = hubs[i];
      labels[i].style.translate = (p[0] - p.origin[0]).toFixed(2) + "px " + (p[1] - p.origin[1]).toFixed(2) + "px";
    }
  }
  // Подключения распределены по направлениям, чтобы ближайшее облако
  // не забирало все связи. У каждой связи есть время на затухание.
  function drawContacts(dt, line, lamp) {
    const pointer = [cursor.x, cursor.y],
      radius = small ? 104 : 188 * k;
    const sectors = small ? 10 : 16,
      nearest = Array(sectors).fill(null),
      costs = Array(sectors).fill(Infinity);
    if (cursor.weight > 0.01) {
      for (const q of interactive) {
        const dx = q[0] - pointer[0],
          dy = q[1] - pointer[1],
          d2 = dx * dx + dy * dy;
        if (d2 > radius * radius || d2 < 100) continue;
        const bin = Math.floor(((Math.atan2(dy, dx) + PI) * sectors) / tau) % sectors;
        const cost = Math.abs(Math.sqrt(d2) - radius * 0.54) - q.engage * radius * 0.3;
        if (cost < costs[bin]) {
          nearest[bin] = q;
          costs[bin] = cost;
        }
      }
    }
    for (const q of nearest) if (q) q.current = true;
    for (const q of interactive) {
      if (!q.current && q.engage < 0.008) continue;
      const goal = q.current ? cursor.weight : 0;
      q.engage += (goal - q.engage) * (1 - Math.exp(-dt * (q.current ? 16 : 10)));
      q.current = false;
      const a = q.engage;
      if (a < 0.008) continue;
      const tip = (elapsed * 0.94 + q.phase * 0.78) % 1;
      line(pointer, q, q.color, 0.72 * a, 0.91);
      lamp(q, q.color, 1.56 * k, a);
      const head = near(pointer, q, tip);
      line(near(pointer, q, Math.max(0, tip - 0.17)), head, q.color, a, 1.22);
      lamp(head, q.color, 1.44 * k, a * Math.sin(tip * PI));
    }
  }
  // Маршруты проходят по тем же нитям, что и фоновые пакеты.
  // В местах стыка они ветвятся. Точки маршрута хранятся по ссылке.
  const routesByEnd = new Map();
  let signals = [],
    sequence = 0;
  function mapRoutes() {
    routesByEnd.clear();
    signals = [];
    for (const f of flights) {
      for (const pts of [f.pts, [...f.pts].reverse()]) {
        const key = pts[0];
        if (!routesByEnd.has(key)) routesByEnd.set(key, []);
        routesByEnd.get(key).push({ pts, color: f.i });
      }
    }
  }
  function dispatchSignals(origin) {
    if (!playing || !vertices) return;
    const rand = seed(654321 + ++sequence * 101);
    const closest = flights
      .map((f) => {
        let d = Infinity,
          index = 0;
        for (let j = 0; j < f.pts.length; j++) {
          const metric = len(origin, f.pts[j]);
          if (metric < d) {
            d = metric;
            index = j;
          }
        }
        return { d, index, f };
      })
      .sort((a, b) => a.d - b.d)
      .slice(0, small ? 16 : 26);
    const add = (pts, color, delay) => {
      const marks = [0];
      for (let i = 1; i < pts.length; i++) marks.push(marks[i - 1] + len(pts[i - 1], pts[i]));
      const distance = marks.at(-1),
        speed = (small ? 280 : 495 * k) * (0.81 + 0.46 * rand());
      if (distance < 3) return delay;
      signals.push({ pts, color, start: elapsed + delay, speed, marks, distance, scale: 0.82 + 0.43 * rand() });
      return delay + distance / speed;
    };
    const fork = (end, prev, time, amount) => {
      const choices = (routesByEnd.get(end) || []).filter((r) => r.pts.at(-1) !== prev);
      for (let i = 0; i < amount && choices.length; i++) {
        const pick = Math.floor(rand() * choices.length);
        const { pts, color } = choices.splice(pick, 1)[0];
        add(pts, color, time + rand() * 0.12);
      }
    };
    closest.forEach(({ f, index }, j) => {
      const forward = f.pts.slice(index),
        back = f.pts.slice(0, index + 1).reverse();
      const direction = forward.length < 3 ? back : back.length < 3 ? forward : j % 2 ? back : forward;
      const delay = j < 10 ? 0.012 * j : 0.08 + rand() * 0.42;
      const pts = len(origin, direction[0]) < 2 ? direction : [origin, ...direction];
      const time = add(pts, f.i, delay);
      const end = direction.at(-1);
      fork(end, end === f.pts[0] ? f.pts.at(-1) : f.pts[0], time, 3);
    });
    if (signals.length > 240) signals.splice(0, signals.length - 240);
  }
  function drawSignals(line, lamp, glints) {
    signals = signals.filter((f) => (elapsed - f.start) * f.speed < f.distance);
    for (const f of signals) {
      const distance = (elapsed - f.start) * f.speed;
      if (distance < 0) continue;
      const { pts, marks, scale, color } = f;
      const strength = Math.min(1, distance / 9, (f.distance - distance) / 15);
      let index = 1;
      while (index < marks.length - 1 && marks[index] < distance) index++;
      const head = near(
        pts[index - 1],
        pts[index],
        (distance - marks[index - 1]) / Math.max(0.001, marks[index] - marks[index - 1]),
      );
      const tail = Math.min(61 * k, f.distance * 0.62);
      let tip = head;
      for (let n = 1; n <= 6; n++) {
        const at = Math.max(0, distance - (n * tail) / 6);
        while (index > 1 && marks[index - 1] > at) index--;
        const prev = near(
          pts[index - 1],
          pts[index],
          (at - marks[index - 1]) / Math.max(0.001, marks[index] - marks[index - 1]),
        );
        const glow = (strength * (7 - n)) / 6;
        line(tip, prev, color, glow, 1.64 * scale);
        const samples = Math.ceil(len(tip, prev) / (2.3 * k));
        for (let j = 0; j < samples; j++) {
          const t = (j + 0.5) / samples;
          glints.push([mix(tip[0], prev[0], t), mix(tip[1], prev[1], t), color, glow, scale]);
        }
        tip = prev;
        if (at === 0) break;
      }
      lamp(head, color, 2.65 * k * scale, strength);
    }
  }

  function paint(dt) {
    renderer.colorize();
    const { line, emit } = renderer,
      lit = focusNode;
    function weight(i) {
      return lit < 0 ? (small ? 0.69 : 0.85) : i === lit ? 0.54 : 0.17;
    }
    const effects = [];
    function lamp(q, i, r, alpha) {
      effects.push([q[0], q[1], i, r, alpha]);
    }
    for (const e of edges) {
      const ps = e.points,
        a = e.alpha * weight(e.i);
      for (let j = 1; j < ps.length; j++) line(ps[j - 1], ps[j], e.i, a, e.width);
    }
    // Появление и затухание зависит от реальной дистанции и фазы связи.
    for (const link of bonds) {
      const { a, b, cycle, delay, i, alpha, width, rest } = link;
      const dx = a[0] - b[0],
        dy = a[1] - b[1],
        d = Math.sqrt(dx * dx + dy * dy);
      const nearness = (rest - d) / (amplitude * 0.94 + 1);
      const strength = ease(0.66 + 0.72 * sin(elapsed * cycle + delay) + nearness * 0.66);
      if (strength > 0) line(a, b, i, alpha * strength * weight(i) * 1.48, width);
    }
    for (const [q, col, s, h] of stars) {
      const a = sin(elapsed * 1.85 + h);
      if (a > 0.35) lamp(q, col, s * 0.88, (a - 0.35) * weight(col) * 1.18);
    }
    for (const a of flights) {
      if (lit >= 0 && a.group !== lit) continue;
      const u = (a.offset + elapsed / a.t) % 1,
        alpha = Math.min(1, u * 7, (1 - u) * 7);
      const q = sample(a.pts, u),
        tail = sample(a.pts, Math.max(0, u - 0.067));
      line(q, tail, a.i, 0.56 * alpha, 0.87 * k);
      lamp(q, a.i, a.s, alpha);
    }
    if (lit >= 0) {
      for (let j = 0; j < paths.length; j++) {
        const { i, p } = paths[j];
        if (i !== lit) continue;
        for (let m = 1; m < p.length; m++) line(p[m - 1], p[m], i, 0.47, 0.95);
        const u = (elapsed * 0.65 + j * 0.389) % 1;
        lamp(sample(p, u), i, 1.62 * k, sin(u * PI));
      }
    }
    drawContacts(dt, line, lamp);
    const glints = [];
    drawSignals(line, lamp, glints);
    renderer.beginPoints();
    for (const [p, r, i, alpha, halo] of lights) emit(p[0], p[1], i, alpha * weight(i), r, halo);
    for (const [x, y, i, v, s] of glints) {
      emit(x, y, i, v * 0.25, 8 * k * s, 1);
      emit(x, y, i, v * 0.86, k * s * 1.65);
    }
    for (const [x, y, i, s, a] of effects) {
      emit(x, y, i, 0.32 * a, s * 9, 1);
      emit(x, y, i, 0.64 * a, s * 3, 1);
      emit(x, y, day ? i : 3, a, s);
    }
    if (cursor.weight > 0.01) {
      emit(cursor.x, cursor.y, 0, cursor.weight * 0.33, 26 * k, 1);
      emit(cursor.x, cursor.y, 3, cursor.weight, 2.4 * k);
    }
    renderer.flush();
    const layer = displayEngine.begin(scene, W, H);
    if (layer) {
      for (const [p, r, i, alpha, halo] of lights) {
        if (!halo && r >= 1.32 * k)
          layer.add(
            "node",
            p[0],
            p[1],
            r * 3.9,
            i === 3 ? (p[0] < W * 0.69 ? 0 : p[1] < H * 0.52 ? 1 : 2) : i,
            alpha * weight(i) * 0.78,
          );
      }
      hubs.forEach((p, i) => layer.add("node", p[0], p[1], 11 * k, i, lit < 0 || i === lit ? 0.94 : 0.29));
      for (const [x, y, i, v, s] of glints) layer.add("trail", x, y, 3.8 * k * s, i, v * 0.84);
      for (const [x, y, i, s, a] of effects) layer.add("packet", x, y, s * 4.8, i, a);
      displayEngine.end(layer);
    }
  }
  function draw(dt) {
    if (!vertices) return;
    elapsed += dt;
    move(dt);
    paint(dt);
  }
  function select(i) {
    focusNode = i;
    labels.forEach((b, j) => (b.ariaPressed = String(i === j)));
    draw(0);
  }
  labels.forEach(
    (button, j) =>
      (button.onclick = () => {
        select(focusNode === j ? -1 : j);
        if (focusNode === j) dispatchSignals(hubs[j]);
        say(focusNode === -1 ? "Все связи" : "Выделены связи участника «" + names[j] + "»");
      }),
  );
  function aim(e) {
    if (!playing) return;
    if (e.target.closest(".mast,.deck,.calls,.copy")) {
      leave();
      return;
    }
    const bounds = scene.getBoundingClientRect();
    cursor.tx = e.clientX - bounds.left;
    cursor.ty = e.clientY - bounds.top;
    if (cursor.weight < 0.01) {
      cursor.x = cursor.tx;
      cursor.y = cursor.ty;
    }
    cursor.over = cursor.ty >= 0 && cursor.ty <= H && (small || cursor.tx >= W * 0.34);
  }
  function leave() {
    cursor.over = false;
  }
  const zone = $("#poster");
  zone.addEventListener("pointermove", aim, { passive: true });
  zone.addEventListener("pointerleave", leave);
  zone.addEventListener("pointercancel", leave);
  window.addEventListener("blur", leave, { signal });
  window.addEventListener("scroll", leave, { passive: true, signal });
  zone.addEventListener("pointerup", (e) => {
    if (e.pointerType === "touch") leave();
  });
  zone.addEventListener("click", (e) => {
    if (!playing || e.target.closest("button,.mast,.deck,.calls,.copy")) return;
    const b = scene.getBoundingClientRect();
    const x = e.clientX - b.left,
      y = e.clientY - b.top;
    if (y >= 0 && y <= H && (small || x > W * 0.34)) dispatchSignals([x, y]);
  });
  plate.addEventListener("restoregraph", () => draw(0));
  return { build, draw, select, leave, dispose: renderer.dispose, delay: renderer.accelerated ? 14 : 32 };
}

export function mountNetwork(scene, onMotion) {
  const controller = new AbortController(),
    { signal } = controller;
  const graph = illustration(scene, signal);
  let visible = false,
    last = 0,
    frame;
  function paint(now) {
    if (!visible || !playing) return;
    if (now - last >= graph.delay) {
      graph.draw(Math.min(0.074, (now - last) / 1000));
      last = now;
    }
    frame = requestAnimationFrame(paint);
  }
  function refresh() {
    cancelAnimationFrame(frame);
    if (!visible) return;
    graph.build();
    graph.draw(0);
    if (playing) frame = requestAnimationFrame(paint);
  }
  function motion(on) {
    playing = on;
    onMotion(on);
    if (!on) graph.leave();
    refresh();
  }
  const viewport = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    refresh();
  });
  const size = new ResizeObserver(refresh);
  viewport.observe(scene);
  size.observe(scene);
  window.addEventListener("displaychange", refresh, { signal });
  window.addEventListener(
    "keydown",
    (e) => {
      if (e.key === "Escape") graph.select(-1);
    },
    { signal },
  );
  reduced.addEventListener("change", () => motion(!reduced.matches), { signal });
  motion(!reduced.matches);
  return {
    toggle: () => motion(!playing),
    dispose() {
      controller.abort();
      viewport.disconnect();
      size.disconnect();
      cancelAnimationFrame(frame);
      graph.dispose();
    },
  };
}
