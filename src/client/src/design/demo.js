import { at, route, paintSignal } from "./signals.js";
import { paintGauge, glow, flashDuration } from "./gauge.js";
import { makeArt, drawArt, surface, line, point, halo, palette } from "./wave.js";
import { displayEngine, sceneRange, cap, mobile, reduced, personLight } from "./display.js";
import { paintIconLight } from "./iconLight";
import { icon } from "./icons.js";
import "./hdr.css";
const $ = (s) => document.querySelector(s),
  $$ = (s) => [...document.querySelectorAll(s)];
const root = document.documentElement;
$$("[data-icon]").forEach((e) => e.insertAdjacentHTML("afterbegin", icon(e.dataset.icon)));

// 100 ms per simulation step. A copy stores one sender per accepted block.
// Sender = recipient for direct HTTP. Unfinished work never counts as receipt.
const names = ["Вы", "Анна", "Марк", "София", "Илья", "Лиза", "Денис", "Ольга", "Павел", "Юля"];
const rates = [24, 16, 20, 13, 22, 10, 14, 18, 12, 15],
  MB = 16,
  N = 200,
  TOTAL = MB * N;
const ids = names.map((_, i) => i),
  limit = ids.length;
const order = Array.from({ length: N }, (_, i) => (i * 73) % N);
const player = (i) => ({
  id: i,
  online: true,
  blocks: Array(N).fill(-1),
  by: ids.map(() => 0),
  sent: ids.map(() => []),
  total: 0,
  job: -1,
  partial: 0,
  links: ids.map(() => null),
  stage: "get",
  built: 0,
  checked: 0,
});

const sessionOptions = { p2p: true, ceiling: 25 };
function serverRate(i) {
  return Math.min(sessionOptions.ceiling, rates[i]);
}
function assignHTTP(ps) {
  const online = ps.filter((p) => p.online);
  for (const p of online) {
    if (p.job !== -1 || p.stage !== "get") continue;
    const n = sessionOptions.p2p
      ? order.find((k) => online.every((q) => q.blocks[k] === -1 && q.job !== k))
      : order.find((k) => p.blocks[k] === -1);
    if (n !== undefined) p.job = n;
  }
}
function queuePeers(ps) {
  if (!sessionOptions.p2p) return;
  for (const p of ps) {
    if (!p.online || p.stage !== "get") continue;
    const pending = new Set(p.links.filter(Boolean).map((j) => j.k));
    pending.add(p.job);
    for (const q of ps) {
      if (p === q || !q.online || p.links[q.id]) continue;
      // A participant can also relay a block whose original owner has left.
      const k = order.find(
        (k) =>
          p.blocks[k] < 0 &&
          q.blocks[k] >= 0 &&
          !pending.has(k) &&
          (q.blocks[k] === q.id || !ps[q.blocks[k]].online),
      );
      if (k !== undefined) {
        p.links[q.id] = { k, units: 0 };
        pending.add(k);
      }
    }
    // A previous sender may have rejoined without the block in its new
    // copy. Use any remaining holder when the first relay pass is idle.
    if (!p.links.some(Boolean)) {
      const q = ps.find(
        (q) => q !== p && q.online && order.some((k) => k !== p.job && p.blocks[k] === -1 && q.blocks[k] >= 0),
      );
      if (q) {
        const k = order.find((k) => k !== p.job && p.blocks[k] === -1 && q.blocks[k] >= 0);
        p.links[q.id] = { k, units: 0 };
      }
    }
  }
}
function setP2P(on) {
  if (on === sessionOptions.p2p) return;
  sessionOptions.p2p = on;
  const ps = state.clients;
  // Switching on reconciles duplicate HTTP work by keeping the most
  // advanced unfinished request. Received blocks and attribution stay put.
  const pending = new Set();
  const participants = ps.filter((p) => p.online).sort((a, b) => b.partial - a.partial);
  for (const p of participants) {
    p.links.fill(null);
    if (p.job === -1 || !on) continue;
    if (pending.has(p.job) || participants.some((q) => q.blocks[p.job] !== -1)) {
      p.partial = 0;
      p.job = -1;
    } else pending.add(p.job);
  }
  assignHTTP(ps);
  queuePeers(ps);
  lastStep = motionTime();
  update();
  drawScenes(0);
}

function fresh(n) {
  const s = { clients: ids.map(player), time: 0, paused: false };
  s.clients.forEach((p) => (p.online = p.id < n));
  assignHTTP(s.clients);
  return s;
}
function receive(s, p, k, from) {
  if (p.blocks[k] !== -1) return;
  p.blocks[k] = from;
  p.by[from]++;
  p.total++;
  if (from !== p.id) s.clients[from].sent[p.id].push(k);
  if (p.total === N) p.stage = "build";
}
function tick(s) {
  if (s.paused || complete(s)) return;
  const ps = s.clients;
  s.time++;
  for (const p of ps) {
    if (!p.online) continue;
    if (p.stage === "build") {
      for (let i = 0; i < 6 && p.built < N && p.blocks[p.built] >= 0; i++) p.built++;
      if (p.built === N) {
        p.stage = "verify";
      }
    } else if (p.stage === "verify") {
      p.checked += 5;
      if (p.checked === N) {
        p.stage = "done";
      }
    }
    if (p.job !== -1) {
      p.partial += serverRate(p.id);
      if (p.partial >= MB * 10) {
        p.partial -= MB * 10;
        receive(s, p, p.job, p.id);
        p.job = -1;
      }
    }
    for (const q of ps) {
      const link = p.links[q.id];
      if (!link) continue;
      link.units += relayRate(q.id, p.id);
      if (link.units >= MB * 10) {
        receive(s, p, link.k, q.id);
        p.links[q.id] = null;
      }
    }
  }
  assignHTTP(ps);
  queuePeers(ps);
}
function setMember(s, i, online) {
  if (!i || s.clients.some((p) => p.online && p.stage !== "get")) return;
  const ps = s.clients,
    p = ps[i];
  if (online === p.online) return;
  p.online = online;
  // A departing member keeps its copy. Only outstanding tasks are returned.
  if (!online) {
    p.job = -1;
    p.partial = 0;
    p.links.fill(null);
    for (const q of ps) q.links[i] = null;
  } else {
    // Avoid simultaneous origin work on a block available from the rejoined client.
    if (sessionOptions.p2p)
      for (const q of ps)
        if (q.job !== -1 && p.blocks[q.job] !== -1) {
          q.job = -1;
          q.partial = 0;
        }
  }
  assignHTTP(ps);
  queuePeers(ps);
}
const complete = (s) => s.clients.every((p) => !p.online || p.stage === "done");
const size = (v) => v.toLocaleString("ru") + " МиБ";
const pct = (p) => Math.floor((100 * p.total) / N);
const via = (p) => p.total - p.by[p.id];
const stageText = (p) =>
  ({ get: "Получение блоков", build: "Сборка файла", verify: "Проверка копии", done: "Готово" })[p.stage];
const progress = (p) =>
  p.stage === "build" ? p.built / N : p.stage === "verify" ? p.checked / N : p.stage === "done" ? 1 : 0;
const rate = (p) => (p.online && p.job >= 0 && !state.paused ? serverRate(p.id) : 0);

const nOnline = () => state.clients.filter((p) => p.online).length;
const startedEnd = () => state.clients.some((p) => p.online && p.stage !== "get");
const relayRate = (from, to) => 30 + ((from * 12 + to * 7) % 17);
function transferring(s, from, to) {
  const sender = s.clients[from],
    receiver = s.clients[to];
  if (s.paused || !sender.online || !receiver.online || receiver.stage !== "get") return false;
  if (from === to) return sender.job !== -1;
  const link = receiver.links[from];
  return !!link && receiver.blocks[link.k] === -1 && sender.blocks[link.k] !== -1;
}
const dispatch = (p) => p.sent.reduce((sum, delivered) => sum + delivered.length, 0);
const defaultN = 3;
let state = fresh(defaultN),
  all = true,
  filename = "Atlas-2026.zip",
  pin = -1,
  hover = -1,
  focus = -1;
const selected = () => (pin >= 0 ? pin : hover >= 0 ? hover : focus);
const speed = (v) => v + " МиБ/с";
const nText = (n) => n + (n === 1 ? " участник" : n <= 4 ? " участника" : " участников");
const blockText = (n) =>
  n +
  (n % 100 >= 11 && n % 100 <= 14
    ? " блоков"
    : n % 10 === 1
      ? " блок"
      : n % 10 > 1 && n % 10 < 5
        ? " блока"
        : " блоков");
const say = (msg) => {
  $("#status").textContent = msg;
};
const set = (el, v) => {
  const a = String(v);
  if (el.textContent !== a) el.textContent = a;
};
const label = (el, text, symbol) => {
  if (el.textContent !== text) el.innerHTML = icon(symbol) + text;
};
function personMarkup(i) {
  return (
    '<button class="user" aria-pressed="false" data-person="' +
    i +
    '"><span class="avatar">' +
    (i ? names[i][0] : icon("user")) +
    '</span><span class="ident"><span class="who">' +
    names[i] +
    '<small></small></span><span class="amount"></span></span></button>'
  );
}

const personEls = ids.map((i) => {
  const box = document.createElement("div");
  box.innerHTML = personMarkup(i);
  return box.firstElementChild;
});
$("#people").append(...personEls);
let meters = [],
  shown = [],
  t = 0,
  stopped = null,
  elapsedPause = 0;
let lastStep = 0;
function motionTime() {
  return (stopped ?? performance.now()) - elapsedPause;
}
function setPaused(hold) {
  if (hold && stopped == null) stopped = performance.now();
  if (!hold && stopped != null) {
    elapsedPause += performance.now() - stopped;
    stopped = null;
  }
  state.paused = hold;
  pauseGlow(hold);
}
function meterMarkup(i) {
  return (
    '<div class="meter" data-for="' +
    i +
    '"><div class="overline"><b></b><small></small></div>' +
    '<div class="shell"><div class="gauge" role="progressbar" aria-valuemin="0" aria-valuemax="200">' +
    '<div class="aura" aria-hidden="true"><i></i></div><canvas aria-hidden="true"></canvas></div><span class="routeValue"></span></div>' +
    '<strong class="percent"></strong><div class="breakdown"><span><b>HTTP</b><i></i></span><span><b>P2P</b><i></i></span></div>' +
    '<div class="output"><div class="orbit"><svg viewBox="0 0 40 40" class="ring" aria-hidden="true"><circle class="fileProgress" cx="20" cy="20" r="19" fill="none" stroke-width="1.7" pathLength="100"/></svg><span></span></div><small></small></div></div>'
  );
}
const graph = $("#diagram");
function drawMeters() {
  $("#mine").ariaPressed = String(!all);
  $("#all").ariaPressed = String(all);
  shown = ids.filter((i) => state.clients[i].online || (!all && state.clients[0].by[i]));
  graph.classList.toggle("mine", !all);
  graph.classList.toggle("wide", all && shown.length <= 4);
  graph.classList.toggle("dense", shown.length > 6);
  graph.style.setProperty("--across", Math.min(5, shown.length));
  for (const i of ids) personEls[i].hidden = !shown.includes(i);
  if (!shown.includes(pin)) pin = -1;
  $("#meters").innerHTML = (all ? shown : [0]).map(meterMarkup).join("");
  meters = $$(".meter").map((el, id) => {
    const q = (s) => el.querySelector(s);
    return {
      id,
      el,
      file: q(".overline b"),
      desc: q(".overline small"),
      pct: q(".percent"),
      gauge: q(".gauge"),
      canvas: q("canvas"),
      route: q(".routeValue"),
      live: state.clients[id].total / N,
      seam: state.clients[id].by[id] / N,
      direct: q(".breakdown span:first-child i"),
      p2p: q(".breakdown span:last-child i"),
      out: q(".output"),
      ring: q(".fileProgress"),
      icon: q(".orbit span"),
      status: q(".output small"),
    };
  });
  update();
  measure();
  meters.forEach(attachGlow);
}
function updateMeter(m) {
  const p = state.clients[m.id],
    r = progress(p),
    pctText = pct(p) + "%";
  set(m.file, all ? blockText(p.total) : filename);
  set(m.desc, all ? size(p.total * MB) : size(p.total * MB).replace(" МиБ", "") + " из " + size(TOTAL));
  set(m.pct, pctText);
  m.gauge.setAttribute("aria-valuenow", p.total);
  m.gauge.setAttribute("aria-label", "Получено · " + (p.id ? names[p.id] : "Моя копия"));
  m.gauge.setAttribute("aria-valuetext", p.total + " из 200 блоков, " + pctText);
  set(m.direct, size(p.by[p.id] * MB));
  set(m.p2p, size(via(p) * MB));
  if (m.out.dataset.stage !== p.stage) {
    m.out.dataset.stage = p.stage;
    m.icon.innerHTML = icon({ get: "file", build: "stack", verify: "offline", done: "check" }[p.stage]);
  }
  m.ring.style.strokeDasharray = r * 100 + " 100";
  const status =
    p.stage === "get"
      ? "Ожидание сборки"
      : p.stage === "done"
        ? "Готово"
        : stageText(p) + " · " + Math.floor(100 * r) + "%";
  m.out.title = status;
  m.out.setAttribute("aria-label", status);
  set(
    m.status,
    p.stage === "get"
      ? "Сборка"
      : p.stage === "done"
        ? "Готово"
        : (p.stage === "build" ? "Сборка " : "Проверка ") + Math.floor(100 * r) + "%",
  );
}
function inspect() {
  const i = selected(),
    ps = state.clients,
    p = ps[i];
  for (const j of shown) {
    const b = personEls[j];
    b.ariaPressed = String(j === pin);
    b.classList.toggle("lit", i === j);
    b.classList.toggle("dim", i >= 0 && i !== j);
  }
  let hint;
  if (!p) hint = "Выберите участника, чтобы увидеть его передачи";
  else if (all) {
    const receivers = ps.filter((q) => q.id !== i && transferring(state, i, q.id));
    const live = receivers.length;
    const now = !live
      ? "Нет активных передач"
      : live > 1
        ? "Сейчас получают " + nText(live)
        : receivers[0].id === 0
          ? "Сейчас получаете вы"
          : "Сейчас получает " + names[receivers[0].id];
    hint = names[i] + " · Передано по P2P " + size(dispatch(p) * MB) + " · " + now;
  } else
    hint =
      (i === 0 ? "Источник → Вы · HTTP" : "Источник → " + names[i] + " → Вы · P2P") +
      " · " +
      blockText(ps[0].by[i]) +
      " · " +
      size(ps[0].by[i] * MB);
  for (const m of meters) {
    const q = ps[m.id],
      count = i >= 0 ? q.by[i] : 0;
    const descr = count ? (i === q.id ? "HTTP" : "P2P") + " · " + size(count * MB) : "";
    set(m.route, descr);
    m.route.classList.toggle("inside", q.total <= N * 0.72);
    m.el.classList.toggle("linked", !!count);
    m.gauge.title = count
      ? names[i] + " · " + blockText(count) + " · " + size(count * MB)
      : names[q.id] + " · " + blockText(q.total);
    if (i >= 0) m.gauge.setAttribute("aria-description", names[i] + ", " + blockText(count));
    else m.gauge.removeAttribute("aria-description");
  }
  const el = $("#inspect");
  el.classList.toggle("has", !!p);
  if (el.textContent !== hint)
    el.innerHTML = p ? hint.replace(names[i], "<strong>" + names[i] + "</strong>") : icon("cursor") + hint;
  if (p) {
    el.style.setProperty("--sel", tones[i]);
    graph.style.setProperty("--sel", tones[i]);
  }
}
function update() {
  const ps = state.clients,
    me = ps[0],
    finished = complete(state),
    count = nOnline(),
    locked = startedEnd();
  for (const i of shown) {
    const el = personEls[i],
      p = ps[i];
    el.classList.toggle("out", !p.online);
    set(el.querySelector("small"), all ? "" : i === 0 ? "HTTP" : "P2P");
    const amount = all ? speed(rate(p)) : size(me.by[i] * MB);
    set(el.querySelector(".amount"), !p.online ? amount + " · офлайн" : amount);
    el.setAttribute(
      "aria-label",
      names[i] +
        (p.online ? "" : " вне комнаты") +
        ", " +
        (all || !i ? "HTTP" : "P2P") +
        ", " +
        amount +
        ", выделить путь",
    );
  }
  meters.forEach(updateMeter);
  inspect();
  const least = all
    ? ps
        .filter((p) => p.online)
        .reduce((a, p) => (a.built + a.total + a.checked <= p.total + p.built + p.checked ? a : p))
    : me;
  const stage = state.paused
    ? "На паузе"
    : finished
      ? "Готово"
      : least.stage === "get"
        ? "Загрузка"
        : stageText(least);
  if ($("#stage").textContent !== stage) {
    set($("#stage"), stage);
    say(stage);
  }
  set(
    $("#amount"),
    least.stage === "get"
      ? all
        ? speed(ps.reduce((n, p) => n + rate(p), 0)) + " по HTTP"
        : least.total + " из " + N + " блоков"
      : least.stage === "done"
        ? all
          ? count + " из " + count + " копий"
          : "Файл проверен"
        : Math.floor(100 * progress(least)) + "%",
  );
  label(
    $("#pause"),
    finished ? "Повторить" : state.paused ? (state.time ? "Продолжить" : "Начать") : "Пауза",
    finished || state.paused ? "play" : "pause",
  );
  $("#jump").disabled = locked;
  set($("#jump"), count === limit ? "Вернуть 3" : "Сразу 10");
  $("#add").disabled = locked || count === limit;
  $("#remove").disabled = locked || count === 1;
  $("#add").title = locked
    ? "Состав зафиксирован"
    : count === limit
      ? "Комната заполнена"
      : "Войдёт " + names[count];
  $("#remove").title = locked
    ? "Состав зафиксирован"
    : count === 1
      ? "Вы остаётесь в комнате"
      : "Выйдет " + names[count - 1];
  $("#skip").disabled = !ps.some((p) => p.online && p.total < N - 10);
  set($("#count"), nText(count));
  syncSettings(count, locked);
}

// The light uses the filled capsule's silhouette and protocol split. Two
// blurred copies behind the opaque bar disperse the light into the page.
const flashes = new Map();
function attachGlow(m) {
  if (flashes.has(m.id))
    glow(
      m.gauge,
      state.clients[m.id].by[m.id] / N,
      motionTime() - flashes.get(m.id),
      all && shown.length > 5,
      state.paused,
    );
}
function pauseGlow(hold) {
  for (const a of document.getAnimations()) {
    if (a.effect?.target?.closest(".aura")) {
      if (hold) a.pause();
      else a.play();
    }
  }
}

let light = false,
  tones = [],
  net,
  routes = [];
function tint() {
  light = root.dataset.theme === "light";
  tones = palette(light);
  for (const i of ids) personEls[i].style.setProperty("--tone", tones[i]);
}
let artKey = "",
  linkset = [];
function measure() {
  tint();
  const key = [innerWidth, innerHeight, $("#art").clientHeight, devicePixelRatio, sceneRange, light].join("/");
  if (artKey !== key) {
    makeArt();
    drawArt(t);
    artKey = key;
  }
  const small = mobile.matches;
  graph.classList.toggle("tight", !small && shown.length > 6 && innerHeight < 860);
  graph.style.setProperty("--thickness", cap(personEls[0].clientHeight * 0.54, 24, 52) + "px");
  net = surface($("#network"));
  const box = graph.getBoundingClientRect();
  function rect(el) {
    const b = el.getBoundingClientRect(),
      x = b.x - box.x,
      y = b.y - box.y;
    return { x, y, r: x + b.width, b: y + b.height, cx: x + b.width / 2, cy: y + b.height / 2 };
  }
  for (const m of meters) {
    m.ctx = surface(m.canvas);
    m.area = rect(m.gauge);
    const glyph = rect(m.icon.querySelector("svg") ?? m.icon);
    m.iconBox = { x: glyph.x, y: glyph.y, width: glyph.r - glyph.x };
  }
  const src = rect($("#source .orbit")),
    node = rect($("#source"));
  routes = [];
  linkset = [];
  for (const i of shown) {
    const el = personEls[i],
      avatar = rect(el.querySelector(".avatar")),
      txt = rect(el.querySelector(".ident"));
    if (small && !all) {
      const g = meters[0].area;
      const x = cap(txt.cx + (i < 5 ? -6 : 6), 16, net.w - 16);
      if (i < 5) routes.push(route(node.cx, node.b + 1, avatar.cx, avatar.y - 3, i, 0, "origin", true));
      const last = shown.length > 5;
      const fromY = last && i < 5 ? rect(personEls[shown.at(-1)].querySelector(".ident")).b : txt.b;
      const l = route(x, fromY + 5, g.x + g.cx, g.y - 64, i, 0, "in", true);
      linkset.push(l);
    } else {
      let r = route(src.r + 11, src.cy, avatar.x - 6, avatar.cy, i, i, "origin");
      if (small) {
        const rail = Math.max(2, avatar.x - 16);
        r.curve = [src.cx, src.b + 5, rail - 12, src.b + 14, rail, avatar.cy, avatar.x - 5, avatar.cy];
      }
      routes.push(r);
      const x = small ? avatar.r + 5 : Math.min(txt.r + 10, meters[0].area.x - 19),
        y = small ? avatar.cy : txt.cy;
      for (const m of meters) {
        linkset.push(route(x, y, m.area.x + 1, m.area.cy, i, m.id, "in"));
      }
    }
  }
  inspect();
  drawScenes(0);
}
function trace(...args) {
  paintSignal({ roomLight, light, dense: all && shown.length > 4 }, ...args);
}
// The same transfer drives the network curve and the light entering the bar.
function travel(from, to) {
  if (reduced.matches) return 0.58;

  const fraction = cap((motionTime() - lastStep) / 100, 0, 1);
  const p = state.clients[to];
  if (from === to) return cap((p.partial + serverRate(from) * fraction) / (MB * 10), 0, 1);
  const rate = relayRate(from, to);
  return cap((p.links[from].units / rate + fraction) / Math.ceil((MB * 10) / rate), 0, 1);
}
function drawNetwork(time) {
  const { c, w, h } = net;
  c.clearRect(0, 0, w, h);
  const sel = selected();
  for (const r of routes) {
    if (!transferring(state, r.i, r.i)) continue;
    const focus = r.i === sel;
    trace(c, r, time, focus ? tones[sel] : light ? "#4277a3" : "#83b9e8", focus ? 1 : sel >= 0 ? 0.1 : 0.54, 1);
  }
  for (const r of linkset) {
    const i = r.i,
      d = r.dest,
      direct = d === i,
      picked = sel === i;
    if ((sel >= 0 && !picked) || !transferring(state, i, d)) continue;
    const relay = all && !direct;
    // Show the whole fan-out of the selected sender even in a dense room.
    if (!picked && relay && shown.length > 5 && Math.abs(i - d) > 2) continue;
    const u = travel(i, d);
    const strength = Math.min(1, 0.35 + u * 5, 0.35 + (1 - u) * 5);
    trace(
      c,
      r,
      time,
      tones[i],
      strength * (picked ? 1 : relay ? (shown.length <= 4 ? 0.67 : 0.33) : 0.81),
      picked ? 0 : relay || mobile.matches ? 1 : 2,
      direct || (!all && !picked),
    );
    if (picked && !reduced.matches && u <= 0.52) {
      const f = u / 0.52;
      const [x, y] = at(r, f),
        [x0, y0] = at(r, Math.max(0, f - 0.09));
      c.save();
      c.lineCap = "round";
      c.lineWidth = 2.2;
      c.strokeStyle = tones[i];
      roomLight?.add("packet", x, y, 11, personLight(i), 1);
      line(c, x0, y0, x, y);
      halo(c, x, y, 10, tones[i], 0.8);
      c.fillStyle = light ? tones[i] : "#fff";
      point(c, x, y, 2.1);
      c.restore();
    }
  }
}

function drawGauge(m, dt) {
  const p = state.clients[m.id],
    i = selected();
  let delivery = null;
  if (i >= 0) {
    const live = transferring(state, i, p.id);
    const before = i === p.id ? 0 : p.by[p.id] + p.by.reduce((n, x, j) => n + (j < i && j !== p.id ? x : 0), 0);
    delivery = {
      i,
      start: before / N,
      fraction: p.by[i] / N,
      units: N,
      ink: tones[i],
      live,
      u: live ? travel(i, p.id) : 0,
    };
  }
  paintGauge(m, dt, {
    total: p.total,
    direct: p.by[p.id],
    capacity: N,
    active: !state.paused && p.online && p.stage === "get" && (p.job !== -1 || p.links.some(Boolean)),
    settling: p.stage === "done" || p.stage === "verify",
    filling: p.stage === "get",
    paused: state.paused,
    delivery,
    phase: (motionTime() - flashes.get(m.id)) / flashDuration,
    all,
    dim: all && shown.length > 5,
    t,
    roomLight,
    assembly: progress(p),
  });
}
function drawScenes(dt) {
  roomLight = displayEngine.begin(graph, net.w, net.h);
  drawNetwork(t);
  meters.forEach((m) => {
    drawGauge(m, dt);
    const stage = m.out.dataset.stage;
    paintIconLight(roomLight, m.icon.firstElementChild, stage, { get: 0, build: 0, verify: 5, done: 6 }[stage], m.iconBox);
  });
  displayEngine.end(roomLight);
  roomLight = null;
}
let last = 0;
function frame(now) {
  const dt = Math.min(0.09, (now - last) / 1000);
  if (dt >= 0.015) {
    last = now;
    if (!state.paused && !reduced.matches) {
      t += dt;
      if (!complete(state) && Math.floor(t * 24) !== Math.floor((t - dt) * 24)) drawArt(t);
      drawScenes(dt);
    }
  }
  requestAnimationFrame(frame);
}
function changeView(next) {
  if (all === next) return;
  all = next;
  hover = focus = -1;
  drawMeters();
}
function start(paused = false) {
  state = fresh(nOnline() || defaultN);
  setPaused(paused);
  lastStep = motionTime();
  flashes.clear();
  pin = hover = focus = -1;
  $("#room h1").textContent = filename;
  $("#room h1").title = filename;
  drawMeters();
  $("#room h1").focus({ preventScroll: true });
  window.scrollTo(0, 0);
}
function resizeTeam(count) {
  if (count < 1 || count > limit || startedEnd()) return;
  {
    const prev = nOnline();
    for (let j = prev - 1; j >= count; j--) setMember(state, j, false);
    for (let j = prev; j < count; j++) setMember(state, j, true);
  }
  focus = hover = -1;
  drawMeters();
  say("В комнате " + nText(count));
  if ($("#config").contains(document.activeElement) && $("#config").getBoundingClientRect().bottom > innerHeight)
    $("#settings").scrollIntoView({ block: "end" });
}
function control(delta) {
  const count = nOnline() + delta;
  resizeTeam(count);
  if (count === 1 || count === limit) $(count === 1 ? "#add" : "#remove").focus({ preventScroll: true });
}
$("#jump").onclick = () => resizeTeam(nOnline() === limit ? defaultN : limit);
function changeTheme() {
  const dark = root.dataset.theme === "dark";
  $("#theme").innerHTML = icon(dark ? "sun" : "moon");
  $("#theme").title = dark ? "Светлая тема" : "Тёмная тема";
  $("#theme").setAttribute("aria-label", $("#theme").title);
}
$("#theme").onclick = () => {
  root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
  changeTheme();
  measure();
};
$("#info").onclick = () => $("#about").showModal();

$("#home").onclick = $("#back").onclick = returnToCover;

$("#mine").onclick = () => changeView(false);
$("#all").onclick = () => changeView(true);
$("#add").onclick = () => control(1);
$("#remove").onclick = () => control(-1);
$("#pause").onclick = () => {
  if (complete(state)) {
    start();
    return;
  }
  setPaused(!state.paused);
  update();
  drawScenes(0.1);
};
$("#reset").onclick = () => start(true);
$("#skip").onclick = () => {
  const hold = state.paused;
  state.paused = false;
  while (state.clients.some((p) => p.online && p.total < N - 10)) tick(state);
  state.paused = hold;
  lastStep = motionTime();
  update();
  drawScenes(0.2);
  if (hold) $("#pause").focus({ preventScroll: true });
};
function highlight() {
  inspect();
  drawScenes(0);
}
for (const [i, b] of personEls.entries()) {
  b.onpointerenter = (e) => {
    if (e.pointerType === "mouse") {
      hover = i;
      highlight();
    }
  };
  b.onpointerleave = () => {
    hover = -1;
    highlight();
  };
  b.onfocus = () => {
    if (b.matches(":focus-visible")) {
      focus = i;
      highlight();
    }
  };
  b.onblur = () => {
    focus = -1;
    highlight();
  };
  b.onclick = () => {
    pin = pin === i ? -1 : i;
    focus = hover = -1;
    highlight();
  };
}
document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.altKey || e.metaKey || $("dialog[open]")) return;
  if (e.target.matches("input")) return;
  if (e.key === "1" || e.key === "2") changeView(e.key === "1");
  if (e.key === "Escape") {
    focus = pin = hover = -1;
    highlight();
  }
});
document.addEventListener("click", (e) => {
  if (!e.target.closest("button,#settings") && pin >= 0) {
    pin = -1;
    highlight();
  }
});
$$(".close").forEach((b) => (b.onclick = () => b.closest("dialog").close()));
function showSettings() {
  foldPanel(false);
  goTo($("#settings"), $("#settingTitle"));
}
function foldPanel(isFolded) {
  $("#config").hidden = isFolded;
  $("#viewControls").hidden = isFolded;
  $("#fold").ariaExpanded = String(!isFolded);
  set($("#fold span"), isFolded ? "Развернуть" : "Свернуть");
}
function syncSettings(count, locked) {
  const p2p = sessionOptions.p2p,
    limit = sessionOptions.ceiling;
  const finished = state.clients.every((p) => !p.online || p.stage !== "get");
  const value = limit >= 25 ? "Без лимита" : speed(limit);
  set($("#capValue"), value);
  if (+$("#cap").value !== limit) $("#cap").value = String(limit);
  $("#cap").style.setProperty("--pos", ((limit - 1) / 24) * 100 + "%");
  $("#cap").setAttribute("aria-valuetext", value);
  $("#cap").disabled = finished;
  $("#relay").disabled = finished;
  $("#relay").setAttribute("aria-checked", String(p2p));
  set($("#relay span"), p2p ? "Включён" : "Выключен");
  set($("#teamHint"), locked ? "Состав зафиксирован до сброса" : "От 1 до 10 участников");
  set(
    $("#relayHint"),
    p2p ? (count > 1 ? "Блоки от участников и сервера" : "Для обмена нужен второй участник") : "Только с сервера",
  );
  set($("#quickCount"), nText(count));
}
let copyExpiry;
async function copySample() {
  const input = $("#invite");
  let copied = false;
  try {
    await navigator.clipboard.writeText(input.value);
    copied = true;
  } catch {
    input.focus();
    input.select();
    try {
      copied = document.execCommand("copy");
    } catch {}
  }
  const result = copied ? "Пример ссылки скопирован" : "Выделите ссылку и нажмите Ctrl+C";
  set($("#inviteHint"), result);
  $("#copyInvite").innerHTML = icon(copied ? "check" : "copy");
  $("#inviteHint").classList.add("noted");
  if (!copied) {
    input.focus();
    input.select();
  }
  clearTimeout(copyExpiry);
  copyExpiry = setTimeout(() => {
    $("#inviteHint").classList.remove("noted");
    $("#copyInvite").innerHTML = icon("copy");
    set($("#inviteHint"), "Пример без подключения к комнате");
  }, 3000);
}
function connectControls() {
  $("#relay").onclick = () => setP2P(!sessionOptions.p2p);
  $("#cap").oninput = (e) => {
    sessionOptions.ceiling = Number(e.target.value);
    update();
    drawScenes(0);
  };
  $("#invite").onclick = (e) => e.target.select();
  $("#copyInvite").onclick = copySample;
  $("#footCopy").onclick = () => {
    showSettings();
    copySample();
  };
  $$("[data-settings]").forEach((el) => (el.onclick = showSettings));
  $("#fold").onclick = () => foldPanel(!$("#config").hidden);
  $$(".up").forEach((b) => (b.onclick = () => goTo($("#app"), $("#room h1"))));
  $$("[data-dialog]").forEach((b) => (b.onclick = () => $("#" + b.dataset.dialog).showModal()));
  const colors = ["var(--ice)", "var(--coral)", "var(--gold)"];
  let threads = "";
  for (let j = 0; j < 3; j++) {
    for (let z = 0; z < 12; z++) {
      const points = [];
      for (let x = 0; x <= 310; x += 2) {
        const u = x / 310;
        const y = 25 + Math.sin(Math.PI * u) * (16 + z * 0.55) * Math.sin(11 * u + j * 1.63 + z * 0.081);
        points.push(x + "," + y.toFixed(2));
      }
      threads +=
        '<polyline fill="none" stroke="' +
        colors[j] +
        '" stroke-opacity=".42" stroke-width=".58" points="' +
        points.join(" ") +
        '"/>';
    }
  }
  $(".threads").innerHTML = threads;
}
let roomLight = null;
function goTo(el, focus) {
  if (focus) focus.focus({ preventScroll: true });
  el.scrollIntoView({ behavior: reduced.matches ? "instant" : "smooth", block: "start" });
}

function returnToCover() {
  location.assign("./");
}
window.addEventListener("displaychange", () => {
  if (net) {
    measure();
    drawArt(t);
    drawScenes(0);
  }
});
changeTheme();
tint();
connectControls();
displayEngine.start();
start();
new ResizeObserver(measure).observe(graph);
window.addEventListener("resize", measure);
reduced.addEventListener("change", () => {
  if (reduced.matches) for (const a of document.getAnimations()) if (a.effect?.target?.closest(".aura")) a.cancel();
  measure();
});
requestAnimationFrame(frame);
setInterval(() => {
  if (state.paused || complete(state)) return;
  tick(state);
  lastStep = motionTime();
  for (const p of state.clients) {
    if (p.stage === "verify" && !flashes.has(p.id)) {
      flashes.set(p.id, motionTime());
      const m = meters.find((m) => m.id === p.id);
      if (m) attachGlow(m);
    }
  }
  update();
  if (reduced.matches) drawScenes(0.1);
}, 100);
