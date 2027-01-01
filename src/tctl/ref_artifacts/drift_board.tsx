/* Dogfood Artifact 1: engineering repo/branch drift and queue health board. */

type Json = string | number | boolean | null | Json[] | { [key: string]: Json };

type Envelope = {
  rev: number;
  schema_ver: number;
  data: { [key: string]: Json };
};

type BranchCard = {
  name: string;
  ahead: number;
  behind: number;
  status: string;
};

const AID = "drift_board";

const DEFAULT_DATA: { [key: string]: Json } = {
  train: "wip/train-acp-12h-poly",
  train_status: "green",
  rust_sha: "ffca282b2f9d",
  rust_sync: "synced",
  memory_headroom: 0.62,
  queue_depth: 3,
  filter: "",
  branches: [
    { name: "wip/qctl-WI-M4-REF_ARTIFACTS", ahead: 0, behind: 0, status: "active" },
    { name: "wip/train-acp-12h-poly", ahead: 2, behind: 0, status: "integrating" },
    { name: "wip/qctl-WI-M4-IOS_SQLITE_SDUI", ahead: 0, behind: 1, status: "landed" },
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
  if (document.getElementById("drift-style")) return;
  const style = document.createElement("style");
  style.id = "drift-style";
  style.textContent =
    "body{margin:0;background:#0b1018;color:#eef3fb;font:14px/1.4 -apple-system,sans-serif}" +
    ".board{padding:12px;display:flex;flex-direction:column;gap:10px}" +
    ".card{background:#151c28;border-radius:12px;padding:10px}" +
    ".row{display:flex;justify-content:space-between;gap:8px}" +
    ".bar{height:8px;background:#243044;border-radius:99px;overflow:hidden}" +
    ".fill{height:100%;background:#3dd68c}" +
    "input{width:100%;border:0;border-radius:10px;padding:8px;background:#1c2533;color:#eef3fb}" +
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

function branches(): BranchCard[] {
  const raw = envelope.data.branches;
  if (!Array.isArray(raw)) return [];
  const out: BranchCard[] = [];
  for (let i = 0; i < raw.length; i++) {
    const item = raw[i] as any;
    if (!item || typeof item !== "object") continue;
    out.push({
      name: String(item.name || ""),
      ahead: Number(item.ahead || 0),
      behind: Number(item.behind || 0),
      status: String(item.status || "unknown"),
    });
  }
  return out;
}

function filterFocused(): boolean {
  const active = document.activeElement;
  return !!(active && (active as HTMLElement).id === "branch-filter");
}

function paintBranchList(): void {
  const host = document.getElementById("branch-list");
  if (!host) return;
  const filter = String(envelope.data.filter || "");
  const visible = branches().filter(function (card) {
    return !filter || card.name.indexOf(filter) !== -1;
  });
  while (host.firstChild) host.removeChild(host.firstChild);
  for (let i = 0; i < visible.length; i++) {
    host.appendChild(renderNode(BranchCardView({ card: visible[i] })));
  }
}

function paintSummary(): void {
  const trainStatus = document.getElementById("train-status");
  const trainName = document.getElementById("train-name");
  const rustSync = document.getElementById("rust-sync");
  const rustSha = document.getElementById("rust-sha");
  const headroomLabel = document.getElementById("headroom-label");
  const headroomFill = document.getElementById("headroom-fill");
  const queueDepth = document.getElementById("queue-depth");
  const headroom = Number(envelope.data.memory_headroom || 0);
  const pct = Math.max(0, Math.min(100, Math.round(headroom * 100)));
  if (trainStatus) trainStatus.textContent = String(envelope.data.train_status || "unknown");
  if (trainName) trainName.textContent = String(envelope.data.train || "");
  if (rustSync) rustSync.textContent = String(envelope.data.rust_sync || "");
  if (rustSha) rustSha.textContent = String(envelope.data.rust_sha || "");
  if (headroomLabel) headroomLabel.textContent = pct + "%";
  if (headroomFill) (headroomFill as HTMLElement).style.width = pct + "%";
  if (queueDepth) queueDepth.textContent = "queue depth " + String(envelope.data.queue_depth || 0);
}

function postPatch(patch: { [key: string]: Json }, remount: boolean): Promise<void> {
  envelope.data = { ...envelope.data, ...patch };
  if (remount) {
    redraw();
  } else {
    paintSummary();
    paintBranchList();
  }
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
    if (res.status === 409) return loadState();
    if (!res.ok) return;
    return res.json().then(function (body) {
      applyEnvelope(body as Envelope);
      if (filterFocused()) {
        paintSummary();
        paintBranchList();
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
    if (filterFocused()) {
      paintSummary();
      paintBranchList();
    } else {
      redraw();
    }
  }
  return fetch("/v1/artifacts/" + encodeURIComponent(artifactId()) + "/state", {
    credentials: "include",
    headers: { Accept: "application/json" },
  }).then(function (res) {
    if (!res.ok) return;
    return res.json().then(function (body) {
      applyEnvelope(body as Envelope);
      if (filterFocused()) {
        paintSummary();
        paintBranchList();
      } else {
        redraw();
      }
    });
  }).catch(function () {});
}

function BranchCardView(props: { card: BranchCard }) {
  const card = props.card;
  return (
    <div className="card">
      <div className="row">
        <strong>{card.name}</strong>
        <span>{card.status}</span>
      </div>
      <div className="muted">
        ahead {card.ahead} / behind {card.behind}
      </div>
    </div>
  );
}

function Board(_props: any) {
  const filter = String(envelope.data.filter || "");
  const headroom = Number(envelope.data.memory_headroom || 0);
  const pct = Math.max(0, Math.min(100, Math.round(headroom * 100)));
  const visible = branches().filter(function (card) {
    return !filter || card.name.indexOf(filter) !== -1;
  });
  return (
    <div className="board">
      <div className="card">
        <div className="row">
          <strong>Train status</strong>
          <span id="train-status">{String(envelope.data.train_status || "unknown")}</span>
        </div>
        <div className="muted" id="train-name">{String(envelope.data.train || "")}</div>
      </div>
      <div className="card">
        <div className="row">
          <strong>Rust binary SHA sync</strong>
          <span id="rust-sync">{String(envelope.data.rust_sync || "")}</span>
        </div>
        <div className="muted" id="rust-sha">{String(envelope.data.rust_sha || "")}</div>
      </div>
      <div className="card">
        <div className="row">
          <strong>Memory headroom</strong>
          <span id="headroom-label">{pct}%</span>
        </div>
        <div className="bar">
          <div className="fill" id="headroom-fill" style={{ width: pct + "%" }} />
        </div>
        <div className="muted" id="queue-depth">queue depth {String(envelope.data.queue_depth || 0)}</div>
      </div>
      <div className="card">
        <div className="muted">Filter branches</div>
        <input
          id="branch-filter"
          value={filter}
          onInput={function (ev: Event) {
            const value = (ev.target as HTMLInputElement).value;
            postPatch({ filter: value }, false);
          }}
        />
      </div>
      <div id="branch-list">
        {visible.map(function (card) {
          return <BranchCardView card={card} />;
        })}
      </div>
    </div>
  );
}

function redraw(): void {
  ensureStyle();
  mount(<Board />);
}

function boot(): void {
  const injected = (window as any).__TCTL_STATE__;
  if (injected && typeof injected === "object") applyEnvelope(injected as Envelope);
  redraw();
  loadState();
  window.addEventListener("message", function (ev: MessageEvent) {
    const data = ev.data;
    if (data && data.type === "tctl_state" && data.envelope) {
      applyEnvelope(data.envelope as Envelope);
      if (filterFocused()) {
        paintSummary();
        paintBranchList();
      } else {
        redraw();
      }
    }
  });
}

boot();
