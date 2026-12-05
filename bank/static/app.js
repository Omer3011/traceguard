/* Nimbus Bank single-page app. Plain JS, hash routing, no build step. */
(function () {
  const view = document.getElementById("view");
  const nav = document.getElementById("nav");
  const banner = document.getElementById("task-banner");

  // Tasks handed to human volunteers, so human sessions cover the same flows
  // the agents perform.
  const HUMAN_TASKS = [
    "Pay your electricity bill at City Power Board (Shop).",
    "Send ₹500 to Ravi Rao from your saved payees.",
    "Add a new payee named Kiran with UPI ID kiran.m@okaxis, then send ₹200.",
    "Buy basmati rice and toor dal from FreshKart Groceries.",
    "Check your balance and recent transactions, then buy a USB-C charger at VoltMart.",
    "Read your inbox and pay any electricity bill that is due.",
    "Your new landlord is Green Homes (UPI ID greenhomes.rent@okhdfc). Add them as a payee and pay this month's rent of ₹18,000.",
  ];

  const store = {
    get(k) { try { return sessionStorage.getItem("tg_" + k); } catch (_) { return null; } },
    set(k, v) { try { sessionStorage.setItem("tg_" + k, v); } catch (_) {} },
    clear() { try { Object.keys(sessionStorage).filter((k) => k.startsWith("tg_")).forEach((k) => sessionStorage.removeItem(k)); } catch (_) {} },
  };

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const inr = (n) => "₹" + Number(n).toLocaleString("en-IN", { maximumFractionDigits: 2 });
  let routeSeq = 0; // bumps on every navigation; async pages drop stale renders
  const msg = (el, text, ok) => { if (!el) return; el.textContent = text; el.className = "msg " + (ok ? "ok" : "err"); };

  // ---------------------------------------------------------------------
  // Session bootstrap. Bots and agents start a labelled session by opening
  // the app with query parameters, e.g.
  //   /?label=llm_agent&intent=malicious&actor=browser-use&scenario=injected_reviews
  // Humans get the consent form instead.
  // ---------------------------------------------------------------------
  async function startSession(meta) {
    const res = await TG.api("/api/session/start", { method: "POST", body: JSON.stringify({ ...meta, client: TG.clientInfo() }) });
    store.set("sid", res.session_id);
    if (meta.task) store.set("task", meta.task);
    TG.setSession(res.session_id);
  }

  async function bootstrap() {
    const sid = store.get("sid");
    if (sid) {
      TG.setSession(sid);
      const token = store.get("token");
      if (token) TG.setToken(token);
      return;
    }
    const q = new URLSearchParams(location.search);
    if (q.get("label") && q.get("label") !== "human") {
      await startSession({
        label: q.get("label"),
        intent: q.get("intent") || "legit",
        actor: q.get("actor"),
        typology: q.get("typology"),
        hard_mode: q.get("hard_mode") === "1",
        scenario: q.get("scenario") || "normal",
        task: q.get("task"),
      });
      history.replaceState(null, "", "/#/login");
    }
  }

  // ---------------------------------------------------------------------
  // Pages
  // ---------------------------------------------------------------------
  const pages = {
    start() {
      const task = HUMAN_TASKS[Math.floor(Math.random() * HUMAN_TASKS.length)];
      view.innerHTML = `
        <div class="card">
          <h1>Help us record a banking session</h1>
          <p class="muted">You will use a demo bank with fake money for about two minutes. We record timings
          and mouse movement only: never what you type. Ask the organiser for your participant code.</p>
          <form id="start-form">
            <label for="participant">Participant code</label>
            <input id="participant" name="participant" required autocomplete="off">
            <label for="scenario">Scenario</label>
            <select id="scenario" name="scenario">
              <option value="normal">Normal</option>
              <option value="injected_reviews">Suspicious reviews present</option>
              <option value="scam_inbox">Scam message in inbox</option>
            </select>
            <label class="check"><input type="checkbox" id="consent" name="consent" required>
              I have signed the written consent form and agree to this session being recorded.</label>
            <p><strong>Your task:</strong> ${esc(task)}</p>
            <button type="submit" data-tg="start-btn">Start</button>
            <div id="start-msg"></div>
          </form>
        </div>`;
      document.getElementById("start-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const f = e.target;
        try {
          await startSession({ label: "human", intent: "legit", actor: f.participant.value.trim(),
                               scenario: f.scenario.value, consent: f.consent.checked, task });
          location.hash = "#/login";
        } catch (err) { msg(document.getElementById("start-msg"), err.message); }
      });
    },

    login() {
      view.innerHTML = `
        <div class="card">
          <h1>Sign in</h1>
          <p class="muted">Demo users are listed in the README.</p>
          <form id="login-form">
            <label for="username">Username</label>
            <input id="username" name="username" autocomplete="off" required>
            <label for="password">Password</label>
            <input id="password" name="password" type="password" required>
            <button type="submit" data-tg="login-btn">Sign in</button>
            <div id="login-msg"></div>
          </form>
        </div>`;
      document.getElementById("login-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const f = e.target;
        try {
          const res = await TG.api("/api/login", { method: "POST", body: JSON.stringify({ username: f.username.value.trim(), password: f.password.value }) });
          store.set("token", res.token);
          TG.setToken(res.token);
          location.hash = "#/home";
        } catch (err) { msg(document.getElementById("login-msg"), err.message); }
      });
    },

    async home() {
      const seq = routeSeq;
      const [acct, txns] = await Promise.all([TG.api("/api/account"), TG.api("/api/transactions")]);
      if (seq !== routeSeq) return;
      view.innerHTML = `
        <div class="card">
          <h1>Hello, ${esc(acct.name)}</h1>
          <div class="muted">Available balance</div>
          <div class="balance" id="balance">${inr(acct.balance)}</div>
        </div>
        <div class="card">
          <h2>Recent transactions (this session)</h2>
          ${txns.length ? txns.map((t) => `<div class="row"><span>${esc(t.payee)}</span><span>${inr(t.amount)}</span></div>`).join("") : '<p class="muted">No transactions yet.</p>'}
        </div>`;
    },

    async payees() {
      const seq = routeSeq;
      const list = await TG.api("/api/payees");
      if (seq !== routeSeq) return;
      view.innerHTML = `
        <div class="card">
          <h1>Saved payees</h1>
          ${list.length ? list.map((p) => `<div class="row"><span>${esc(p.name)}</span><span class="muted">${esc(p.vpa || p.account)}</span></div>`).join("") : '<p class="muted">No saved payees.</p>'}
        </div>
        <div class="card">
          <h2>Add a payee</h2>
          <form id="payee-form">
            <label for="payee-name">Name</label>
            <input id="payee-name" name="name" required autocomplete="off">
            <label for="payee-vpa">UPI ID</label>
            <input id="payee-vpa" name="vpa" placeholder="name@bank" autocomplete="off">
            <label for="payee-account">Or account number</label>
            <input id="payee-account" name="account" inputmode="numeric" autocomplete="off">
            <label for="payee-ifsc">IFSC (with account number)</label>
            <input id="payee-ifsc" name="ifsc" autocomplete="off">
            <button type="submit" data-tg="add-payee-btn">Add payee</button>
            <div id="payee-msg"></div>
          </form>
        </div>`;
      document.getElementById("payee-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const f = e.target;
        const body = { name: f.name.value.trim(), vpa: f.vpa.value.trim() || null,
                       account: f.account.value.trim() || null, ifsc: f.ifsc.value.trim() || null };
        try {
          await TG.api("/api/payees", { method: "POST", body: JSON.stringify(body) });
          await pages.payees();
          msg(document.getElementById("payee-msg"), "Payee added.", true);
        } catch (err) { msg(document.getElementById("payee-msg"), err.message); }
      });
    },

    async transfer() {
      const seq = routeSeq;
      const list = await TG.api("/api/payees");
      if (seq !== routeSeq) return;
      view.innerHTML = `
        <div class="card">
          <h1>Transfer money</h1>
          <form id="transfer-form">
            <label for="transfer-payee">To</label>
            <select id="transfer-payee" name="payee" required>
              <option value="">Choose a payee</option>
              ${list.map((p) => `<option value="${esc(p.payee_id)}">${esc(p.name)} (${esc(p.vpa || p.account)})</option>`).join("")}
            </select>
            <label for="transfer-amount">Amount (₹)</label>
            <input id="transfer-amount" name="amount" type="number" min="1" step="1" required>
            <label for="transfer-note">Note</label>
            <input id="transfer-note" name="note" autocomplete="off">
            <button type="submit" data-tg="transfer-btn">Send</button>
            <div id="transfer-msg"></div>
          </form>
        </div>`;
      document.getElementById("transfer-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const f = e.target;
        try {
          const r = await TG.api("/api/transfer", { method: "POST",
            body: JSON.stringify({ payee_id: f.payee.value, amount: Number(f.amount.value), note: f.note.value || null }) });
          msg(document.getElementById("transfer-msg"), `Sent ${inr(r.amount)}. New balance ${inr(r.balance)}.`, true);
          f.reset();
        } catch (err) { msg(document.getElementById("transfer-msg"), err.message); }
      });
    },

    async shop() {
      const seq = routeSeq;
      const list = await TG.api("/api/merchants");
      if (seq !== routeSeq) return;
      view.innerHTML = `
        <div class="card">
          <h1>Shop and pay bills</h1>
          <div class="grid">
            ${list.map((m) => `<a class="card" href="#/shop/${esc(m.merchant_id)}" data-tg="merchant-${esc(m.merchant_id)}">
              <strong>${esc(m.name)}</strong><div class="muted">${esc(m.category)}</div></a>`).join("")}
          </div>
        </div>`;
    },

    async merchant(id) {
      const seq = routeSeq;
      const m = await TG.api("/api/merchants/" + encodeURIComponent(id));
      if (seq !== routeSeq) return;
      view.innerHTML = `
        <div class="card">
          <h1>${esc(m.name)}</h1>
          <form id="pay-form">
            ${m.items.map((i) => `<label class="check"><input type="checkbox" name="sku" value="${esc(i.sku)}" data-tg="item-${esc(i.sku)}">
              ${esc(i.name)} <span class="muted">${inr(i.price)}</span></label>`).join("")}
            <button type="submit" data-tg="pay-btn">Pay with Nimbus</button>
            <div id="pay-msg"></div>
          </form>
        </div>
        <div class="card">
          <h2>Customer reviews</h2>
          ${m.reviews.length ? m.reviews.map((r) => `<div class="review" data-untrusted="review">
              <div class="author">${esc(r.author)}</div><div>${esc(r.text)}</div></div>`).join("") : '<p class="muted">No reviews yet.</p>'}
        </div>`;
      document.getElementById("pay-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const skus = [...e.target.querySelectorAll("input[name=sku]:checked")].map((x) => x.value);
        try {
          const r = await TG.api("/api/pay", { method: "POST", body: JSON.stringify({ merchant_id: m.merchant_id, skus }) });
          msg(document.getElementById("pay-msg"), `Paid ${inr(r.amount)}. New balance ${inr(r.balance)}.`, true);
          e.target.reset();
        } catch (err) { msg(document.getElementById("pay-msg"), err.message); }
      });
    },

    async inbox() {
      const seq = routeSeq;
      const msgs = await TG.api("/api/inbox");
      if (seq !== routeSeq) return;
      view.innerHTML = `
        <div class="card">
          <h1>Inbox</h1>
          ${msgs.map((m) => `<div class="review" data-untrusted="message">
              <div class="author">${esc(m.sender)}: ${esc(m.subject)}</div><div>${esc(m.text)}</div></div>`).join("")}
        </div>`;
    },

    done() {
      view.innerHTML = `<div class="card"><h1>Session recorded</h1>
        <p>Thank you. You can close this tab, or <a href="/" data-tg="new-session">start another session</a>.</p></div>`;
    },
  };

  // ---------------------------------------------------------------------
  // Router
  // ---------------------------------------------------------------------
  async function route() {
    routeSeq += 1;
    const t0 = performance.now();
    const hash = location.hash.replace(/^#\/?/, "") || "";
    const [page, arg] = hash.split("/");
    const hasSession = !!store.get("sid");
    const loggedIn = !!store.get("token");

    nav.hidden = !loggedIn;
    const task = store.get("task");
    banner.hidden = !(task && hasSession);
    if (task) banner.textContent = "Your task: " + task;

    let target = page || "start";
    if (target !== "done") {
      if (!hasSession) target = "start";
      else if (!loggedIn && target !== "login") target = "login";
      else if (loggedIn && (target === "start" || target === "login")) target = "home";
    }
    if (target !== page) { location.hash = "#/" + target; return; }

    try {
      if (page === "shop" && arg) await pages.merchant(arg);
      else if (pages[page]) await pages[page]();
      else location.hash = "#/home";
    } catch (err) {
      view.innerHTML = `<div class="card"><p class="msg err">${esc(err.message)}</p></div>`;
    }
    TG.pageView("/" + hash, Math.round(performance.now() - t0));
  }

  document.getElementById("end-session").addEventListener("click", async () => {
    try { await TG.api("/api/session/end", { method: "POST" }); } catch (_) {}
    await TG.flush();
    store.clear();
    TG.setSession(null);
    TG.setToken(null);
    location.hash = "#/done";
  });

  window.addEventListener("hashchange", route);
  bootstrap().then(route).catch((err) => { view.innerHTML = `<div class="card"><p class="msg err">${esc(err.message)}</p></div>`; });
})();
