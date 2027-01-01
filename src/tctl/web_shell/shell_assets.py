"""Self-contained HTML/CSS/JS for the iOS Safari 75/25 workspace shell."""
from __future__ import annotations

SHELL_ORIGIN = "http://localhost:8787"
STAGE_FRACTION = 0.75
CHROME_FRACTION = 0.25

SHELL_CSS = """\
:root {
  color-scheme: dark;
  --bg: #07090d;
  --panel: #121722;
  --panel-2: #1a2230;
  --text: #eef3fb;
  --muted: #93a0b5;
  --accent: #6cb6ff;
  --star: #f5c542;
  --ok: #3dd68c;
  --bad: #ff6b7a;
  --edge: env(safe-area-inset-bottom, 0px);
}
* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  height: 100%;
  background: var(--bg);
  color: var(--text);
  font: 15px/1.4 -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif;
}
body {
  min-height: 100dvh;
  padding: env(safe-area-inset-top, 0px) 12px calc(12px + var(--edge));
}
#login-panel, #workspace {
  max-width: 720px;
  margin: 0 auto;
}
#login-panel { padding: 28px 8px; }
#login-panel h1 { font-size: 22px; margin: 0 0 8px; }
#login-panel p { color: var(--muted); margin: 0 0 16px; }
#login-form {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
#login-form input, #steer-input, #ask-answer {
  width: 100%;
  border: 0;
  border-radius: 12px;
  padding: 12px 14px;
  background: var(--panel-2);
  color: var(--text);
}
button {
  border: 0;
  border-radius: 12px;
  padding: 10px 14px;
  background: var(--accent);
  color: #041018;
  font-weight: 650;
}
button.secondary { background: var(--panel-2); color: var(--text); }
button.danger { background: var(--bad); color: #21060a; }
#workspace {
  display: none;
  flex-direction: column;
  height: calc(100dvh - env(safe-area-inset-top, 0px) - var(--edge) - 12px);
}
#workspace.ready { display: flex; }
#switcher {
  display: flex;
  gap: 8px;
  align-items: center;
  padding: 8px 0;
  overflow-x: auto;
}
.chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: var(--panel);
  border-radius: 999px;
  padding: 6px 10px;
  white-space: nowrap;
}
.chip.active { outline: 2px solid var(--accent); }
.chip-label {
  background: transparent;
  color: var(--text);
  padding: 0 4px;
  font-weight: 600;
}
.star-toggle {
  background: transparent;
  color: var(--star);
  padding: 0 4px;
  font-size: 18px;
}
#artifact-stage {
  flex: 0 0 75%;
  height: 75%;
  min-height: 0;
  background: var(--panel);
  border-radius: 18px;
  overflow: hidden;
}
#artifact-stage iframe {
  width: 100%;
  height: 100%;
  border: 0;
  background: #0b1018;
}
#live-chrome {
  flex: 0 0 25%;
  height: 25%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 8px;
}
#sse-stream {
  flex: 1 1 auto;
  overflow: auto;
  background: var(--panel);
  border-radius: 14px;
  padding: 8px 10px;
  font: 12px/1.35 ui-monospace, SFMono-Regular, Menlo, monospace;
  color: #c9d6ea;
}
#ask-panel, #gate-panel, #steer-bar {
  background: var(--panel);
  border-radius: 14px;
  padding: 8px;
}
#ask-panel, #gate-panel { display: none; }
#ask-panel.open, #gate-panel.open { display: block; }
#gate-actions, #steer-bar, #ask-panel form {
  display: flex;
  gap: 8px;
  align-items: center;
}
#steer-bar input { flex: 1 1 auto; }
.muted { color: var(--muted); font-size: 12px; }
"""

SHELL_JS = """\
(function () {
  var ORIGIN = "http://localhost:8787";
  var state = {
    sessionId: "sess-mobile-1",
    runId: "run-mobile-1",
    artifacts: [
      { id: "drift_board", title: "Drift Board", starred: true },
      { id: "watchdog_matrix", title: "Watchdog Matrix", starred: false }
    ],
    selectedId: "drift_board",
    lastSeq: 0,
    sse: null
  };

  function $(id) { return document.getElementById(id); }

  function api(path, options) {
    var opts = options || {};
    opts.credentials = "include";
    opts.headers = opts.headers || {};
    if (opts.body && !opts.headers["Content-Type"]) {
      opts.headers["Content-Type"] = "application/json";
    }
    return fetch(ORIGIN.replace("http://localhost:8787", "") + path, opts);
  }

  function selected() {
    for (var i = 0; i < state.artifacts.length; i++) {
      if (state.artifacts[i].id === state.selectedId) return state.artifacts[i];
    }
    return state.artifacts[0];
  }

  function renderSwitcher() {
    var host = $("switcher");
    host.innerHTML = "";
    var sess = document.createElement("div");
    sess.className = "chip active";
    sess.id = "session-chip";
    sess.textContent = "Session " + state.sessionId;
    host.appendChild(sess);
    state.artifacts.forEach(function (art) {
      var chip = document.createElement("div");
      chip.className = "chip" + (art.id === state.selectedId ? " active" : "");
      chip.setAttribute("data-aid", art.id);
      var star = document.createElement("button");
      star.type = "button";
      star.className = "star-toggle";
      star.setAttribute("aria-label", "star toggle");
      star.textContent = art.starred ? "★" : "☆";
      star.addEventListener("click", function (ev) {
        ev.stopPropagation();
        art.starred = !art.starred;
        renderSwitcher();
        persistStar(art);
      });
      var label = document.createElement("button");
      label.type = "button";
      label.className = "chip-label";
      label.textContent = art.title;
      label.addEventListener("click", function () {
        state.selectedId = art.id;
        renderSwitcher();
        hydrateStage();
      });
      chip.appendChild(star);
      chip.appendChild(label);
      host.appendChild(chip);
    });
  }

  function persistStar(art) {
    api("/v1/actions", {
      method: "POST",
      body: JSON.stringify({
        type: "state_patch",
        action: "state_patch",
        aid: art.id,
        artifact_id: art.id,
        expect_rev: 0,
        schema_ver: 1,
        patch: { starred: art.starred },
        payload: { starred: art.starred }
      })
    }).catch(function () {});
  }

  function appendSse(line) {
    var box = $("sse-stream");
    var row = document.createElement("div");
    row.textContent = line;
    box.appendChild(row);
    box.scrollTop = box.scrollHeight;
  }

  function hydrateStage() {
    var art = selected();
    var frame = $("artifact-frame");
    api("/v1/artifacts/" + encodeURIComponent(art.id) + "/state")
      .then(function (res) { return res.json(); })
      .then(function (envelope) {
        return api("/v1/artifacts/" + encodeURIComponent(art.id) + "/dist")
          .then(function (res) { return res.text(); })
          .then(function (html) {
            var injected = html.replace(
              "<div id=\\"root\\"></div>",
              "<script>window.__TCTL_AID__=" + JSON.stringify(art.id) +
                ";window.__TCTL_STATE__=" + JSON.stringify(envelope) +
                ";</script><div id=\\"root\\"></div>"
            );
            frame.srcdoc = injected;
            appendSse("hydrated " + art.id + " rev " + (envelope.rev || 0));
          });
      })
      .catch(function () {
        frame.srcdoc = "<!DOCTYPE html><html><body><p>Waiting for artifact " +
          art.id + "</p></body></html>";
      });
  }

  function connectSse() {
    if (state.sse) {
      try { state.sse.close(); } catch (e) {}
    }
    var url = "/v1/runs/" + encodeURIComponent(state.runId) +
      "/events?after_seq=" + encodeURIComponent(String(state.lastSeq));
    var es = new EventSource(url);
    state.sse = es;
    es.onmessage = function (ev) {
      var payload = ev.data;
      try {
        var frame = JSON.parse(ev.data);
        if (frame.seq) state.lastSeq = frame.seq;
        payload = frame.kind + " #" + frame.seq + " " + JSON.stringify(frame.payload);
        if (frame.kind === "ask") openAsk(frame.payload || {});
        if (frame.kind === "gate") openGate(frame.payload || {});
      } catch (err) {}
      appendSse(payload);
    };
    es.onerror = function () {
      appendSse("sse reconnecting");
    };
  }

  function openAsk(payload) {
    $("ask-panel").className = "open";
    $("ask-prompt").textContent = payload.prompt || "tctl ask";
  }

  function openGate(payload) {
    $("gate-panel").className = "open";
    $("gate-detail").textContent = payload.detail || "Human Gate";
  }

  function postAction(body) {
    return api("/v1/actions", { method: "POST", body: JSON.stringify(body) });
  }

  function bootWorkspace() {
    $("login-panel").style.display = "none";
    $("workspace").className = "ready";
    renderSwitcher();
    hydrateStage();
    connectSse();
    appendSse("workspace ready");
  }

  $("login-form").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var token = $("token-input").value;
    var artifactId = selected().id;
    api("/v1/auth/cookie", {
      method: "POST",
      body: JSON.stringify({ token: token, artifact_id: artifactId })
    }).then(function (res) {
      if (!res.ok) throw new Error("login failed");
      $("token-input").value = "";
      bootWorkspace();
    }).catch(function () {
      $("login-error").textContent = "Cookie exchange failed";
    });
  });

  $("ask-form").addEventListener("submit", function (ev) {
    ev.preventDefault();
    postAction({
      type: "ask",
      action: "ask",
      prompt: $("ask-answer").value,
      artifact_id: selected().id
    }).then(function () {
      $("ask-panel").className = "";
      $("ask-answer").value = "";
      appendSse("tctl ask submitted");
    });
  });

  $("approve-once").addEventListener("click", function () {
    postAction({
      type: "gate",
      action: "approve_once",
      decision: "approve_once",
      artifact_id: selected().id
    }).then(function () {
      $("gate-panel").className = "";
      appendSse("Human Gate: Approve Once");
    });
  });

  $("reject-gate").addEventListener("click", function () {
    postAction({
      type: "gate",
      action: "reject",
      decision: "reject",
      artifact_id: selected().id
    }).then(function () {
      $("gate-panel").className = "";
      appendSse("Human Gate: Reject");
    });
  });

  $("steer-bar").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var text = $("steer-input").value.trim();
    if (!text) return;
    postAction({
      type: "steer",
      action: "steer",
      prompt: text,
      artifact_id: selected().id
    }).then(function () {
      appendSse("steer: " + text);
      $("steer-input").value = "";
    });
  });
})();
"""


def render_shell(*, origin: str = SHELL_ORIGIN) -> str:
    """Return the complete Home-Screen web app document."""
    origin_js = SHELL_JS.replace("http://localhost:8787", origin)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"/>
  <meta name="apple-mobile-web-app-capable" content="yes"/>
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent"/>
  <meta name="apple-mobile-web-app-title" content="tctl"/>
  <meta name="format-detection" content="telephone=no"/>
  <title>tctl workspace</title>
  <style>
{SHELL_CSS}
  </style>
</head>
<body>
  <section id="login-panel">
    <h1>tctl</h1>
    <p>Paste a one-time token. The server sets an HttpOnly cookie; the shell never reads cookies from script.</p>
    <form id="login-form">
      <input id="token-input" name="token" type="password" autocomplete="one-time-code" placeholder="artifact token" required/>
      <button type="submit">Unlock workspace</button>
      <div id="login-error" class="muted"></div>
    </form>
  </section>
  <section id="workspace" data-stage="75" data-chrome="25">
    <nav id="switcher" aria-label="Session/Artifact switcher"></nav>
    <div id="artifact-stage" data-fraction="0.75">
      <iframe id="artifact-frame" title="Artifact stage" sandbox="allow-scripts"></iframe>
    </div>
    <div id="live-chrome" data-fraction="0.25">
      <div id="sse-stream" aria-live="polite"></div>
      <div id="ask-panel">
        <div class="muted">tctl ask</div>
        <p id="ask-prompt">The run needs a short operator answer.</p>
        <form id="ask-form">
          <input id="ask-answer" name="answer" placeholder="Your answer"/>
          <button type="submit">Submit</button>
        </form>
      </div>
      <div id="gate-panel">
        <div class="muted">Human Gate</div>
        <p id="gate-detail">Approve this side-effecting step once, or reject it.</p>
        <div id="gate-actions">
          <button type="button" id="approve-once">Approve Once</button>
          <button type="button" class="danger" id="reject-gate">Reject</button>
        </div>
      </div>
      <form id="steer-bar">
        <input id="steer-input" name="steer" placeholder="Live steer"/>
        <button type="submit">Send</button>
      </form>
    </div>
  </section>
  <script>
{origin_js}
  </script>
</body>
</html>
"""
