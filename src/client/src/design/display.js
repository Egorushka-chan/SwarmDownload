const $ = (s) => document.querySelector(s),
  $$ = (s) => [...document.querySelectorAll(s)];
const set = (el, v) => {
  const a = String(v);
  if (el.textContent !== a) el.textContent = a;
};
let sceneRange = "sdr";
const wideScene = () => sceneRange === "display-p3";
const canvasOptions = () => ({
  colorSpace: matchMedia("(color-gamut: p3)").matches || wideScene() ? "display-p3" : "srgb",
});
function drawingContext(canvas) {
  let c;
  try {
    c = canvas.getContext("2d", canvasOptions());
  } catch {}
  return c || canvas.getContext("2d");
}
function vivid(c, ordinary, p3) {
  return wideScene() && c.getContextAttributes?.().colorSpace === "display-p3"
    ? "color(display-p3 " + p3 + ")"
    : ordinary;
}
const reduced = matchMedia("(prefers-reduced-motion: reduce)"),
  mobile = matchMedia("(max-width:760px)");
const tau = Math.PI * 2;
const mix = (a, b, u) => a + (b - a) * u;
function seed(n) {
  return () => (n = (n * 16807) % 2147483647) / 2147483647;
}
const cap = (n, lo, hi) => Math.max(lo, Math.min(hi, n));
// HDR edition. Geometry, timing, SDR output and session data are shared.
// Preferences are the user's intent, never a cached verdict about a monitor.
const displayPrefs = (() => {
  const key = "swarm_display_v1",
    local = location.protocol === "file:";
  const read = () =>
    local
      ? localStorage.getItem(key)
      : document.cookie
          .split("; ")
          .find((s) => s.startsWith(key + "="))
          ?.slice(key.length + 1);
  let value;
  try {
    value = read();
  } catch {}
  const pick = /^(auto|sdr|hdr)\.(\d{1,3})$/.exec(value || "");
  return {
    mode: pick?.[1] || "auto",
    level: pick ? Math.min(100, Math.max(10, Number(pick[2]))) : 65,
    saved: true,
    save() {
      const text = this.mode + "." + this.level;
      try {
        if (local) localStorage.setItem(key, text);
        else
          document.cookie =
            key +
            "=" +
            text +
            "; Path=/; Max-Age=31536000; SameSite=Lax" +
            (location.protocol === "https:" ? "; Secure" : "");
        this.saved = read() === text;
      } catch {
        this.saved = false;
      }
    },
  };
})();

// Each quad holds position, half-size, display-space RGB, coverage, peak
// channel value, radius of the luminous core and white component. The
// framebuffer receives premultiplied extended values, no whole-page exposure.
const lightShader = `
struct Pixel {
 @builtin(position) pos: vec4f,
 @location(0) uv: vec2f,
 @location(1) tint: vec4f,
 @location(2) shape: vec4f
}
@vertex fn vertex(@builtin(vertex_index) n:u32, @location(0) bounds:vec4f,
                  @location(1) tint:vec4f, @location(2) shape:vec4f) -> Pixel {
 let corner=vec2f(f32(n&1u),f32(n>>1u))*2.0-1.0;
 let point=bounds.xy+corner*bounds.zw;
 var result:Pixel;
 result.pos=vec4f(point*vec2f(2.,-2.)+vec2f(-1.,1.),0.,1.);
 result.uv=corner; result.tint=tint; result.shape=shape;
 return result;
}
@fragment fn fragment(p:Pixel)->@location(0) vec4f {
 if(p.shape.w>0.){
   let u=p.uv.x*.5+.5;
   let violet=vec3f(.70,.46,1.);
   let split=select(0.,smoothstep(p.shape.z-.023,p.shape.z+.023,u),p.shape.z<1.);
   let rgb=mix(p.tint.rgb,violet,split);
   let sweep=1.-smoothstep(.0,.26,abs(u-(p.shape.w-1.)*1.72));
   let power=p.tint.a*(.66+.34*sweep)*smoothstep(0.,.115,min(u,1.-u));
   let v=abs(p.uv.y);
   let border=pow(max(0.,1.-v*v),8.);
   let coverage=power*(.57*border+.43*pow(1.-v,2.));
   return vec4f(rgb*mix(1.,p.shape.x,border)*coverage,coverage);
 }
 let d=length(p.uv);
 if(d>=1.){discard;}
 let core=1.-smoothstep(p.shape.y*.46,p.shape.y,d);
 let mist=pow(1.-d,2.4);
 let a=p.tint.a*max(core,mist*.58);
 let color=mix(p.tint.rgb,vec3f(1.),core*p.shape.z);
 let gain=mix(1.,p.shape.x,max(core,.48*mist));
 return vec4f(color*gain*a,a);
}`;

// Channel coordinates are authored separately for the sRGB and Display P3 primaries.
// Brightness limits refer to numeric canvas values, not the physical panel in nits.
const lightColors = {
  srgb: [
    [0.38, 0.8, 1],
    [1, 0.39, 0.33],
    [1, 0.72, 0.28],
    [0.98, 1, 1],
    [0.39, 0.68, 1],
    [0.73, 0.54, 1],
    [0.4, 1, 0.91],
    [0.78, 0.57, 1],
    [0.37, 0.85, 1],
    [1, 0.54, 0.75],
    [0.69, 0.95, 0.43],
    [0.58, 0.55, 1],
    [1, 0.56, 0.31],
  ],
  "display-p3": [
    [0.24, 0.79, 1],
    [1, 0.29, 0.21],
    [1, 0.69, 0.14],
    [0.98, 1, 1],
    [0.25, 0.62, 1],
    [0.69, 0.42, 1],
    [0.29, 1, 0.87],
    [0.78, 0.47, 1],
    [0.22, 0.84, 1],
    [1, 0.43, 0.7],
    [0.62, 1, 0.29],
    [0.53, 0.44, 1],
    [1, 0.48, 0.18],
  ],
};
const personLight = (i) => (i < 3 ? i : i + 3);
const lightStyle = {
  node: [1.47, 0.26, 0.18],
  packet: [1.72, 0.24, 0.31],
  trail: [1.41, 0.4, 0.06],
  spark: [1.55, 0.39, 0.09],
  thread: [1.21, 0.53, 0.04],
  head: [1.58, 0.76, 0.93],
  grain: [1.68, 0.46, 0.16],
  rim: [1.34, 0.46, 0.08],
};

class LightSurface {
  constructor(device, context, canvas, space) {
    this.device = device;
    this.context = context;
    this.canvas = canvas;
    this.space = space;
    this.data = new Float32Array(4096 * 12);
    this.count = 0;
  }
  static async open(wide, onFault) {
    if (!navigator.gpu) throw Error("WebGPU недоступен");
    const adapter = await navigator.gpu.requestAdapter();
    if (!adapter) throw Error("Нет доступного адаптера WebGPU");
    const device = await adapter.requestDevice();
    const canvas = document.createElement("canvas");
    canvas.setAttribute("aria-hidden", "true");
    canvas.className = "luminous";
    const context = canvas.getContext("webgpu");
    if (!context?.getConfiguration) {
      device.destroy();
      throw Error("Браузер не подтверждает режим HDR");
    }
    try {
      let space = null;
      for (const candidate of wide ? ["display-p3", "srgb"] : ["srgb"]) {
        device.pushErrorScope("validation");
        let ok = false;
        try {
          context.configure({
            device,
            format: "rgba16float",
            alphaMode: "premultiplied",
            colorSpace: candidate,
            toneMapping: { mode: "extended" },
          });
          const conf = context.getConfiguration();
          ok =
            conf?.format === "rgba16float" &&
            conf?.toneMapping?.mode === "extended" &&
            conf?.colorSpace === candidate;
          if (ok) context.getCurrentTexture().createView();
        } catch {}
        const err = await device.popErrorScope();
        if (ok && !err) {
          space = candidate;
          break;
        }
      }
      if (!space) throw Error("Расширенный диапазон недоступен");
      const output = new LightSurface(device, context, canvas, space);
      const shader = device.createShaderModule({ code: lightShader });
      const blend = { srcFactor: "one", dstFactor: "one-minus-src-alpha", operation: "add" };
      output.pipeline = await device.createRenderPipelineAsync({
        layout: "auto",
        vertex: {
          module: shader,
          entryPoint: "vertex",
          buffers: [
            {
              arrayStride: 48,
              stepMode: "instance",
              attributes: [0, 1, 2].map((n) => ({ shaderLocation: n, offset: n * 16, format: "float32x4" })),
            },
          ],
        },
        fragment: {
          module: shader,
          entryPoint: "fragment",
          targets: [{ format: "rgba16float", blend: { color: blend, alpha: blend } }],
        },
        primitive: { topology: "triangle-strip" },
      });
      output.buffer = device.createBuffer({
        size: output.data.byteLength,
        usage: GPUBufferUsage.VERTEX | GPUBufferUsage.COPY_DST,
      });
      device.lost.then(() => {
        if (!output.closed) onFault(output);
      });
      device.addEventListener("uncapturederror", () => {
        if (!output.closed) onFault(output);
      });
      return output;
    } catch (e) {
      context.unconfigure();
      device.destroy();
      throw e;
    }
  }
  begin(root, w, h) {
    this.count = 0;
    this.width = w;
    this.height = h;
    const c = this.canvas;
    if (c.parentNode !== root) {
      if (root.id === "scene") root.insertBefore(c, $("#peaks"));
      else root.appendChild(c);
    }
    const ratio = Math.min(
      3,
      Math.max(c.className === "filament" ? 2 : 1, devicePixelRatio || 1),
      Math.sqrt(4e6 / (w * h)),
      this.device.limits.maxTextureDimension2D / Math.max(w, h),
    );
    const W = Math.max(1, Math.round(w * ratio)),
      H = Math.max(1, Math.round(h * ratio));
    if (c.width !== W) c.width = W;
    if (c.height !== H) c.height = H;
    this.colors = lightColors[this.space];
    this.strength = (displayPrefs.level / 100) * (document.documentElement.dataset.theme === "light" ? 0.68 : 1);
    this.isCover = root.id === "scene";
  }
  add(style, x, y, radius, ink, alpha, ry = radius, sweep = 0, split = 0) {
    if (alpha < 0.014 || radius <= 0 || ry <= 0 || this.count >= 4096 || !this.width || !this.height) return;
    if (this.isCover) {
      const u = x / this.width,
        v = y / this.height;
      alpha *= cap(Math.min(v, 1 - v) * 7, 0, 1) * (mobile.matches ? 1 : cap((u - 0.35) * 5, 0, 1));
    }
    if (alpha < 0.012) return;
    const [peak, core, white] = lightStyle[style];
    const rgb = this.colors[ink] || this.colors[0];
    const j = this.count++ * 12,
      d = this.data;
    d[j] = x / this.width;
    d[j + 1] = y / this.height;
    d[j + 2] = radius / this.width;
    d[j + 3] = ry / this.height;
    d[j + 4] = rgb[0];
    d[j + 5] = rgb[1];
    d[j + 6] = rgb[2];
    d[j + 7] = Math.min(1, alpha);
    d[j + 8] = 1 + (peak - 1) * this.strength;
    d[j + 9] = core;
    d[j + 10] = sweep ? split : white;
    d[j + 11] = sweep;
  }
  finish() {
    if (!this.width || !this.height) return;
    const dev = this.device,
      enc = dev.createCommandEncoder();
    const pass = enc.beginRenderPass({
      colorAttachments: [
        {
          view: this.context.getCurrentTexture().createView(),
          clearValue: { r: 0, g: 0, b: 0, a: 0 },
          loadOp: "clear",
          storeOp: "store",
        },
      ],
    });
    if (this.count) {
      dev.queue.writeBuffer(this.buffer, 0, this.data, 0, this.count * 12);
      pass.setPipeline(this.pipeline);
      pass.setVertexBuffer(0, this.buffer);
      pass.draw(4, this.count);
    }
    pass.end();
    dev.queue.submit([enc.finish()]);
  }
  close() {
    if (this.ribbon) {
      this.ribbon.canvas.remove();
      this.ribbon.context.unconfigure();
      this.ribbon.buffer.destroy();
    }
    this.closed = true;
    this.canvas.remove();
    this.context.unconfigure();
    this.buffer.destroy();
    this.device.destroy();
  }
}

function displayPolicy(prefs) {
  const hdr = matchMedia("(dynamic-range: high)"),
    p3 = matchMedia("(color-gamut: p3)");
  let output = null,
    revision = 0,
    status = "",
    pending = false;
  const top = $$("[data-display]"),
    dialog = $("#displayDialog");
  function refreshUI() {
    const active = !!output;
    const label = active ? "HDR · " + (output.space === "display-p3" ? "Display P3" : "sRGB") : "SDR · sRGB";
    const note = pending ? "Проверяем WebGPU…" : status;
    const selected = { auto: "Авто", sdr: "SDR", hdr: "HDR" }[prefs.mode];
    for (const b of top) {
      b.dataset.enabled = String(active);
      b.title = "Режим экрана · " + selected + " · " + label;
      b.ariaLabel = b.title;
    }
    for (const b of $$("[data-range]")) b.ariaPressed = String(b.dataset.range === prefs.mode);
    set($("#rangeNow"), pending ? "Проверка…" : label);
    set($("#rangeInfo"), note);
    set($("#footOutput"), pending ? "Проверка…" : label);
    $("#footOutput").title = note;
    $("#hdrLevel").value = String(prefs.level);
    set($("#levelValue"), prefs.level + "%");
    $("#saveWarning").hidden = prefs.saved;
    $("#rangeNow").classList.toggle("on", active);
    set(
      $("#capability"),
      (hdr.matches ? "Экран сообщает о поддержке HDR" : "Экран не сообщает о поддержке HDR") +
        " · " +
        (p3.matches ? "охват P3" : "охват sRGB"),
    );
  }

  function repaint() {
    window.dispatchEvent(new Event("displaychange"));
  }
  function recolor(space) {
    if (sceneRange === space) return;
    sceneRange = space;
    repaint();
  }
  function stop() {
    if (output) output.close();
    output = null;
    recolor("sdr");
  }
  function fault(layer) {
    if (output !== layer) return;
    ++revision;
    stop();
    pending = false;
    status = "Вывод WebGPU прерван. Включён SDR. Для повтора выберите режим ещё раз.";
    refreshUI();
  }
  async function apply() {
    const id = ++revision;
    pending = false;
    stop();
    if (prefs.mode === "sdr" || (prefs.mode === "auto" && !hdr.matches)) {
      status =
        prefs.mode === "sdr"
          ? "Выбран стандартный диапазон."
          : "Браузер не сообщает о поддержке HDR. В режиме «Авто» используется SDR.";
      refreshUI();
      return;
    }
    pending = true;
    refreshUI();
    try {
      const candidate = await LightSurface.open(p3.matches, fault);
      if (id !== revision) {
        candidate.close();
        return;
      }
      output = candidate;
      recolor(output.space);
      status = hdr.matches
        ? "Расширенный вывод WebGPU активен. Яркость зависит от экрана и настроек системы."
        : "HDR запрошен вручную. Браузер не подтверждает HDR экрана. Светлые участки могут ограничиваться уровнем SDR.";
      repaint();
    } catch (error) {
      if (id !== revision) return;
      stop();
      status =
        "Используется SDR. " +
        (error.name === "Error" ? error.message + "." : "Не удалось включить расширенный вывод WebGPU.");
    }
    pending = false;
    refreshUI();
  }
  function choose(mode) {
    prefs.mode = mode;
    prefs.save();
    apply();
  }
  function start() {
    for (const b of top) b.onclick = () => dialog.showModal();
    dialog.addEventListener("click", (e) => {
      const r = dialog.getBoundingClientRect();
      if (
        e.target === dialog &&
        (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom)
      )
        dialog.close();
    });
    for (const b of $$("[data-range]")) b.onclick = () => choose(b.dataset.range);
    $("#hdrLevel").oninput = (e) => {
      prefs.level = Number(e.target.value);
      refreshUI();
      if (output) {
        repaint();
      }
    };
    $("#hdrLevel").onchange = () => {
      prefs.save();
      refreshUI();
    };
    hdr.addEventListener("change", apply);
    p3.addEventListener("change", apply);
    window.addEventListener("pageshow", (e) => {
      if (e.persisted) apply();
    });
    apply();
  }
  return {
    start,
    begin(root, w, h) {
      if (!output) return null;
      try {
        output.begin(root, w, h);
        return output;
      } catch {
        fault(output);
        return null;
      }
    },
    wave(w, h) {
      if (!output) return null;
      try {
        if (!output.ribbon) {
          const { device, space, pipeline } = output;
          const c = document.createElement("canvas");
          c.className = "filament";
          c.setAttribute("aria-hidden", "true");
          const ctx = c.getContext("webgpu");
          ctx.configure({
            device,
            format: "rgba16float",
            alphaMode: "premultiplied",
            colorSpace: space,
            toneMapping: { mode: "extended" },
          });
          const layer = new LightSurface(device, ctx, c, space);
          layer.pipeline = pipeline;
          layer.buffer = device.createBuffer({
            size: layer.data.byteLength,
            usage: GPUBufferUsage.VERTEX | GPUBufferUsage.COPY_DST,
          });
          output.ribbon = layer;
          $("#art").after(c);
        }
        output.ribbon.begin($("#art").parentNode, w, h);
        return output.ribbon;
      } catch {
        fault(output);
        return null;
      }
    },
    end(surface) {
      if (surface && (surface === output || surface === output?.ribbon))
        try {
          surface.finish();
        } catch {
          fault(output);
        }
    },
  };
}

// One display policy per page. The React and demo entry points start it after mounting the controls.
let engine;
export const displayEngine = {
  start() {
    if (engine) return;
    engine = displayPolicy(displayPrefs);
    engine.start();
  },
  begin(root, w, h) {
    return engine?.begin(root, w, h);
  },
  wave(w, h) {
    return engine?.wave(w, h);
  },
  end(surface) {
    engine?.end(surface);
  },
};
export { sceneRange, wideScene, drawingContext, vivid, seed, cap, tau, mix, mobile, reduced, personLight };
