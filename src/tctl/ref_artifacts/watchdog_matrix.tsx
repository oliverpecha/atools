/* Dogfood Artifact 2: live watchdog comparison matrix with CAS persistence. */

type Json = string | number | boolean | null | Json[] | { [key: string]: Json };

type Envelope = {
  rev: number;
  schema_ver: number;
  data: { [key: string]: Json };
};

type MatrixRow = {
  label: string;
  left: string;
  right: string;
};

const AID = "watchdog_matrix";

const DEFAULT_DATA: { [key: string]: Json } = {
  cpu_threshold: 80,
  mem_threshold: 75,
  latency_threshold: 20,
  watchdog_armed: true,
  compare_live: true,
  rows: [
    { label: "cpu", left: "41%", right: "38%" },
    { label: "memory", left: "62%", right: "60%" },
    { label: "p95 ms", left: "12", right: "11" },
  ],
};

const envelope: Envelope = {
  rev: 0,
  schema_ver: 1,
  data: { ...DEFAULT_DATA },
};

function childList(node: any): any[] {
  if (!node) return [];
  if (Array.isArray(node.children) && node.children.length) return node.children;
  const kids = node.props && node.props.children;
  if (kids == null) return [];
  return Array.isArray(kids) ? kids : [kids];
}

function flatten(nodes: any[]): any[] {
  const out: any[] = [];
  for (let i = 0; i < nodes.length; i++) {
    const item = nodes[i];
    if (item == null || item === false) continue;
    if (Array.isArray(item)) {
      const nested = flatten(item);
      for (let j = 0; j < nested.length; j++) out.push(nested[j]);
    } else {
      out.push(item);
    }
  }
  return out;
}

function renderNode(node: any): Node {
  if (node == null || node === false) return document.createTextNode("");
  if (typeof node === "string" || typeof node === "number") {
    return document.createTextNode(String(node));
  }
  if (node.type === "Fragment" || node.type === React.Fragment) {
    const frag = document.createDocumentFragment();
    const kids = flatten(childList(node));
    for (let i = 0; i < kids.length; i++) frag.appendChild(renderNode(kids[i]));
    return frag;
  }
  if (typeof node.type === "function") {
    const props = { ...(node.props || {}), children: childList(node) };
    return renderNode(node.type(props));
  }
  const el = document.createElement(String(node.type));
  const props = node.props || {};
  const keys = Object.keys(props);
  for (let i = 0; i < keys.length; i++) {
    const key = keys[i];
    if (key === "children") continue;
    const value = props[key];
    if (key === "className") {
      el.setAttribute("class", String(value));
    } else if (key === "value") {
      (el as HTMLInputElement).value = String(value);
      el.setAttribute("value", String(value));
    } else if (key === "checked") {
      (el as HTMLInputElement).checked = Boolean(value);
    } else if (key.indexOf("on") === 0 && typeof value === "function") {
      el.addEventListener(key.slice(2).toLowerCase(), value as EventListener);
    } else if (key === "style" && value && typeof value === "object") {
      const style = value as { [k: string]: string };
      const sk = Object.keys(style);
      for (let s = 0; s < sk.length; s++) {
        (el as HTMLElement).style.setProperty(sk[s], String(style[sk[s]]));
      }
    } else if (value === true) {
      el.setAttribute(key, "");
    } else if (value !== false && value != null) {
      el.setAttribute(key, String(value));
    }
  }
  const kids = flatten(childList(node));
  for (let i = 0; i < kids.length; i++) el.appendChild(renderNode(kids[i]));
  return el;
}

function captureFocus(): { id: string; start: number | null; end: number | null } | null {
  const active = document.activeElement as HTMLInputElement | null;
  if (!active || !active.id) return null;
  let start: number | null = null;
  let end: number | null = null;
  try {
    start = active.selectionStart;
    end = active.selectionEnd;
  } catch (err) {
    start = null;
    end = null;
  }
  return { id: active.id, start: start, end: end };
}

function restoreFocus(saved: { id: string; start: number | null; end: number | null } | null): void {
  if (!saved) return;
  const el = document.getElementById(saved.id) as HTMLInputElement | null;
  if (!el) return;
  el.focus();
  if (saved.start != null && typeof el.setSelectionRange === "function") {
    try {
      el.setSelectionRange(saved.start, saved.end == null ? saved.start : saved.end);
    } catch (err) {
      /* range inputs reject selection restore */
    }
  }
}

function mount(view: any): void {
  const root = document.getElementById("root") || document.body;
  const saved = captureFocus();
  while (root.firstChild) root.removeChild(root.firstChild);
  root.appendChild(renderNode(view));
  restoreFocus(saved);
}

function ensureStyle(): void {
  if (document.getElementById("watch-style")) return;
  const style = document.createElement("style");
  style.id = "watch-style";
  style.textContent =
    "body{margin:0;background:#0b1018;color:#eef3fb;font:14px/1.4 -apple-system,sans-serif}" +
    ".matrix{padding:12px;display:flex;flex-direction:column;gap:10px}" +
    ".card{background:#151c28;border-radius:12px;padding:10px}" +
    ".row{display:flex;justify-content:space-between;gap:8px;align-items:center}" +
    "input[type=range]{width:100%}" +
    ".muted{color:#93a0b5;font-size:12px}";
  document.head.appendChild(style);
}

function artifactId(): string {
  const injected = (window as any).__TCTL_AID__;
  return typeof injected === "string" && injected ? injected : AID;
}

function applyEnvelope(next: Envelope): void {
  envelope.rev = Number(next.rev || 0);
  envelope.schema_ver = Number(next.schema_ver || 1);
  envelope.data = { ...DEFAULT_DATA, ...(next.data || {}) };
}

function rows(): MatrixRow[] {
  const raw = envelope.data.rows;
  if (!Array.isArray(raw)) return [];
  const out: MatrixRow[] = [];
  for (let i = 0; i < raw.length; i++) {
    const item = raw[i] as any;
    if (!item || typeof item !== "object") continue;
    out.push({
      label: String(item.label || ""),
      left: String(item.left || ""),
      right: String(item.right || ""),
    });
  }
  return out;
}

function controlFocused(): boolean {
  const active = document.activeElement as HTMLElement | null;
  if (!active || !active.id) return false;
  return (
    active.id === "cpu_threshold" ||
    active.id === "mem_threshold" ||
    active.id === "latency_threshold" ||
    active.id === "watchdog_armed" ||
    active.id === "compare_live"
  );
}

function paintControls(): void {
  const cpu = document.getElementById("cpu_threshold") as HTMLInputElement | null;
  const mem = document.getElementById("mem_threshold") as HTMLInputElement | null;
  const lat = document.getElementById("latency_threshold") as HTMLInputElement | null;
  const cpuVal = document.getElementById("cpu_threshold-value");
  const memVal = document.getElementById("mem_threshold-value");
  const latVal = document.getElementById("latency_threshold-value");
  const armed = document.getElementById("watchdog_armed") as HTMLInputElement | null;
  const live = document.getElementById("compare_live") as HTMLInputElement | null;
  const armedLabel = document.getElementById("watchdog-armed-label");
  if (cpu && document.activeElement !== cpu) cpu.value = String(envelope.data.cpu_threshold || 0);
  if (mem && document.activeElement !== mem) mem.value = String(envelope.data.mem_threshold || 0);
  if (lat && document.activeElement !== lat) lat.value = String(envelope.data.latency_threshold || 0);
  if (cpuVal) cpuVal.textContent = String(envelope.data.cpu_threshold || 0);
  if (memVal) memVal.textContent = String(envelope.data.mem_threshold || 0);
  if (latVal) latVal.textContent = String(envelope.data.latency_threshold || 0);
  if (armed && document.activeElement !== armed) armed.checked = Boolean(envelope.data.watchdog_armed);
  if (live && document.activeElement !== live) live.checked = Boolean(envelope.data.compare_live);
  if (armedLabel) armedLabel.textContent = envelope.data.watchdog_armed ? "armed" : "paused";
  const host = document.getElementById("matrix-rows");
  if (host) {
    while (host.firstChild) host.removeChild(host.firstChild);
    const list = rows();
    for (let i = 0; i < list.length; i++) {
      const row = list[i];
      host.appendChild(
        renderNode(
          <div className="row">
            <span>{row.label}</span>
            <span>{row.left}</span>
            <span>{row.right}</span>
          </div>
        )
      );
    }
  }
}

function persistPatch(patch: { [key: string]: Json }, remount: boolean): Promise<void> {
  const t0 = Date.now();
  envelope.data = { ...envelope.data, ...patch };
  if (remount) {
    redraw();
  } else {
    paintControls();
  }
  const elapsed = Date.now() - t0;
  const stamp = document.getElementById("persist-ms");
  if (stamp) stamp.textContent = "local persist " + elapsed + "ms";
  return fetch("/v1/actions", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({
      type: "state_patch",
      action: "state_patch",
      aid: artifactId(),
      artifact_id: artifactId(),
      expect_rev: envelope.rev,
      schema_ver: envelope.schema_ver,
      patch: patch,
      payload: patch,
    }),
  }).then(function (res) {
    if (res.status === 409) {
      return hotReload();
    }
    if (!res.ok) return;
    return res.json().then(function (body) {
      applyEnvelope(body as Envelope);
      if (controlFocused()) {
        paintControls();
      } else {
        redraw();
      }
    });
  }).catch(function () {});
}

function hotReload(): Promise<void> {
  return fetch("/v1/artifacts/" + encodeURIComponent(artifactId()) + "/state", {
    credentials: "include",
    headers: { Accept: "application/json" },
  }).then(function (res) {
    if (!res.ok) return;
    return res.json().then(function (body) {
      applyEnvelope(body as Envelope);
      if (controlFocused()) {
        paintControls();
      } else {
        redraw();
      }
    });
  }).catch(function () {});
}

function loadState(): Promise<void> {
  const injected = (window as any).__TCTL_STATE__;
  if (injected && typeof injected === "object") {
    applyEnvelope(injected as Envelope);
    (window as any).__TCTL_STATE__ = null;
    if (controlFocused()) {
      paintControls();
    } else {
      redraw();
    }
  }
  return hotReload();
}

function SliderRow(props: { name: string; field: string; max: number }) {
  const value = Number(envelope.data[props.field] || 0);
  return (
    <div className="card">
      <div className="row">
        <strong>{props.name}</strong>
        <span id={props.field + "-value"}>{value}</span>
      </div>
      <input
        id={props.field}
        type="range"
        min="1"
        max={String(props.max)}
        value={String(value)}
        onInput={function (ev: Event) {
          const next = Number((ev.target as HTMLInputElement).value);
          const patch: { [key: string]: Json } = {};
          patch[props.field] = next;
          persistPatch(patch, false);
        }}
      />
    </div>
  );
}

function Matrix(_props: any) {
  const armed = Boolean(envelope.data.watchdog_armed);
  const live = Boolean(envelope.data.compare_live);
  return (
    <div className="matrix">
      <div className="card">
        <div className="row">
          <strong>Watchdog</strong>
          <span id="watchdog-armed-label">{armed ? "armed" : "paused"}</span>
        </div>
        <div className="muted">RFC-7396 state_patch, zero-token envelope refresh</div>
        <div className="muted" id="persist-ms">local persist 0ms</div>
      </div>
      <SliderRow name="CPU threshold" field="cpu_threshold" max={100} />
      <SliderRow name="Memory threshold" field="mem_threshold" max={100} />
      <SliderRow name="Latency threshold ms" field="latency_threshold" max={50} />
      <div className="card">
        <label className="row">
          <span>Watchdog armed</span>
          <input
            id="watchdog_armed"
            type="checkbox"
            checked={armed}
            onChange={function (ev: Event) {
              persistPatch({ watchdog_armed: (ev.target as HTMLInputElement).checked }, false);
            }}
          />
        </label>
      </div>
      <div className="card">
        <label className="row">
          <span>Compare live</span>
          <input
            id="compare_live"
            type="checkbox"
            checked={live}
            onChange={function (ev: Event) {
              persistPatch({ compare_live: (ev.target as HTMLInputElement).checked }, false);
            }}
          />
        </label>
      </div>
      <div className="card">
        <strong>Comparison matrix</strong>
        <div id="matrix-rows">
          {rows().map(function (row) {
            return (
              <div className="row">
                <span>{row.label}</span>
                <span>{row.left}</span>
                <span>{row.right}</span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

function redraw(): void {
  ensureStyle();
  mount(<Matrix />);
}

function boot(): void {
  const injected = (window as any).__TCTL_STATE__;
  if (injected && typeof injected === "object") applyEnvelope(injected as Envelope);
  redraw();
  loadState();
  window.addEventListener("message", function (ev: MessageEvent) {
    const data = ev.data;
    if (data && data.conflict === 409) {
      hotReload();
      return;
    }
    if (data && data.type === "tctl_state" && data.envelope) {
      applyEnvelope(data.envelope as Envelope);
      if (controlFocused()) {
        paintControls();
      } else {
        redraw();
      }
    }
  });
}

boot();
