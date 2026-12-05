/*
 * TraceGuard telemetry SDK.
 *
 * Records HOW a session interacts (timings, pointer geometry, key classes),
 * never WHAT is typed: keystrokes are reduced to a class such as "char" or
 * "backspace" before they leave the page, and the server drops any field it
 * does not expect.
 */
(function () {
  const FLUSH_MS = 1000;
  const POINTER_SAMPLE_MS = 16;

  let sessionId = null;
  let authToken = null;
  let queue = [];
  let pointerBuf = [];
  let pointerStart = 0;
  let lastPointer = 0;
  const formStart = {};

  const now = () => Date.now();
  const push = (e) => { if (sessionId) queue.push({ ts: now(), ...e }); };

  function describe(el) {
    if (!el || !el.tagName) return null;
    return el.dataset?.tg || el.id || el.name || el.tagName.toLowerCase();
  }

  function keyClass(e) {
    const k = e.key || "";
    if (k.length === 1) return /\d/.test(k) ? "digit" : k === " " ? "space" : "char";
    if (k === "Backspace" || k === "Delete") return "delete";
    if (k === "Enter") return "enter";
    if (k === "Tab") return "tab";
    if (k.startsWith("Arrow")) return "arrow";
    if (["Shift", "Control", "Alt", "Meta", "CapsLock"].includes(k)) return "modifier";
    return "other";
  }

  function flushPointer() {
    if (pointerBuf.length > 1) push({ type: "pointer_path", points: pointerBuf, pointer_type: "mouse" });
    pointerBuf = [];
  }

  async function flush(keepalive = false) {
    flushPointer();
    if (!sessionId || queue.length === 0) return;
    const events = queue;
    queue = [];
    try {
      await fetch("/api/telemetry", {
        method: "POST",
        keepalive,
        headers: { "Content-Type": "application/json", "X-Session-Id": sessionId, "X-TG-Client": "sdk" },
        body: JSON.stringify({ events }),
      });
    } catch (_) {
      queue = events.concat(queue); // retry on the next flush
    }
  }

  function clientInfo() {
    const n = navigator;
    return {
      user_agent: n.userAgent,
      webdriver: n.webdriver === true,
      languages: n.languages || [],
      platform: n.platform,
      hardware_concurrency: n.hardwareConcurrency || null,
      device_memory: n.deviceMemory || null,
      max_touch_points: n.maxTouchPoints || 0,
      plugins: n.plugins ? n.plugins.length : 0,
      screen: [screen.width, screen.height],
      viewport: [innerWidth, innerHeight],
      outer: [outerWidth, outerHeight],
      dpr: devicePixelRatio,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      has_window_chrome: typeof window.chrome !== "undefined",
    };
  }

  // --- listeners -------------------------------------------------------
  document.addEventListener("pointermove", (e) => {
    const t = now();
    if (t - lastPointer < POINTER_SAMPLE_MS) return;
    if (pointerBuf.length === 0) pointerStart = t;
    lastPointer = t;
    pointerBuf.push([t - pointerStart, Math.round(e.clientX), Math.round(e.clientY)]);
    if (pointerBuf.length >= 200) flushPointer();
  }, { passive: true });

  document.addEventListener("click", (e) => {
    flushPointer(); // close the movement segment that led to this click
    const el = e.target.closest("button, a, input, select, label, [data-tg]") || e.target;
    const r = el.getBoundingClientRect();
    push({
      type: "click",
      x: Math.round(e.clientX), y: Math.round(e.clientY),
      target: describe(el),
      target_rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
      button: e.button, trusted: e.isTrusted, pointer_type: e.pointerType || null,
    });
  }, true);

  for (const phase of ["keydown", "keyup"]) {
    document.addEventListener(phase, (e) => {
      push({ type: "keystroke", phase: phase === "keydown" ? "down" : "up", key_class: keyClass(e),
             field: describe(e.target), trusted: e.isTrusted, repeat: e.repeat });
    }, true);
  }

  document.addEventListener("paste", (e) => {
    const len = (e.clipboardData?.getData("text") || "").length;
    push({ type: "paste", field: describe(e.target), length: len });
  }, true);

  document.addEventListener("focusin", (e) => {
    const form = e.target.form;
    if (form && !formStart[form.id]) formStart[form.id] = now();
    push({ type: "focus", field: describe(e.target) });
  });
  document.addEventListener("focusout", (e) => push({ type: "blur", field: describe(e.target) }));

  let lastScrollY = scrollY;
  document.addEventListener("scroll", () => {
    push({ type: "scroll", y: Math.round(scrollY), dy: Math.round(scrollY - lastScrollY) });
    lastScrollY = scrollY;
  }, { passive: true });

  document.addEventListener("submit", (e) => {
    const f = e.target;
    push({ type: "form_submit", form: f.id || null,
           fill_ms: formStart[f.id] ? now() - formStart[f.id] : null,
           fields: f.elements ? f.elements.length : null });
    delete formStart[f.id];
  }, true);

  document.addEventListener("visibilitychange", () => {
    push({ type: "visibility", state: document.visibilityState });
    if (document.visibilityState === "hidden") flush(true);
  });

  setInterval(flush, FLUSH_MS);

  // --- public API ------------------------------------------------------
  window.TG = {
    clientInfo,
    flush,
    setSession(id) { sessionId = id; },
    setToken(t) { authToken = t; },
    get sessionId() { return sessionId; },

    pageView(route, loadMs) {
      push({ type: "page_view", route, load_ms: loadMs,
             dom_nodes: document.getElementsByTagName("*").length,
             text_chars: (document.body.innerText || "").length });
    },

    /** fetch() that carries the session, SDK marker and auth headers. */
    async api(path, opts = {}) {
      const headers = { "Content-Type": "application/json", "X-TG-Client": "sdk", ...(opts.headers || {}) };
      if (sessionId) headers["X-Session-Id"] = sessionId;
      if (authToken) headers["Authorization"] = "Bearer " + authToken;
      const res = await fetch(path, { ...opts, headers });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.detail || res.statusText);
      return body;
    },
  };
})();
