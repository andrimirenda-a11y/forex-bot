/* Forex Bot - logica dell'interfaccia. Richiede config.js e core.js caricati prima. */
(function () {
  "use strict";

  var C = window.Core;
  var CFG = window.APP_CONFIG || {};
  var QS = new URLSearchParams(location.search);
  var DEMO = QS.get("demo") === "1";
  var FILES = ["state", "settings", "history", "equity", "log", "study", "lessons", "signals"];
  var EQUITY_EVERY_MS = 5 * 60000;   // equity.json è il file più grande: al massimo ogni 5 minuti
  var FETCH_TIMEOUT_MS = 4000;
  var REFRESH_MS = 30000;
  var STALE_MIN = 40;
  var TOKEN_KEY = "fxbot_gh_token";
  var SAVED_KEY = "fxbot_last_saved" + (CFG.profile === "fusion" ? "_fusion" : "");
  var PAIR_KEY = "fxbot_chart_pair";
  var RANGE_KEY = "fxbot_eq_range";
  var TV_SYMBOLS = { EURUSD: "FX:EURUSD", GBPUSD: "FX:GBPUSD", EURGBP: "FX:EURGBP", USDJPY: "FX:USDJPY", USDCHF: "FX:USDCHF", AUDUSD: "FX:AUDUSD", USDCAD: "FX:USDCAD",
    XAUUSD: "OANDA:XAUUSD", XAGUSD: "OANDA:XAGUSD", US500: "OANDA:SPX500USD", US30: "OANDA:US30USD", GER40: "OANDA:DE30EUR" };

  /* localStorage protetto da try/catch (può essere disabilitato) */
  var store = {
    get: function (k) { try { return window.localStorage.getItem(k); } catch (e) { return null; } },
    set: function (k, v) { try { window.localStorage.setItem(k, v); return true; } catch (e) { return false; } },
    del: function (k) { try { window.localStorage.removeItem(k); } catch (e) { /* ignora */ } }
  };

  var data = {};            // contenuto dei file JSON (null se mancante)
  var loadErrors = {};      // name -> "missing" | "network" | "parse"
  var loading = false;
  var lastLoad = 0;
  var everLoaded = false;
  var currentTab = "conto";
  var settingsDirty = false;
  var historyShown = 30;
  var eqRange = store.get(RANGE_KEY) || "all";
  var chartPair = store.get(PAIR_KEY) || "US500";
  var tvLoaded = false, tvLoading = false, tvPairShown = null;
  var chartSeq = 0;

  /* ================= utilità ================= */
  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s === null || s === undefined ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function cls(v) { return !C.isNum(v) || Math.abs(v) < 0.005 ? "" : (v > 0 ? "pos" : "neg"); }
  function arr(x) { return Array.isArray(x) ? x : []; }
  function obj(x) { return x && typeof x === "object" && !Array.isArray(x) ? x : {}; }
  function n(x) { var v = Number(x); return x === null || x === undefined || x === "" || !isFinite(v) ? null : v; }

  var toastTimer = null;
  function toast(msg) {
    var t = $("toast");
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.hidden = true; }, 2800);
  }

  function emptyState(title, text, icon) {
    return '<div class="card empty"><div class="empty-icon">' + (icon || ICONS.clock) + '</div>' +
      '<div class="empty-title">' + esc(title) + '</div><p>' + esc(text) + '</p></div>';
  }
  var ICONS = {
    clock: '<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>',
    list: '<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M4 6h16M4 12h16M4 18h10"/></svg>',
    chart: '<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 17l6-6 4 4 8-8M15 7h6v6"/></svg>',
    radar: '<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/></svg>'
  };

  /* fetch con tempo massimo: una richiesta bloccata non deve fermare gli aggiornamenti */
  function fetchT(url, opts) {
    opts = opts || {};
    if (typeof AbortController === "undefined") return fetch(url, opts);
    var ctl = new AbortController();
    var timer = setTimeout(function () { ctl.abort(); }, opts.timeout || FETCH_TIMEOUT_MS);
    opts.signal = ctl.signal;
    delete opts.timeout;
    return fetch(url, opts).then(function (r) {
      // il tempo massimo vale anche per la lettura del contenuto
      var read = function (k) { return function () { return r[k]().then(function (v) { clearTimeout(timer); return v; }, function (e) { clearTimeout(timer); throw e; }); }; };
      return { ok: r.ok, status: r.status, text: read("text"), json: read("json"), done: function () { clearTimeout(timer); } };
    }, function (e) { clearTimeout(timer); throw e; });
  }

  /* ================= caricamento dati ================= */
  function dataUrl(name, branchOverride) {
    var t = Date.now();
    if (DEMO) return "sample-data/" + name + ".json?t=" + t;
    return "https://raw.githubusercontent.com/" + encodeURIComponent(CFG.owner || "") + "/" +
      encodeURIComponent(CFG.repo || "") + "/" + encodeURIComponent(branchOverride || CFG.dataBranch || "data") +
      "/data/" + name + ".json?t=" + t;
  }

  function fetchJson(name, branchOverride) {
    return fetchT(dataUrl(name, branchOverride), { cache: "no-store" }).then(function (r) {
      if (r.status === 404 || !r.ok) r.done();
      if (r.status === 404) {
        // branch dei dati non ancora creato: ripiego su main
        if (!branchOverride && CFG.profile !== "fusion" && CFG.dataBranch && CFG.dataBranch !== (CFG.branch || "main")) return fetchJson(name, CFG.branch || "main");
        return { name: name, value: null, err: "missing" };
      }
      if (!r.ok) return { name: name, value: null, err: "network" };
      return r.text().then(function (txt) {
        if (!txt || !txt.trim()) return { name: name, value: null, err: "missing", raw: "" };
        try { return { name: name, value: JSON.parse(txt), err: null, raw: txt }; }
        catch (e) { return { name: name, value: null, err: "parse" }; }
      });
    }).catch(function () { return { name: name, value: null, err: "network" }; });
  }

  // probabilità storiche (2 anni di dati) di toccare gli obiettivi: docs/probs.json, creato da research/probs.py
  var PROBS = null;
  function loadProbs() {
    if (PROBS) return Promise.resolve();
    return fetchT("probs.json", { cache: "no-cache" }).then(function (r) { if (!r.ok) { r.done(); return null; } return r.json(); })
      .then(function (j) { PROBS = j; }).catch(function () {});
  }
  function posProbs(p, price, buy) {
    if (!PROBS || !PROBS.table) return null;
    var strat = p.strategy || "prova";                         // ogni metodo ha i suoi numeri: mai usare quelli di un altro
    if (strat !== "prova" && strat !== "nunzio" && strat !== "livelli") return null;
    var entry = n(p.entry), sl0 = n(p.sl_initial);
    if (entry === null || sl0 === null || entry === sl0) return null;
    var risk = Math.abs(entry - sl0), d = buy ? 1 : -1;
    var best = 0;
    [n(p.best_price), price].forEach(function (x) { if (x !== null) best = Math.max(best, (x - entry) * d / risk); });
    var locked = p.be_moved && n(p.sl) !== null && (n(p.sl) - entry) * d > 0;
    var pb = locked || best >= PROBS.trail[0] ? "L" : String(PROBS.prog.filter(function (x) { return best >= x; }).length);
    if (strat === "nunzio") {                                  // valute: conta dove sta il prezzo tra lo stop e il primo gradino (+15 pip)
      var pip = /JPY/.test(p.pair) ? 0.01 : 0.0001, bestP = best * risk / pip, stopP = ((n(p.sl) === null ? sl0 : n(p.sl)) - entry) * d / pip;
      var k;
      if (locked || bestP >= 15) k = "L" + Math.max(1, Math.min(3, Math.floor(bestP / 15 + 1e-6)));
      else {
        if (price === null || stopP >= 15) return null;
        k = String(Math.max(0, Math.min(9, Math.floor(((price - entry) * d / pip - stopP) / (15 - stopP) * 10))));
      }
      return PROBS.table["nz|" + k] || null;
    }
    var left = p.exit_at ? (new Date(p.exit_at) - Date.now()) / 3600000 : 99;
    var hb = PROBS.hrs.filter(function (x) { return left >= x; }).length;
    if (strat === "livelli") return PROBS.table["lv|" + pb + "|" + hb] || null;
    var row = PROBS.table[p.pair + ":" + pb + "|" + hb];          // prima i casi dello stesso strumento
    if (row) { row.same = true; return row; }
    row = PROBS.table[pb + "|" + hb];
    return row && row.n >= 30 ? row : null;
  }

  var rawSeen = {};          // testo dell'ultimo file scaricato: se non cambia niente, la pagina non si ridisegna
  var lastEquityLoad = 0, lastSettingsKey = null;
  function loadAll(manual) {
    if (loading) return Promise.resolve();
    loading = true;
    $("refreshBtn").classList.add("spinning");
    var now = Date.now();
    var files = FILES.filter(function (f) { return f !== "equity" || manual || !everLoaded || now - lastEquityLoad >= EQUITY_EVERY_MS; });
    return Promise.all(files.map(function (f) { return fetchJson(f); }).concat([loadProbs()])).then(function (results) {
      results = results.filter(function (r) { return r && r.name; });
      var networkFails = 0, changed = !everLoaded || !!manual;
      results.forEach(function (res) {
        if (res.err === "network") {
          networkFails++;
          // in caso di errore di rete teniamo i dati precedenti
          if (!(res.name in data)) { data[res.name] = null; changed = true; }
        } else {
          var key = res.err ? "!" + res.err : res.raw;
          if (rawSeen[res.name] !== key) { rawSeen[res.name] = key; data[res.name] = res.value; changed = true; }
          if (res.name === "equity") lastEquityLoad = now;
        }
        if (loadErrors[res.name] !== res.err) changed = true;
        loadErrors[res.name] = res.err;
      });

      applyLocalSettingsOverride();
      lastLoad = Date.now();
      everLoaded = true;
      var banner = $("globalBanner");
      var sk = JSON.stringify(data.settings);
      if (sk !== lastSettingsKey) { lastSettingsKey = sk; changed = true; }
      if (networkFails === files.length) {
        banner.className = "banner banner-err";
        banner.textContent = "Impossibile scaricare i dati. Controlla la connessione: riproverò tra un minuto.";
        banner.hidden = false;
      } else if (loadErrors.state === "parse") {
        banner.className = "banner banner-warn";
        banner.textContent = "Il file dello stato del bot è illeggibile in questo momento (forse è in aggiornamento). Riprova tra poco.";
        banner.hidden = false;
      } else {
        banner.hidden = true;
      }
      if (changed) renderAll(); else renderHeader();
      if (manual) toast(networkFails === files.length ? "Aggiornamento non riuscito" : "Dati aggiornati");
    }).catch(function (e) {
      console.error(e);
    }).then(function () {
      loading = false;
      $("refreshBtn").classList.remove("spinning");
    });
  }

  /* raw.githubusercontent.com può restituire per qualche minuto la versione vecchia:
     dopo un salvataggio dall'app usiamo la copia locale per 10 minuti. */
  function applyLocalSettingsOverride() {
    var raw = store.get(SAVED_KEY);
    if (!raw) return;
    try {
      var saved = JSON.parse(raw);
      if (!saved || !saved.t || Date.now() - saved.t > 10 * 60000) { store.del(SAVED_KEY); return; }
      data.settings = saved.settings;
    } catch (e) { store.del(SAVED_KEY); }
  }

  /* ================= stato del bot ================= */
  function botStatus() {
    var st = data.state, s = data.settings;
    if (!st) return { cls: "off", label: "Non avviato" };
    var until = C.parseTime(st.trading_halted_until);
    if (until && until > Date.now()) {
      return { cls: "halted", label: "Bloccato", note: "Bloccato fino a " + C.fmtDateTime(st.trading_halted_until) + (st.halt_reason ? " — " + st.halt_reason : "") };
    }
    if (s && s.pausa) return { cls: "paused", label: "In pausa" };
    return { cls: "on", label: "Attivo" };
  }
  function isWeekendMarketClosed(now) {
    var d = new Date(now || Date.now());
    var day = d.getUTCDay(), h = d.getUTCHours();
    return day === 6 || (day === 0 && h < 22) || (day === 5 && h >= 22);
  }
  function staleInfo() {
    var st = data.state;
    if (!st || !st.last_run) return null;
    var m = C.minutesSince(st.last_run);
    if (m === null || m <= STALE_MIN) return null;
    return { minutes: m, weekend: isWeekendMarketClosed() };
  }
  /* ===== guadagno in diretta, ogni secondo, direttamente dal telefono =====
     Fonte: Kraken (pubblica, senza chiave, funziona dal browser). Il suo prezzo si "allinea" a quello
     del bot (si toglie la piccola differenza tra le due fonti), così il guadagno mostrato è coerente. */
  var LIVE = {}, LIVE_OFF = {}, liveTimer = null, liveBusy = false;
  var KRAKEN = { EURUSD: "ZEURZUSD", GBPUSD: "ZGBPZUSD", EURGBP: "EURGBP", USDCHF: "USDCHF", AUDUSD: "AUDUSD",
    USDCAD: "ZUSDZCAD", USDJPY: "ZUSDZJPY", XAUUSD: "PAXGUSD" };
  var KRAKEN_Q = { EURUSD: "EURUSD", GBPUSD: "GBPUSD", EURGBP: "EURGBP", USDCHF: "USDCHF", AUDUSD: "AUDUSD",
    USDCAD: "USDCAD", USDJPY: "USDJPY", XAUUSD: "PAXGUSD" };
  // strumenti che Kraken non ha: Dow Jones e argento dal "scanner" pubblico di TradingView,
  // S&P 500 da Hyperliquid (contratto xyz:SP500). Tutti leggibili dal browser, senza chiave.
  var TVSYM = { US30: "OANDA:US30USD", XAGUSD: "TVC:SILVER", GER40: "OANDA:DE30EUR" };
  var HLSYM = { US500: "xyz:SP500" };
  // allinea la fonte in diretta al prezzo del bot (una volta per ogni nuovo prezzo del bot), poi la segue secondo per secondo
  // la differenza tra le due fonti va misurata nello STESSO momento: tengo gli ultimi minuti di prezzi della fonte
  // e uso quello più vicino all'ora del prezzo del bot (altrimenti il movimento di quei minuti resterebbe "incollato").
  var LIVE_HIST = {};
  function setLive(p, src, mode) {
    var now = Date.now();
    var h = LIVE_HIST[p] = (LIVE_HIST[p] || []).filter(function (x) { return now - x.t < 240000; });
    h.push({ t: now, src: src });
    var lp = obj(obj(data.state.last_prices)[p]);
    var botT = C.parseTime(lp.time), botPx = n(lp.price);
    var o = LIVE_OFF[p];
    if (botPx && botT && now - botT < 180000 && (!o || o.botT !== botT)) {
      var best = null;
      h.forEach(function (x) { if (!best || Math.abs(x.t - botT) < Math.abs(best.t - botT)) best = x; });
      // se non ho un prezzo della fonte vicino (entro 20 s) a quello del bot, tengo l'allineamento di prima
      if (best && Math.abs(best.t - botT) <= 20000) LIVE_OFF[p] = o = { botT: botT, bot: botPx, src: best.src };
      else if (!o) LIVE_OFF[p] = o = { botT: botT, bot: botPx, src: src };
    }
    if (!o) { if (mode === "ratio") return; LIVE[p] = { price: src, t: now }; return; }
    LIVE[p] = { price: mode === "ratio" ? o.bot * src / o.src : src + (o.bot - o.src), t: now };
  }
  function liveTick() {
    if (liveBusy || document.visibilityState === "hidden") return;
    var st = data.state;
    var open = arr(st && st.open_positions).map(function (p) { return p.pair; }).filter(function (p, i, a) { return a.indexOf(p) === i; });
    var kp = open.filter(function (p) { return KRAKEN[p]; });
    var tp = open.filter(function (p) { return !KRAKEN[p] && TVSYM[p]; });
    var hp = open.filter(function (p) { return !KRAKEN[p] && HLSYM[p]; });
    if (!kp.length && !tp.length && !hp.length) return;
    liveBusy = true;
    var jobs = [];
    if (kp.length) jobs.push(fetchT("https://api.kraken.com/0/public/Ticker?pair=" + kp.map(function (p) { return KRAKEN_Q[p]; }).join(","), { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        var res = obj(j && j.result);
        kp.forEach(function (p) {
          var q = res[KRAKEN[p]];
          if (!q) return;
          var ask = +q.a[0], bid = +q.b[0], mid = (ask + bid) / 2;
          if (!(mid > 0) || (ask - bid) / mid > 0.0006) return;     // mercato sottile: non affidabile
          setLive(p, mid, "offset");
        });
      }).catch(function () {}));
    if (tp.length) jobs.push(fetchT("https://scanner.tradingview.com/global/scan", { method: "POST", cache: "no-store",
        body: JSON.stringify({ symbols: { tickers: tp.map(function (p) { return TVSYM[p]; }) }, columns: ["close"] }) })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        arr(j && j.data).forEach(function (row) {
          var val = +(row.d && row.d[0]);
          tp.forEach(function (p) { if (TVSYM[p] === row.s && val > 0) setLive(p, val, "offset"); });
        });
      }).catch(function () {}));
    if (hp.length) jobs.push(fetchT("https://api.hyperliquid.xyz/info", { method: "POST", cache: "no-store",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ type: "allMids", dex: "xyz" }) })
      .then(function (r) { return r.json(); })
      .then(function (m) { hp.forEach(function (p) { var val = +obj(m)[HLSYM[p]]; if (val > 0) setLive(p, val, "offset"); }); })
      .catch(function () {}));
    Promise.all(jobs).then(function () { updateLiveNumbers(); liveBusy = false; });
  }
  function startLive() { if (!liveTimer) { liveTimer = setInterval(liveTick, 1000); liveTick(); } }
  /* un numero che cambia lampeggia verde se sale, rosso se scende */
  var REDUCED = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  function flash(el, txt, val) {
    if (el.textContent === txt) return;
    var prev = parseFloat(el.dataset.v);
    el.textContent = txt;
    if (val === null || isNaN(val)) return;
    el.dataset.v = val;
    if (isNaN(prev) || REDUCED) return;
    el.classList.remove("tick-up", "tick-down");
    void el.offsetWidth;
    el.classList.add(val > prev ? "tick-up" : "tick-down");
  }
  /* il saldo del conto "conta" fino al valore all'apertura dell'app (una volta sola) */
  var counted = false;
  function countUp(el, to) {
    // pagina nascosta (scheda in secondo piano): l'animazione non partirebbe e resterebbe un numero sbagliato
    if (counted || REDUCED || to === null || document.hidden) return;
    counted = true;
    var from = to - Math.max(3, Math.abs(to) * 0.04), t0 = performance.now(), dur = 1100;
    el.dataset.counting = "1";
    (function step(t) {
      var k = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - k, 4);
      el.textContent = C.fmtEur(from + (to - from) * e);
      if (k < 1) requestAnimationFrame(step); else { delete el.dataset.counting; el.dataset.v = to; }
    })(t0);
  }
  /* aggiorna solo i numeri (senza ridisegnare la pagina) */
  function updateLiveNumbers() {
    var st = data.state;
    if (!st) return;
    var extra = 0;
    arr(st.open_positions).forEach(function (p) {
      var q = withLive(p);
      if (!q.live) return;
      extra += (n(q.unrealized_eur) || 0) - (n(p.unrealized_eur) || 0);
      var eurTxt = C.fmtEur(n(q.unrealized_eur), { sign: true });
      document.querySelectorAll('[data-live-eur="' + p.id + '"]').forEach(function (el) {
        flash(el, eurTxt, n(q.unrealized_eur));
        el.classList.remove("pos", "neg");
        var c = cls(n(q.unrealized_eur)); if (c) el.classList.add(c);
      });
      document.querySelectorAll('[data-live-price="' + p.id + '"]').forEach(function (el) {
        flash(el, C.fmtPrice(q.last_price, p.pair), n(q.last_price));
      });
    });
    var eq = n(st.equity);
    var heroEl = document.querySelector(".hero .hero-value");
    if (heroEl && eq !== null && !heroEl.dataset.counting) flash(heroEl, C.fmtEur(eq + extra), eq + extra);
    var lbl = document.querySelector("[data-live-label]");
    if (lbl) lbl.textContent = "🔴 in diretta";
  }
  /* posizione con prezzo e risultato ricalcolati sul prezzo in diretta */
  // valore di 1 pip ai cambi di adesso (il bot lo scrive a ogni controllo), altrimenti quello dell'apertura
  function pipValue(p) { var v = n(p.pip_value_now); return v !== null ? v : n(p.pip_value_eur); }
  // costo di uscita (metà spread) come lo calcola il bot: lo ricavo dai suoi stessi numeri
  function exitCost(p) {
    if (n(p.exit_cost) !== null) return n(p.exit_cost);
    var pip = C.pipSize(p.pair), pv = pipValue(p), entry = n(p.entry), lp = n(p.last_price), u = n(p.unrealized_eur);
    if (pv === null || entry === null || lp === null || u === null) return 0;
    var dir = String(p.side).toUpperCase() === "BUY" ? 1 : -1;
    var cost = (lp - entry) / pip * dir * pv + (n(p.realized_eur) || 0) - u;
    return cost > 0 && cost < Math.abs(pv) * 50 ? cost : 0;
  }
  function withLive(p) {
    var L = LIVE[p.pair];
    if (!L || Date.now() - L.t > 15000) return p;
    var q = {}; for (var k in p) q[k] = p[k];
    var buy = String(p.side).toUpperCase() === "BUY";
    var pip = C.pipSize(p.pair), pv = pipValue(p), entry = n(p.entry);
    if (pv === null || entry === null) return p;
    var dir = buy ? 1 : -1, done = n(p.realized_eur) || 0;
    // costo di uscita (metà spread) come lo calcola il bot: lo ricavo dai suoi stessi numeri
    var cost = exitCost(p);
    q.exit_cost = cost;
    q.last_price = L.price;
    q.unrealized_eur = (L.price - entry) / pip * dir * pv + done - cost;
    q.live = true;
    return q;
  }

  function lastPrice(pair) {
    if (LIVE[pair] && Date.now() - LIVE[pair].t < 15000) return LIVE[pair].price;
    var lp = obj(data.state && data.state.last_prices)[pair];
    if (lp === null || lp === undefined) return null;
    if (typeof lp === "number") return lp;
    return n(lp.price);
  }

  /* ================= header ================= */
  function renderHeader() {
    var lbl = $("updatedLabel");
    var st = data.state;
    lbl.classList.remove("stale");
    if (!everLoaded) { lbl.textContent = "caricamento…"; return; }
    if (!st || !st.last_run) { lbl.textContent = "bot non ancora avviato"; return; }
    var anyLive = Object.keys(LIVE).some(function (k) { return Date.now() - LIVE[k].t < 15000; });
    lbl.textContent = anyLive ? "🔴 prezzi in diretta" : "aggiornato " + C.timeAgo(st.last_run);
    if (staleInfo()) lbl.classList.add("stale");
    var cnt = arr(st.open_positions).length;
    var badge = $("posBadge");
    badge.hidden = !cnt;
    badge.textContent = cnt;
  }

  /* ================= CONTO ================= */
  function renderConto() {
    var box = $("contoBody");
    var st = data.state, s = data.settings || {};
    if (!everLoaded) {
      box.innerHTML = '<div class="skeleton" style="height:170px;margin-bottom:12px"></div><div class="skeleton" style="height:140px"></div>';
      return;
    }
    if (!st) {
      box.innerHTML = emptyState("Il bot non è ancora partito", "Tra pochi minuti qui vedrai il tuo conto finto.", ICONS.clock);
      return;
    }
    var equity = n(st.equity);
    if (equity !== null) {   // conto aggiornato con i prezzi in diretta
      arr(st.open_positions).forEach(function (p) {
        var q = withLive(p);
        if (q.live) equity += (n(q.unrealized_eur) || 0) - (n(p.unrealized_eur) || 0);
      });
    }
    var start = n(st.start_balance) || n(s.capitale_iniziale);
    var pnl = equity !== null && start ? equity - start : null;
    var pnlPct = pnl !== null && start ? pnl / start * 100 : null;
    var status = botStatus();
    var closedMkt = st.market_open === false || isWeekendMarketClosed();
    var pill = status.cls !== "on" ? status : (closedMkt ? { cls: "paused", label: "Mercato chiuso" } : status);
    var html = "";
    var stale = staleInfo();
    if (stale && !stale.weekend) {
      html += '<div class="banner banner-warn"><span>Il bot non si aggiorna da ' + esc(C.timeAgo(st.last_run).replace(" fa", "")) +
        ": di solito riparte da solo entro pochi minuti.</span></div>";
    }

    // 1) il conto
    var hr = new Date().getHours();
    var hello = hr < 6 ? "Notte fonda, Drew" : hr < 13 ? "Buongiorno, Drew" : hr < 18 ? "Buon pomeriggio, Drew" : "Buonasera, Drew";
    var candles = "", seed = 7;   // seme fisso: le candeline decorative non cambiano a ogni aggiornamento
    for (var ci = 0; ci < 16; ci++) {
      seed = (seed * 9301 + 49297) % 233280;
      var hgt = 30 + Math.round(seed / 233280 * 70), upc = (seed % 3) !== 0;
      candles += '<i class="' + (upc ? "u" : "d") + '" style="height:' + hgt + '%;animation-delay:' + (ci * 0.045).toFixed(2) + 's,' + (ci * 0.37).toFixed(2) + 's"></i>';
    }
    html += '<div class="card hero"><div class="hero-candles" aria-hidden="true">' + candles + "</div>" +
      '<div class="hero-hello">' + hello + "</div>" +
      '<div class="hero-top"><span class="hero-label">Il tuo conto finto</span>' +
      '<span class="status ' + pill.cls + '">' + esc(pill.label) + "</span></div>" +
      '<div class="hero-value">' + C.fmtEur(equity) + "</div>" +
      '<div class="hero-change">' + chip(pnl, pnlPct) + '<span class="muted" style="font-size:13px;font-weight:500">da quando hai iniziato con ' +
      C.fmtEur(start, { noDecimals: true }) + "</span></div>" +
      (status.note ? '<div class="halt-note">' + esc(status.note) + "</div>" : "") +
      (st.status_line ? '<div class="now-text">' + esc(st.status_line) + "</div>" : "") + "</div>";

    // 2) operazioni aperte
    var open = arr(st.open_positions).map(withLive);
    html += '<div class="card"><h3 class="card-title">Operazioni aperte' + (open.length ? " (" + open.length + ")" : "") + "</h3>";
    if (!open.length) {
      html += '<div class="muted simple-empty">Nessuna in questo momento.' + (closedMkt ? "" : CFG.profile === "fusion"
        ? " Sugli indici entra ogni mattina tra le 9 e le 14 (ora italiana), più le rotture di livelli giornalieri fino alle 17; sulle valute col metodo di Nunzio a ogni ora."
        : " Il bot entra solo su S&P 500, Dow Jones e DAX: ogni mattina tra le 9 e le 14 (ora italiana) e, per le rotture di livelli giornalieri, anche il pomeriggio fino alle 17.") + "</div>";
    } else {
      html += open.map(function (p) {
        var eur = n(p.unrealized_eur);
        return simpleRow(p.side, C.stratTag(p) + C.fmtPair(p.pair),
          p.exit_at ? "chiude da sola alle " + C.fmtTime(p.exit_at) : "aperta " + C.timeAgo(p.opened_at),
          '<span data-live-eur="' + esc(p.id) + '" class="' + cls(eur) + '">' + C.fmtEur(eur, { sign: true }) + "</span>", "goto-op", levelsLine(p));
      }).join("");
    }
    html += "</div>";

    // 3) ultime chiuse
    var closed = arr(data.history).slice(-5).reverse();
    if (closed.length) {
      html += '<div class="card"><h3 class="card-title">Ultime chiuse</h3>' + closed.map(closedRow).join("") +
        '<button type="button" class="link-btn goto-op">Vedi tutte</button></div>';
    }

    // 4) esame della strategia
    html += examCard();

    // 5) andamento
    html += '<div class="card chart-card"><h3 class="card-title">Andamento del conto</h3><div class="chart-box" id="eqChart"></div></div>';
    box.innerHTML = html;
    var hv = box.querySelector(".hero-value"); if (hv) { hv.dataset.v = equity; countUp(hv, equity); }
    drawEquityChart();
  }

  var RESULT_TXT = { PARZIALE: ["✅", "incassati i primi obiettivi, resto a pareggio"], TP: ["🎯", "arrivata al tetto massimo"], SL: ["🛑", "stop"], BE: ["⚖️", "chiusa a pareggio"], PROTETTO: ["🔒", "chiusa col guadagno bloccato"],
    TEMPO: ["⏰", "chiusa a fine giornata"], STOP_MANUALE: ["✋", "chiusa da te"] };
  function simpleRow(side, name, sub, right, extraCls, extraHtml) {
    var buy = String(side).toUpperCase() === "BUY";
    return '<div class="srow ' + (extraCls || "") + '"><div><div class="srow-name">' + esc(name) +
      ' <span class="side ' + (buy ? "buy" : "sell") + '">' + (buy ? "COMPRA" : "VENDI") + "</span></div>" +
      '<div class="srow-sub">' + esc(sub) + "</div>" + (extraHtml || "") + '</div><div class="srow-right">' + right + "</div></div>";
  }
  function closedRow(t) {
    var r = t.false_break ? ["↩️", "chiusa subito: la rottura non c'era"] : RESULT_TXT[t.result] || ["•", t.result || ""];
    var eur = n(t.pnl_eur);
    var right = t.studio
      ? '<span class="' + cls(n(t.r_multiple)) + '">' + (n(t.r_multiple) > 0 ? "+" : "") + C.fmtNum(n(t.r_multiple), 2) + "R</span>"
      : '<span class="' + cls(eur) + '">' + C.fmtEur(eur, { sign: true }) + "</span>";
    return simpleRow(t.side, (t.studio ? "📝 " : "") + C.stratTag(t) + C.fmtPair(t.pair),
      r[0] + " " + r[1] + " · " + C.fmtDateTime(t.closed_at), right);
  }
  function lessonsBox() {
    var L = data.lessons || {};
    var f = arr(L.filters);
    var txt = f.length
      ? f.map(function (x) { return "• " + esc(x.desc) + " (" + esc(x.n) + " casi, in media " + C.fmtNum(n(x.mean_r), 2) + "R)"; }).join("<br>")
      : "Nessuna per ora: il bot controlla ogni domenica se certe situazioni perdono in modo costante.";
    return '<div class="lessons"><b>📚 Lezioni imparate dagli errori</b><div>' + txt + "</div>" +
      (L.updated ? '<div class="log-time">ultimo controllo ' + esc(C.fmtDateTime(L.updated)) + "</div>" : "") + "</div>";
  }
  function examCard() {
    var real = arr(data.history), study = arr(data.study && data.study.closed);
    var all = real.concat(study);
    var nT = all.length, need = 30;
    var wins = all.filter(function (t) { return n(t.r_multiple) > 0; }).length;
    var sumR = all.reduce(function (a, t) { return a + (n(t.r_multiple) || 0); }, 0);
    var pct = Math.min(100, nT / need * 100);
    var verdict;
    if (nT < need) verdict = "Servono almeno " + need + " operazioni per giudicare. Mancano " + (need - nT) + ".";
    else if (sumR > 0) verdict = "✅ Finora guadagna: se resta così, si può pensare a un conto demo vero.";
    else verdict = "❌ Finora non guadagna: niente soldi veri.";
    return '<div class="card"><h3 class="card-title">Esame della strategia</h3>' +
      '<div class="exam-nums"><div><b>' + nT + "</b><span>operazioni</span></div>" +
      "<div><b>" + wins + "</b><span>vinte</span></div>" +
      "<div><b>" + (nT - wins) + "</b><span>perse</span></div>" +
      '<div><b class="' + cls(sumR) + '">' + (sumR > 0 ? "+" : "") + C.fmtNum(sumR, 1) + "R</b><span>risultato</span></div></div>" +
      '<div class="margin-bar"><div style="width:' + pct.toFixed(0) + '%"></div></div>' +
      '<div class="kpi-sub" style="margin-top:8px">' + esc(verdict) + "</div>" +
      (study.length ? '<div class="kpi-sub">Comprende ' + study.length + " operazioni di studio 📝: segnali seguiti solo sulla carta, senza soldi (soprattutto valute e metalli), per continuare a imparare.</div>" : "") +
      '<div class="kpi-sub">1R = la cifra che il bot rischia in un\'operazione. +2R = hai vinto il doppio di quanto rischiavi, −1R = hai perso quanto rischiavi.</div>' +
      lessonsBox() + "</div>";
  }
  function chip(v, pct) {
    if (v === null) return '<span class="chip flat">—</span>';
    var c = Math.abs(v) < 0.005 ? "flat" : (v > 0 ? "pos" : "neg");
    var arrow = c === "pos" ? "▲" : (c === "neg" ? "▼" : "");
    return '<span class="chip ' + c + '">' + arrow + " " + C.fmtEur(v, { sign: true }) + (pct !== null ? " (" + C.fmtPct(pct, 2, true) + ")" : "") + "</span>";
  }
  function kpi(label, value, sub) {
    return '<div class="kpi"><div class="kpi-label">' + label + '</div><div class="kpi-value">' + value + "</div>" +
      (sub ? '<div class="kpi-sub">' + sub + "</div>" : "") + "</div>";
  }

  function drawEquityChart() {
    var box = $("eqChart");
    if (!box) return;
    var pts = arr(data.equity).map(function (p) { return { x: C.parseTime(p && p.t), y: n(p && p.equity) }; })
      .filter(function (p) { return p.x !== null && p.y !== null; })
      .sort(function (a, b) { return a.x - b.x; });
    var st = data.state;
    if (st && n(st.equity) !== null && C.parseTime(st.last_run)) {
      var lr = C.parseTime(st.last_run);
      if (!pts.length || lr > pts[pts.length - 1].x) pts.push({ x: lr, y: n(st.equity) });
    }
    var ranges = { "1d": 864e5, "7d": 7 * 864e5, "30d": 30 * 864e5 };
    if (ranges[eqRange] && pts.length) {
      var from = Date.now() - ranges[eqRange];
      var inRange = pts.filter(function (p) { return p.x >= from; });
      // includi l'ultimo punto prima dell'intervallo come riferimento
      var before = pts.filter(function (p) { return p.x < from; });
      if (before.length) inRange.unshift(before[before.length - 1]);
      pts = inRange;
    }
    var start = n(st && st.start_balance);
    if (start) {   // mostra solo il periodo dopo l'ultimo cambio di capitale
      var k = pts.length;
      while (k > 0 && pts[k - 1].y > start * 0.3 && pts[k - 1].y < start * 3) k--;
      pts = pts.slice(k);
    }
    lineChart(box, C.downsample(pts, 400), {
      fmtY: function (v) { return C.fmtEur(v, { noDecimals: Math.abs(v) >= 1000 }); },
      fmtTip: function (v) { return C.fmtEur(v); },
      ref: start, refLabel: "capitale iniziale",
      empty: "Il grafico comparirà dopo le prime operazioni."
    });
  }

  /* Grafico a linea in SVG con crosshair */
  function lineChart(box, pts, opt) {
    if (!pts || pts.length < 2) {
      box.innerHTML = '<div class="chart-empty">' + esc(opt.empty || "Dati insufficienti") + "</div>";
      return;
    }
    var w = Math.max(280, Math.round(box.clientWidth || (box.parentNode && box.parentNode.clientWidth) || 340));
    var h = opt.height || 200;
    var pad = { t: 12, r: 62, b: 24, l: 10 };
    var vals = pts.slice();
    var g = C.lineGeometry(vals, w, h, pad);
    if (!g) { box.innerHTML = '<div class="chart-empty">Dati insufficienti</div>'; return; }
    var up = vals[vals.length - 1].y >= vals[0].y;
    var color = up ? "var(--green)" : "var(--red)";
    var gid = "lg" + (++chartSeq);
    var ticks = [g.max - (g.max - g.min) * 0.08 / 1.16, (g.max + g.min) / 2, g.min + (g.max - g.min) * 0.08 / 1.16];
    var svg = '<svg viewBox="0 0 ' + w + " " + h + '" width="' + w + '" height="' + h + '" role="img" aria-label="Grafico">' +
      '<defs><linearGradient id="' + gid + '" x1="0" y1="0" x2="0" y2="1">' +
      '<stop offset="0" stop-color="' + (up ? "#45dba3" : "#ff6f86") + '" stop-opacity=".28"/>' +
      '<stop offset="1" stop-color="' + (up ? "#45dba3" : "#ff6f86") + '" stop-opacity="0"/></linearGradient></defs>';
    ticks.forEach(function (tv) {
      var y = g.sy(tv).toFixed(1);
      svg += '<line class="chart-grid" x1="' + pad.l + '" x2="' + (w - pad.r + 4) + '" y1="' + y + '" y2="' + y + '"/>' +
        '<text class="chart-axis" x="' + (w - pad.r + 8) + '" y="' + (Number(y) + 3) + '">' + esc(opt.fmtY(tv)) + "</text>";
    });
    if (opt.ref !== null && opt.ref !== undefined && opt.ref > g.min && opt.ref < g.max) {
      var ry = g.sy(opt.ref).toFixed(1);
      svg += '<line x1="' + pad.l + '" x2="' + (w - pad.r) + '" y1="' + ry + '" y2="' + ry + '" stroke="#aab2c5" stroke-opacity=".45" stroke-width="1" stroke-dasharray="4 4"/>';
    }
    svg += '<path d="' + g.area + '" fill="url(#' + gid + ')"/>' +
      '<path class="chart-line" pathLength="1" d="' + g.path + '" fill="none" stroke="' + color + '" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round"/>';
    var lx = g.xs[g.xs.length - 1], ly = g.ys[g.ys.length - 1];
    svg += '<circle class="chart-ping" cx="' + lx.toFixed(1) + '" cy="' + ly.toFixed(1) + '" r="4" fill="' + color + '"/>' +
      '<circle cx="' + lx.toFixed(1) + '" cy="' + ly.toFixed(1) + '" r="4" fill="' + color + '" stroke="#1f1b3b" stroke-width="2"/>';
    var d0 = new Date(vals[0].x), d1 = new Date(vals[vals.length - 1].x);
    var shortFmt = function (d) {
      try { return d.toLocaleDateString("it-IT", { day: "2-digit", month: "short" }); } catch (e) { return d.toISOString().slice(5, 10); }
    };
    svg += '<text class="chart-axis" x="' + pad.l + '" y="' + (h - 6) + '">' + esc(shortFmt(d0)) + "</text>" +
      '<text class="chart-axis" x="' + (w - pad.r) + '" y="' + (h - 6) + '" text-anchor="end">' + esc(shortFmt(d1)) + "</text>";
    svg += '<line id="' + gid + 'x" x1="0" x2="0" y1="' + pad.t + '" y2="' + (h - pad.b) + '" stroke="#aab2c5" stroke-width="1" visibility="hidden"/>' +
      '<circle id="' + gid + 'd" r="5" fill="' + color + '" stroke="#131823" stroke-width="2" visibility="hidden"/>';
    svg += "</svg>";
    box.innerHTML = svg + '<div class="chart-tip" hidden></div>';

    var svgEl = box.querySelector("svg");
    var tip = box.querySelector(".chart-tip");
    var vline = svgEl.querySelector("#" + gid + "x");
    var dot = svgEl.querySelector("#" + gid + "d");
    function show(clientX) {
      var rect = svgEl.getBoundingClientRect();
      if (!rect.width) return;
      var x = (clientX - rect.left) * (w / rect.width);
      var best = 0, bd = Infinity;
      for (var i = 0; i < g.xs.length; i++) {
        var dd = Math.abs(g.xs[i] - x);
        if (dd < bd) { bd = dd; best = i; }
      }
      var px = g.xs[best], py = g.ys[best];
      vline.setAttribute("x1", px); vline.setAttribute("x2", px); vline.setAttribute("visibility", "visible");
      dot.setAttribute("cx", px); dot.setAttribute("cy", py); dot.setAttribute("visibility", "visible");
      var p = vals[best];
      tip.innerHTML = "<b>" + esc(opt.fmtTip(p.y)) + "</b>" + esc(C.fmtDateTime(new Date(p.x).toISOString()));
      tip.hidden = false;
      var left = px * (rect.width / w);
      var half = tip.offsetWidth / 2;
      left = Math.max(half, Math.min(rect.width - half, left));
      tip.style.left = left + "px";
    }
    function hide() {
      tip.hidden = true;
      vline.setAttribute("visibility", "hidden");
      dot.setAttribute("visibility", "hidden");
    }
    box.onpointermove = function (e) { if (e.pointerType === "mouse" || e.buttons || e.pressure > 0) show(e.clientX); };
    var hideT = null;
    box.onpointerdown = function (e) { clearTimeout(hideT); show(e.clientX); };
    // col dito pointerleave arriva subito dopo pointerup: nascondiamo il tooltip dopo un attimo
    box.onpointerleave = function (e) { if (e.pointerType === "mouse") hide(); };
    box.onpointercancel = function () { hideT = setTimeout(hide, 1200); };
    box.onpointerup = function (e) { if (e.pointerType !== "mouse") { clearTimeout(hideT); hideT = setTimeout(hide, 1800); } };
  }

  /* ================= POSIZIONI ================= */
  function renderPositions() {
    var st = data.state;
    var listBox = $("positionsList"), sigBox = $("signalsList");
    var positions = arr(st && st.open_positions).map(withLive);
    $("posCount").textContent = st ? positions.length : "";
    if (!everLoaded) { listBox.innerHTML = '<div class="skeleton" style="height:200px"></div>'; sigBox.innerHTML = ""; return; }
    if (!st) {
      listBox.innerHTML = emptyState("Nessun dato", "Il bot non è ancora partito: le posizioni compariranno qui.", ICONS.list);
    } else if (!positions.length) {
      var status = botStatus();
      var msg = status.cls === "on"
        ? "Il bot entra da solo ogni mattina tra le 9 e le 14 (ora italiana), su S&P 500, Dow Jones e DAX, più le rotture di livelli giornalieri fino alle 17." +
          (CFG.profile === "fusion" ? " Sulle valute, col metodo di Nunzio, a ogni ora." : "")
        : (status.cls === "paused" ? "Il bot è in pausa: non apre nuovi trade." : (status.note || "Nessuna posizione aperta."));
      listBox.innerHTML = emptyState("Nessuna posizione aperta", msg, ICONS.radar);
    } else {
      listBox.innerHTML = positions.map(positionCard).join("");
    }

    var hist = arr(data.history).concat(arr(data.study && data.study.closed))
      .sort(function (a, b) { return (C.parseTime(b.closed_at) || 0) - (C.parseTime(a.closed_at) || 0); }).slice(0, 50);
    if (!hist.length) {
      sigBox.innerHTML = '<div class="card"><div class="muted simple-empty">Ancora nessuna operazione chiusa.</div></div>';
    } else {
      sigBox.innerHTML = '<div class="card">' + hist.map(closedRow).join("") + "</div>";
    }
  }

  /* stop loss e take profit di una posizione: prezzo, euro se il prezzo ci arriva, distanza dal prezzo attuale */
  function fmtN(x) { return String(Math.round(x * 10) / 10).replace(".", ","); }
  function posLevels(p) {
    var pair = p.pair, d = String(p.side).toUpperCase() === "BUY" ? 1 : -1;
    var entry = n(p.entry), sl = n(p.sl), tp = n(p.tp), sl0 = n(p.sl_initial);
    var price = n(p.last_price);
    if (price === null) price = lastPrice(pair);
    var pv = pipValue(p), pip = C.pipSize(pair), realized = n(p.realized_eur) || 0, cost = exitCost(p);
    function eurAt(x) { return x === null || pv === null || entry === null ? null : realized + (x - entry) / pip * d * pv - cost; }
    function dist(x) { return price !== null && x !== null ? Math.max(0, Math.round(Math.abs(x - price) / pip)) : null; }
    var riskPx = sl0 !== null && entry !== null ? Math.abs(entry - sl0) : null;
    return {
      sl: sl, tp: tp, eurSl: eurAt(sl), eurTp: eurAt(tp), dSl: dist(sl), dTp: dist(tp),
      // take profit a 20 volte il rischio (bot base): è solo un tetto, quasi mai raggiunto
      tpFar: tp !== null && entry !== null && riskPx ? p.step_every || Math.abs(tp - entry) / riskPx >= 10 : false
    };
  }
  function levelsLine(p) {
    var L = posLevels(p), pair = p.pair;
    if (L.sl === null && L.tp === null) return "";
    if (p.step_every) L.tp = null;
    return '<div class="srow-lv">' +
      (L.sl !== null ? '<span class="' + (L.eurSl !== null && L.eurSl >= 0 ? 'pos">🔒' : 'neg">🛑') + ' Stop loss ' + C.fmtPrice(L.sl, pair) +
        (L.eurSl !== null ? " (" + C.fmtEur(L.eurSl, { sign: true }) + ")" : "") + "</span>" : "") +
      (L.tp !== null ? '<span class="pos">🎯 Take profit ' + C.fmtPrice(L.tp, pair) + (L.tpFar ? " (tetto)" : "") + "</span>" : "") +
      "</div>";
  }

  function positionCard(p) {
    var pair = p.pair, buy = String(p.side).toUpperCase() === "BUY", d = buy ? 1 : -1;
    var entry = n(p.entry), sl = n(p.sl), sl0 = n(p.sl_initial);
    var price = n(p.last_price);
    if (price === null) price = lastPrice(pair);
    var pv = pipValue(p), pip = C.pipSize(pair), unit = C.unitName(pair);
    var eur = n(p.unrealized_eur);
    if (eur === null && price !== null && entry !== null && pv !== null) eur = (price - entry) / pip * d * pv;
    var lots0 = n(p.lots_initial) || n(p.lots);
    var pvFull = pv !== null && n(p.lots) ? pv / n(p.lots) * lots0 : pv;
    var good = buy ? "sale" : "scende", bad = buy ? "scende" : "sale";
    var realized = n(p.realized_eur) || 0;
    var cost = exitCost(p);
    function eurAt(x) { return x === null || pv === null ? null : realized + (x - entry) / pip * d * pv - cost; }
    function dist(x) { return price !== null && x !== null ? Math.max(0, Math.round(Math.abs(x - price) / pip)) : null; }
    var tgs = arr(p.targets);
    var lockAt = p.trail && sl0 !== null && entry !== null ? entry + d * Math.abs(entry - sl0) * n(p.trail[0]) : null;
    var slProfit = sl !== null && entry !== null ? (sl - entry) * d : null;
    // "a pareggio": lo stop è all'ingresso (più il piccolo costo di uscita), se scatta il risultato è circa zero
    var atEntry = slProfit !== null && pv !== null && Math.abs(eurAt(sl) - realized) <= Math.max(0.01, Math.abs(pv) * 0.05);
    var safe = slProfit !== null && slProfit > 1e-9 && !atEntry ? eurAt(sl) : null;          // € sicuri se lo stop è in guadagno
    var worst = safe !== null ? safe : atEntry ? realized : eurAt(sl);
    var pr = posProbs(p, price, buy);
    // guadagno che diventa sicuro quando lo stop comincia a seguire il prezzo (a trail[0] R lo stop va a trail[0]-trail[1] R)
    var lockedEur = lockAt !== null ? eurAt(entry + d * Math.abs(entry - sl0) * (n(p.trail[0]) - n(p.trail[1]))) : null;

    var h = '<div class="card pc">' +
      '<div class="pc-top"><div><div class="pc-name">' + esc(C.stratTag(p) + C.fmtPair(pair)) + "</div>" +
      (p.strategy === "livelli" ? '<div class="muted small">' + esc(C.stratName(p)) + " (in prova)</div>" : "") +
      '<div class="pc-sub"><span class="chip ' + (buy ? "up" : "down") + '">' + (buy ? "▲ punta al rialzo" : "▼ punta al ribasso") + "</span>" +
      '<span class="muted">aperta ' + esc(C.timeAgo(p.opened_at)) + "</span></div></div>" +
      '<div class="pc-now"><div class="pc-now-l">se chiudesse ora</div><div class="pc-now-v ' + cls(eur) + '" data-live-eur="' + esc(p.id) + '">' + C.fmtEur(eur, { sign: true }) + "</div></div></div>";

    // barra: perdita massima ← entrata → guadagno bloccato
    var bestPx = n(p.best_price) === null ? price : price === null ? n(p.best_price) : (buy ? Math.max(n(p.best_price), price) : Math.min(n(p.best_price), price));
    var right = safe !== null && bestPx !== null ? bestPx + d * Math.abs(entry - sl0) * 0.5
      
      : lockAt !== null ? lockAt : p.step_every && entry !== null ? entry + d * 50 * pip : (tgs.length ? n(tgs[tgs.length - 1].price) : n(p.tp));
    if (p.rs_tp && n(p.tp) !== null && right !== null && (n(p.tp) - right) * d > 0) right = n(p.tp);
    var lo = Math.min(sl, right), hi = Math.max(sl, right);
    function pos(x) { return x === null || hi === lo ? null : Math.max(0, Math.min(1, (x - lo) / (hi - lo))) * 100; }
    function at(x) { var v = pos(x); return v === null ? null : (buy ? v : 100 - v); }
    var fNow = at(price), fEntry = at(entry);
    // tappe sulla barra (dove succede qualcosa): scatti dello stop (Nunzio), obiettivi, stop che inizia a seguire, take profit
    var marks = [];
    var steps = arr(p.steps);
    if (p.step_every && entry !== null && sl !== null) {      // scatti senza fine: mostro l'ultimo fatto e i prossimi due
      var nDone = steps.filter(function (st) { return (sl - (entry + d * n(st[1]) * pip)) * d >= -pip * 0.5; }).length;
      steps = steps.slice(Math.max(0, nDone - 1));
      while (steps.length < (nDone ? 3 : 2)) { var lastG = n(steps[steps.length - 1][0]); steps = steps.concat([[lastG + n(p.step_every), lastG]]); }
    }
    if (entry !== null) steps.forEach(function (st) {
      var px = entry + d * n(st[0]) * pip;
      if (n(st[0]) !== null) marks.push({ px: px, t: "+" + fmtN(n(st[0])) + " " + unit, k: "stop +" + fmtN(n(st[1])) });
    });
    tgs.forEach(function (tg, k) { if (n(tg.price) !== null) marks.push({ px: n(tg.price), t: "obiettivo " + (k + 1), k: tg.done ? "✅ preso" : "" }); });
    if (lockAt !== null && !tgs.length && safe === null) marks.push({ px: lockAt, t: "🔒 stop segue", k: "" });
    if (n(p.tp) !== null && !tgs.length && (lockAt === null || p.rs_tp) && !p.step_every) marks.push({ px: n(p.tp), t: "🎯 take profit", k: "" });
    var marksH = marks.map(function (m) {
      var f = at(m.px), g = eurAt(m.px);
      if (f === null || m.px < lo - 1e-12 || m.px > hi + 1e-12) return "";
      return '<div class="pc-tick lv' + (f < 12 ? " at-l" : f > 88 ? " at-r" : "") + '" style="left:' + f.toFixed(1) + '%"><span>' + esc(m.t) +
        (g !== null ? "<br><b>" + C.fmtEur(g, { sign: true }) + "</b>" : "") +
        (m.k ? "<br><i>" + esc(m.k) + "</i>" : "") + "</span></div>";
    }).join("");
    var entryIn = entry !== null && entry >= lo && entry <= hi;   // entrata fuori dalla barra (stop già in guadagno): barra tutta verde, niente segno
    h += '<div class="pc-bar"><div class="pc-track">' +
      (fEntry !== null ? '<div class="pc-split" style="left:' + fEntry.toFixed(1) + '%"></div>' : "") +
      (fEntry !== null && entryIn ? '<div class="pc-tick' + (fEntry < 10 ? " at-l" : fEntry > 90 ? " at-r" : "") + '" style="left:' + fEntry.toFixed(1) + '%"><span>entrata</span></div>' : "") +
      marksH +
      (fNow !== null ? '<div class="pc-dot ' + cls(eur) + '" style="left:' + fNow.toFixed(1) + '%"><span>ora <b data-live-price="' + esc(p.id) + '">' + C.fmtPrice(price, pair) + "</b></span></div>" : "") +
      '</div><div class="pc-ends"><span class="' + (worst !== null && worst >= 0 ? "pos" : "neg") + '">' + (safe !== null || atEntry ? "🛡️ minimo " : "🛑 ") + C.fmtEur(worst, { sign: true }) + "</span>" +
      '<span class="pos">' + (safe !== null ? "↗ può crescere ancora" : lockAt !== null ? "🔒 almeno " + C.fmtEur(lockedEur, { sign: true }) : p.step_every ? "↗ nessun tetto" : "🎯" + (n(p.tp) !== null ? " " + C.fmtEur(eurAt(n(p.tp)), { sign: true }) : "")) + "</span></div></div>";

    // livelli chiari: entrata, stop loss, take profit (con prezzo, euro e distanza)
    var L = posLevels(p);
    function lvl(cls2, name, px, eurV, note) {
      return '<div class="pc-lvl ' + cls2 + '"><div class="pc-lvl-n">' + name + '</div><div class="pc-lvl-p">' + (px === null ? "—" : C.fmtPrice(px, pair)) +
        '</div><div class="pc-lvl-e">' + (eurV === null || eurV === undefined ? "" : C.fmtEur(eurV, { sign: true })) + '</div>' +
        (note ? '<div class="pc-lvl-d">' + note + "</div>" : "") + "</div>";
    }
    function away(x) { return x === null ? "" : x === 0 ? "ci è arrivato" : "mancano " + x + " " + unit; }
    h += '<div class="pc-levels">' +
      lvl("", "Entrata", entry, null, price !== null ? "ora " + C.fmtPrice(price, pair) : "") +
      lvl(worst !== null && worst >= 0 ? "ok" : "bad", safe !== null || atEntry ? "Stop loss 🔒" : "Stop loss", sl, worst, away(L.dSl)) +
      (p.step_every ? '<div class="pc-lvl ok tp"><div class="pc-lvl-n">Take profit</div><div class="pc-lvl-p">Senza tetto</div><div class="pc-lvl-d">lo stop sale con il prezzo</div></div>' :
      lvl("ok tp", "Take profit", L.tp, L.eurTp,
        L.tp === null ? "nessuno" : L.tpFar ? "è un tetto: di solito chiude prima" : away(L.dTp))) +
      "</div>";

    // tre frasi semplici
    var rows = [];
    if (safe !== null) {
      rows.push(['ok', '🔒', "<b>Guadagno già al sicuro: almeno " + C.fmtEur(safe, { sign: true }) + ".</b> Lo stop segue il prezzo: se " + good + " ancora guadagni di più, se torna indietro chiude con questo guadagno."]);
    } else {
      rows.push(['bad', '🛑', "<b>Il peggio che può succedere: " + C.fmtEur(worst, { sign: true }) + ".</b> Succede se il prezzo " + bad + " fino a " + C.fmtPrice(sl, pair) +
        (dist(sl) !== null ? " (mancano " + dist(sl) + " " + unit + ")" : "") + "."]);
      if (atEntry) rows[0] = ['ok', '🛡️', "<b>Non può più andare in perdita.</b> Se il prezzo torna a " + C.fmtPrice(sl, pair) + " chiude" + (realized ? " e ti restano " + C.fmtEur(realized, { sign: true }) : " a zero") + "."];
      if (lockAt !== null && !tgs.length) {
        rows.push(['ok', '🔒', "<b>Se " + good + " fino a " + C.fmtPrice(lockAt, pair) + "</b>" + (dist(lockAt) !== null ? " (mancano " + dist(lockAt) + " " + unit + ")" : "") +
          ", il guadagno di almeno " + C.fmtEur(lockedEur, { sign: true }) + " diventa sicuro. Poi lo stop segue il prezzo e la lascio correre."]);
      }
    }
    if (entry !== null && steps.length) {         // stop a scatti (metodo di Nunzio)
      steps.forEach(function (st) {
        var px = entry + d * n(st[0]) * pip, newSl = entry + d * n(st[1]) * pip;
        var done = sl !== null && (sl - newSl) * d >= -pip * 0.5;
        rows.push([done ? 'ok' : '', done ? '✅' : '🪜', done ? "Scatto a +" + fmtN(n(st[0])) + " " + unit + " fatto: lo stop è almeno a +" + fmtN(n(st[1])) + " " + unit + " (" + C.fmtEur(eurAt(newSl), { sign: true }) + ")." :
          "Se " + good + " fino a <b>" + C.fmtPrice(px, pair) + "</b> (+" + fmtN(n(st[0])) + " " + unit + (dist(px) !== null ? ", mancano " + dist(px) : "") + ") lo stop sale a +" + fmtN(n(st[1])) + " " + unit + ": da lì almeno " + C.fmtEur(eurAt(newSl), { sign: true }) + "."]);
      });
      if (p.step_every) rows.push(['ok', '↗️', "<b>Nessun tetto al guadagno.</b> Ogni " + fmtN(n(p.step_every)) + " " + unit + " lo stop sale ancora e la lascio correre."]);
      else if (n(p.tp) !== null) rows.push(['ok', '🎯', "<b>Take profit a " + C.fmtPrice(n(p.tp), pair) + "</b>" + (dist(n(p.tp)) !== null ? " (mancano " + dist(n(p.tp)) + " " + unit + ")" : "") + ": lì chiude da sola con " + C.fmtEur(eurAt(n(p.tp)), { sign: true }) + "."]);
    }
    tgs.forEach(function (tg, k) {       // posizioni aperte con le regole vecchie (obiettivi fissi)
      var g = eurAt(n(tg.price)) - realized;
      rows.push([tg.done ? 'ok' : '', tg.done ? '✅' : '🎯', tg.done ? "Obiettivo " + (k + 1) + " preso: incassata una parte." :
        "Obiettivo " + (k + 1) + ": se " + good + " fino a " + C.fmtPrice(n(tg.price), pair) + " incassa una parte (fino a " + C.fmtEur(g, { sign: true }) + " sull'intera posizione)."]);
    });
    var rs = obj(p.rs);
    if (rs.t) rows.push([rs.moved ? 'ok' : '', '🧠', "<b>Ristudio delle " + esc(C.fmtTime(rs.t)) + ":</b> " + esc(rs.text) + ". <span class=\"muted\">Lo rifaccio ogni 2 minuti (finora " + (n(rs.n) || 1) + (n(rs.n) === 1 ? " volta" : " volte") + ").</span>"]);
    if (p.exit_at) rows.push(['', '⏰', "Alle <b>" + esc(C.fmtTime(p.exit_at)) + "</b> si chiude da sola, comunque vada."]);
    h += '<div class="pc-rows">' + rows.map(function (r) {
      return '<div class="pc-row ' + r[0] + '"><span class="pc-ic">' + r[1] + "</span><span>" + r[2] + "</span></div>";
    }).join("") + "</div>";

    // probabilità in parole semplici
    if (pr) {
      var w10 = Math.round(pr.win * 10);
      var dots = "";
      for (var i = 0; i < 10; i++) dots += '<i class="' + (i < w10 ? "w" : "l") + '"></i>';
      var bigTxt = pr.big >= 0.095 ? Math.round(pr.big * 10) + " su 10" : pr.big >= 0.005 ? "circa 1 su " + Math.round(1 / pr.big) : "quasi nessuna";
      h += '<div class="pc-odds"><div class="pc-odds-t">Com\'è andata in passato</div>' +
        '<div class="pc-dots">' + dots + "</div>" +
        "<div>Su <b>10 operazioni</b> in una situazione come questa, <b class=\"pos\">" + w10 + " sono finite in guadagno</b>" +
        (w10 < 10 ? " e " + (10 - w10) + " in perdita" : "") + ".</div>" +
        '<div class="muted small">Grandi vincite (' + (p.strategy === "nunzio" ? "da 30 pip in su" : "oltre " + C.fmtEur(n(p.risk_eur) !== null ? n(p.risk_eur) * 2 : null)) + "): " + bigTxt +
        ". Calcolato su " + pr.n.toLocaleString("it-IT") + " casi " + (pr.same ? "di " + esc(C.fmtPair(pair)) : "simili") + (p.strategy === "nunzio" ? " tra il 2018 e il 2024, con il prezzo nello stesso punto tra lo stop e il primo gradino" : (p.strategy === "livelli" ? " tra il 2018 e il 2024" : " negli ultimi 2 anni") + ", con lo stesso guadagno già fatto e le stesse ore che mancano alla chiusura") + ". Finire spesso in guadagno non vuol dire guadagnare in totale: contano anche quanto si vince e quanto si perde. È una stima, non una promessa.</div></div>";
    }
    if (p.reason) h += '<details class="pc-why"><summary>Perché l\'ho aperta</summary><div>' + esc(p.reason) + "</div></details>";
    return h + "</div>";
  }
  /* ================= STATISTICHE ================= */
  function renderStats() {
    var box = $("statsBody");
    if (!everLoaded) { box.innerHTML = '<div class="skeleton" style="height:260px"></div>'; return; }
    var hist = arr(data.history);
    var study = arr(data.study && data.study.closed);
    var S = C.computeStats(hist);
    var start0 = n(data.state && data.state.start_balance);
    var eqPts = arr(data.equity);
    if (start0) {   // solo dopo l'ultimo cambio di capitale
      var k = eqPts.length;
      while (k > 0 && n(eqPts[k - 1].equity) > start0 * 0.3 && n(eqPts[k - 1].equity) < start0 * 3) k--;
      eqPts = eqPts.slice(k);
    }
    // il file della curva può non coprire tutta la storia: confronto con il calo ricostruito dalle operazioni chiuse
    // e tengo il più grande, così il calo non viene mai sottostimato
    var ddEq = C.maxDrawdownPct(eqPts), ddTr = C.closedDrawdownPct(hist, start0);
    var dd = ddEq === null ? ddTr : (ddTr === null ? ddEq : Math.max(ddEq, ddTr));
    var html = '<h2 class="section-title">Le operazioni vere del conto</h2>';

    if (!S.trades) {
      html += '<div class="card"><div class="muted simple-empty">Le statistiche compariranno dopo le prime operazioni chiuse.</div></div>';
    } else {
      var winW = S.wins / S.trades * 100, beW = S.breakeven / S.trades * 100, lossW = S.losses / S.trades * 100;
      html += '<div class="card"><div style="display:flex;justify-content:space-between;align-items:flex-end;gap:10px">' +
        '<div><div class="kpi-label">Guadagno o perdita totale</div><div class="hero-value ' + cls(S.net) + '" style="font-size:32px">' + C.fmtEur(S.net, { sign: true }) + "</div></div>" +
        '<div style="text-align:right"><div class="kpi-label">Vinte</div><div class="kpi-value" style="font-size:24px">' + C.fmtPct(S.winRate, 0) + "</div></div></div>" +
        '<div class="winbar">' + (winW ? '<div style="width:' + winW + '%;background:var(--green)"></div>' : "") +
        (beW ? '<div style="width:' + beW + '%;background:var(--muted)"></div>' : "") +
        (lossW ? '<div style="width:' + lossW + '%;background:var(--red)"></div>' : "") + "</div>" +
        '<div class="winbar-legend"><span><i style="background:var(--green)"></i>' + S.wins + " vinte</span>" +
        '<span><i style="background:var(--muted)"></i>' + S.breakeven + " pari</span>" +
        '<span><i style="background:var(--red)"></i>' + S.losses + " perse</span></div>" +
        '<div class="kpi-sub" style="margin-top:8px">Con questa strategia è normale vincere meno della metà delle volte: conta che le vincite siano più grandi delle perdite.</div></div>';

      html += '<div class="card"><div class="stat-grid">' +
        stat("Operazioni", S.trades) +
        stat("Vincita media", '<span class="pos">' + C.fmtEur(S.avgWin) + "</span>") +
        stat("Perdita media", '<span class="neg">' + C.fmtEur(S.avgLoss) + "</span>") +
        stat("Per operazione", S.avgR !== null ? '<span class="' + cls(S.avgR) + '">' + (S.avgR > 0 ? "+" : "") + C.fmtNum(S.avgR, 2) + "R</span>" : "—", "in media") +
        stat("Discesa più grande", dd !== null ? '<span class="' + (dd > 0 ? "neg" : "") + '">' + C.fmtPct(-dd, 1) + "</span>" : "—", "dal massimo raggiunto") +
        stat("Migliore", '<span class="pos">' + C.fmtEur(n(S.best && S.best.pnl_eur), { sign: true }) + "</span>", S.best ? C.fmtPair(S.best.pair) : "") +
        stat("Peggiore", '<span class="neg">' + C.fmtEur(n(S.worst && S.worst.pnl_eur), { sign: true }) + "</span>", S.worst ? C.fmtPair(S.worst.pair) : "") +
        stat("Vinte di fila", S.maxWinStreak, "record") +
        stat("Perse di fila", S.maxLossStreak, "record") +
        "</div></div>";

      var pairs = Object.keys(S.perPair).map(function (k) { return S.perPair[k]; }).sort(function (a, b) { return b.net - a.net; });
      html += '<div class="card"><h3 class="card-title">Per strumento</h3><div class="table-wrap"><table class="tbl"><thead><tr>' +
        "<th>Strumento</th><th>Operaz.</th><th>Vinte</th><th>Risultato</th></tr></thead><tbody>" +
        pairs.map(function (q) {
          return "<tr><td><b>" + esc(C.fmtPair(q.pair)) + "</b></td><td>" + q.trades + "</td><td>" + C.fmtPct(q.winRate, 0) + "</td>" +
            '<td class="' + cls(q.net) + '">' + C.fmtEur(q.net, { sign: true }) + "</td></tr>";
        }).join("") + "</tbody></table></div></div>";
    }

    // operazioni di studio
    if (study.length) {
      var sw = study.filter(function (t) { return n(t.r_multiple) > 0; }).length;
      var sr = study.reduce(function (a, t) { return a + (n(t.r_multiple) || 0); }, 0);
      html += '<h2 class="section-title">Operazioni di studio 📝</h2><div class="card"><div class="stat-grid">' +
        stat("Operazioni", study.length) + stat("Vinte", sw) +
        stat("Risultato", '<span class="' + cls(sr) + '">' + (sr > 0 ? "+" : "") + C.fmtNum(sr, 1) + "R</span>") + "</div>" +
        '<div class="kpi-sub" style="margin-top:8px">Segnali seguiti solo sulla carta, senza soldi: soprattutto valute e metalli (su 8 anni di dati non rendevano), ' +
        "più le occasioni sugli indici che il conto non poteva prendere. Risultati in R (1R = la cifra che rischierebbe in un\'operazione).</div></div>";
    }

    // strumenti in pausa
    var paused = obj(data.state && data.state.paused_pairs);
    var pk = Object.keys(paused);
    if (pk.length) {
      html += '<h2 class="section-title">In pausa automatica</h2><div class="card">' + pk.map(function (k) {
        var p = obj(paused[k]);
        return '<div class="srow"><div><div class="srow-name">' + esc(C.fmtPair(k)) + '</div><div class="srow-sub">' + esc(p.reason || "") + "</div></div></div>";
      }).join("") + "</div>";
    }
    html += '<p class="disclaimer">Conto finto: i risultati passati non garantiscono quelli futuri.</p>';
    var fid = Object.assign({}, obj(data.state && data.state.fiducia)), fk = Object.keys(fid);
    if (fk.length) {
      var fidRow = function (p, study) {
        var f = obj(fid[p]), m = n(f.mult), w = Math.max(0, Math.min(100, (m || 0) / 1.5 * 100));
        var col = study ? "var(--muted)" : f.livello === "alta" ? "var(--green)" : f.livello === "bassa" ? "var(--red)" : "var(--accent)";
        return '<div class="fid-row"><span class="fid-name">' + esc(C.fmtPair(p)) + '</span><span class="fid-bar"><i style="width:' + w.toFixed(0) + "%;background:" + col + '"></i></span>' +
          '<span class="fid-lv" style="color:' + col + '">' + esc(f.livello || "") + (m !== null ? " ×" + C.fmtNum(m, 2) : "") + "</span></div>";
      };
      var byMult = function (a, b) { return (n(fid[b].mult) || 0) - (n(fid[a].mult) || 0); };
      var NZ = CFG.profile === "fusion" ? ["EURUSD", "GBPUSD", "AUDUSD", "USDJPY", "USDCHF"] : [];   // metodo di Nunzio: rischio fisso a metà
      NZ.forEach(function (p) { if (fid[p]) fid[p] = { mult: 0.5, livello: "fissa" }; });
      var onAcc = fk.filter(function (p) { return C.LIVE_PAIRS.indexOf(p) >= 0; }).sort(byMult);
      var onPaper = fk.filter(function (p) { return C.LIVE_PAIRS.indexOf(p) < 0; }).sort(byMult);
      html += '<h2 class="section-title">Come si sta adattando il bot</h2><div class="card">';
      if (onAcc.length) {
        html += '<div class="muted small" style="margin-bottom:8px">Sul conto: stesso rischio per i tre indici (×1). Su 8 anni dare più rischio ' +
          "a chi andava meglio non aiutava, quindi è fisso." + (NZ.length ? " Le valute, col metodo di Nunzio, rischiano la metà (×0,5)." : "") + "</div>" + onAcc.map(function (p) { return fidRow(p, false); }).join("");
      }
      if (onPaper.length) {
        html += '<details class="fid-paper"><summary class="muted small">📝 Solo sulla carta (' + onPaper.length + " strumenti, nessun soldo)</summary>" +
          '<div class="muted small" style="margin:6px 0 8px">Questi non aprono operazioni sul conto: il numero dice solo come stanno andando nelle prove sulla carta.</div>' +
          onPaper.map(function (p) { return fidRow(p, true); }).join("") + "</details>";
      }
      html += "</div>";
    }
    box.innerHTML = html;
  }
  function stat(label, value, sub) {
    return '<div class="stat"><span>' + esc(label) + "</span><b>" + value + "</b>" + (sub ? '<span>' + esc(sub) + "</span>" : "") + "</div>";
  }
  /* ================= PREZZI IN DIRETTA (widget TradingView, si aggiorna da solo in tempo reale) ================= */
  function loadLiveQuotes() {
    var box = $("liveQuotes");
    if (!box || box.getAttribute("data-on")) return;
    box.setAttribute("data-on", "1");
    var active = arr(data.settings && data.settings.coppie_attive);
    var list = (active.length ? active : C.PAIRS).filter(function (p) { return TV_SYMBOLS[p]; });
    var w = document.createElement("div");
    w.className = "tradingview-widget-container";
    w.innerHTML = '<div class="tradingview-widget-container__widget"></div>';
    var sc = document.createElement("script");
    sc.src = "https://s3.tradingview.com/external-embedding/embed-widget-market-quotes.js";
    sc.async = true;
    sc.text = JSON.stringify({
      width: "100%", height: Math.max(300, 46 * list.length + 70), locale: "it", colorTheme: "dark",
      isTransparent: true, showSymbolLogo: true,
      symbolsGroups: [{ name: "I tuoi strumenti", symbols: list.map(function (p) { return { name: TV_SYMBOLS[p], displayName: C.fmtPair(p) }; }) }]
    });
    w.appendChild(sc);
    box.appendChild(w);
  }

  /* prezzo in tempo reale (scatta a ogni movimento) delle operazioni aperte: widget TradingView,
     ricreato solo quando cambiano le operazioni aperte, così non si ricarica a ogni aggiornamento */
  function renderLiveTickers() {
    var st = data.state;
    var pairs = arr(st && st.open_positions).map(function (p) { return p.pair; }).filter(function (p, i, a) {
      return TV_SYMBOLS[p] && a.indexOf(p) === i;
    });
    ["liveTickersHome", "liveTickersOps"].forEach(function (id) {
      var box = $(id);
      if (!box) return;
      var key = pairs.join(",");
      if (box.getAttribute("data-key") === key) return;
      box.setAttribute("data-key", key);
      box.innerHTML = "";
      if (!pairs.length) return;
      var title = document.createElement("div");
      title.className = "live-tickers-title";
      title.textContent = "🔴 Prezzo in tempo reale delle operazioni aperte";
      box.appendChild(title);
      pairs.forEach(function (p) {
        var w = document.createElement("div");
        w.className = "tradingview-widget-container live-ticker";
        w.innerHTML = '<div class="tradingview-widget-container__widget"></div>';
        var sc = document.createElement("script");
        sc.src = "https://s3.tradingview.com/external-embedding/embed-widget-single-quote.js";
        sc.async = true;
        sc.text = JSON.stringify({ symbol: TV_SYMBOLS[p], width: "100%", colorTheme: "dark", isTransparent: true, locale: "it" });
        w.appendChild(sc);
        box.appendChild(w);
      });
    });
  }

  /* ================= GRAFICI (TradingView) ================= */
  function renderPairSelector() {
    var sel = $("pairSelector");
    sel.innerHTML = C.PAIRS.map(function (p) {
      return '<button type="button" role="tab" class="pair-btn' + (p === chartPair ? " active" : "") + '" data-pair="' + p + '">' + C.fmtPair(p) + "</button>";
    }).join("");
  }
  function loadTradingView() {
    if (tvLoaded) { showTvChart(); return; }
    if (tvLoading) return;
    tvLoading = true;
    $("tvFallback").hidden = true;
    var s = document.createElement("script");
    s.src = "https://s3.tradingview.com/tv.js";
    s.async = true;
    s.onload = function () { tvLoading = false; tvLoaded = !!window.TradingView; if (tvLoaded) showTvChart(); else tvFail(); };
    s.onerror = function () { tvLoading = false; s.remove(); tvFail(); };
    document.head.appendChild(s);
  }
  function tvFail() { $("tvChart").innerHTML = ""; $("tvFallback").hidden = false; }
  function showTvChart() {
    if (!window.TradingView || tvPairShown === chartPair) return;
    try {
      $("tvChart").innerHTML = "";
      $("tvFallback").hidden = true;
      /* eslint-disable no-new */
      new window.TradingView.widget({
        container_id: "tvChart",
        autosize: true,
        symbol: TV_SYMBOLS[chartPair] || "FX:EURUSD",
        interval: "60",
        timezone: "Europe/Rome",
        theme: "dark",
        style: "1",
        locale: "it",
        enable_publishing: false,
        allow_symbol_change: false,
        hide_side_toolbar: true,
        withdateranges: true,
        save_image: false,
        hide_volume: true,
        toolbar_bg: "#131823",
        backgroundColor: "#131823",
        gridColor: "rgba(38, 45, 64, 0.6)"
      });
      tvPairShown = chartPair;
    } catch (e) {
      console.error(e);
      tvFail();
    }
  }

  /* ================= IMPOSTAZIONI ================= */
  function setupSettingsForm() {
    $("sLeva").innerHTML = C.LEVERAGES.map(function (l) { return '<option value="' + l + '">1:' + l + "</option>"; }).join("");
    renderPairChecks([]);
    if (CFG.profile === "fusion" && $("pairsHelp")) $("pairsHelp").innerHTML = "Gli strumenti segnati «conto» aprono operazioni sul conto: i tre indici con le nostre regole, " +
      "le cinque valute col metodo di Nunzio. Gli altri (📝) il bot li segue solo sulla carta. Se togli la spunta, lo strumento non viene più seguito.";
    var form = $("settingsForm");
    form.addEventListener("input", onFormInput);
    form.addEventListener("change", onFormInput);
    form.addEventListener("submit", function (e) { e.preventDefault(); saveFromForm(); });
    $("resetBtn").addEventListener("click", resetAccount);
    $("ghSaveToken").addEventListener("click", connectGithub);
    renderGhStatus();
  }
  function renderPairChecks(active) {
    var paused = obj(data.state && data.state.paused_pairs);
    $("pairChecks").innerHTML = C.PAIRS.map(function (p) {
      return '<label class="pair-check"><input type="checkbox" name="pair" value="' + p + '"' + (active.indexOf(p) >= 0 ? " checked" : "") + ">" +
        "<span>" + C.fmtPair(p) + (C.LIVE_PAIRS.indexOf(p) >= 0 ? " <em class=\"on-acc\">conto</em>" : " <em class=\"on-paper\">📝</em>") +
        (paused[p] ? " <em>PAUSA AUTO</em>" : "") + "</span></label>";
    }).join("");
  }
  function onFormInput(e) {
    if (e && e.target && e.target.id === "ghToken") return;
    settingsDirty = true;
    updateCalc();
  }
  function fillForm(force) {
    if (settingsDirty && !force) { updateCalc(); return; }
    var s = C.normalizeSettings(data.settings);
    $("sCapitale").value = s.capitale_iniziale;
    var lev = C.LEVERAGES.indexOf(Number(s.leva)) >= 0 ? Number(s.leva) : 30;
    $("sLeva").value = String(lev);
    $("sRischio").value = String(Math.min(5, Math.max(0.25, Math.round(s.rischio_pct * 4) / 4)));
    $("sPausa").checked = !!s.pausa;
    $("sNotApertura").checked = !!s.notifiche_apertura;
    $("sNotChiusura").checked = !!s.notifiche_chiusura;
    $("sReport").checked = !!s.report_settimanale;
    renderPairChecks(s.coppie_attive);
    settingsDirty = false;
    updateCalc();
  }
  function readForm() {
    var pairs = [];
    Array.prototype.forEach.call(document.querySelectorAll('#pairChecks input[name="pair"]'), function (cb) { if (cb.checked) pairs.push(cb.value); });
    return {
      capitale_iniziale: Math.round(Number(String($("sCapitale").value).replace(",", ".")) * 100) / 100,
      leva: Number($("sLeva").value),
      rischio_pct: Number($("sRischio").value),
      pausa: $("sPausa").checked,
      coppie_attive: pairs,
      notifiche_apertura: $("sNotApertura").checked,
      notifiche_chiusura: $("sNotChiusura").checked,
      report_settimanale: $("sReport").checked
    };
  }
  function updateCalc() {
    var f = readForm();
    $("sRischioVal").textContent = C.fmtPctShort(f.rischio_pct);
    var cap = f.capitale_iniziale;
    var stop = 80;   // stop tipico sul DAX: il range della notte, di solito 50-120 punti
    var r = C.indexCalc({ capital: cap, riskPct: f.rischio_pct, leverage: f.leva, stopPts: stop, price: lastPrice("GER40") || 25000 });
    if (!(cap > 0)) {
      $("calcText").textContent = "Inserisci il capitale per vedere l'anteprima.";
      $("calcGrid").innerHTML = "";
      $("calcWarn").hidden = true;
      return;
    }
    $("calcText").innerHTML = "Esempio sul <b>DAX</b> con uno stop tipico di <b>" + stop + " punti</b>: il bot aprirebbe <b>" + C.fmtLots(r.lots) +
      " lotti</b> e, se va male, perderesti circa <b>" + C.fmtEur(r.riskEur) + "</b>. Il rischio vero cambia un po\' da un\'operazione all\'altra " +
      "(notte stretta o larga, e se più indici vanno nella stessa direzione lo stesso giorno il rischio viene diviso tra loro).";
    $("calcGrid").innerHTML =
      "<div><span>Lotti</span><b>" + C.fmtLots(r.lots) + "</b></div>" +
      "<div><span>Perdita se va male</span><b>" + C.fmtEur(r.riskEur) + "</b></div>" +
      "<div><span>Margine (leva 1:" + r.leverage + ")</span><b>" + C.fmtEur(r.marginEur, { noDecimals: r.marginEur >= 100 }) + "</b></div>";
    var warns = [];
    if (r.tooSmall) {
      warns.push("Capitale piccolo: anche il lotto minimo (0,01) rischia " + C.fmtEur(r.minRiskEur) + " su " + stop + " punti, più dei " +
        C.fmtEur(r.riskTarget) + " scelti (" + C.fmtPct(r.riskPctReal, 1) + " del conto invece di " + C.fmtPctShort(f.rischio_pct) +
        "). Per rispettare il rischio scelto servirebbero almeno " + C.fmtEur(r.minCapitalForRisk, { noDecimals: true }) + " di capitale.");
    }
    if (r.marginTooHigh) warns.push("Il margine richiesto supera il capitale: abbassa il rischio.");
    else if (r.marginPct > 50) warns.push("Il margine impegnato sarebbe il " + C.fmtPct(r.marginPct, 0) + " del capitale: con più posizioni aperte potresti non avere margine sufficiente.");
    if (f.rischio_pct > 2) warns.push("Rischio alto: oltre il 2% per operazione poche perdite di fila pesano molto sul conto.");
    var w = $("calcWarn");
    w.hidden = !warns.length;
    w.innerHTML = warns.map(esc).join("<br><br>");
  }

  function formMsg(type, text) {
    var m = $("formMsg");
    m.className = "form-msg " + (type || "");
    m.textContent = text || "";
  }
  function getToken() { return store.get(TOKEN_KEY); }
  function renderGhStatus() {
    var tok = getToken();
    $("ghConnect").hidden = !!tok;
    if (DEMO) {
      $("ghStatus").innerHTML = '<p class="help" style="margin:0 0 12px">Modalità demo: le impostazioni non vengono salvate su GitHub.</p>';
    } else if (tok) {
      $("ghStatus").innerHTML = '<div class="gh-ok"><span><b>Collegato</b> a ' + esc((CFG.owner || "") + "/" + (CFG.repo || "")) +
        '<br><span class="muted" style="font-size:12px">token …' + esc(tok.slice(-4)) + '</span></span>' +
        '<button type="button" class="btn btn-secondary btn-small" id="ghLogout">Scollega</button></div>';
      $("ghLogout").onclick = function () {
        if (!window.confirm("Scollegare GitHub da questo telefono?")) return;
        store.del(TOKEN_KEY);
        renderGhStatus();
        toast("GitHub scollegato");
      };
    } else {
      $("ghStatus").innerHTML = "";
    }
  }
  function ghFetch(method, path, body) {
    var headers = {
      "Accept": "application/vnd.github+json",
      "Authorization": "Bearer " + getToken(),
      "X-GitHub-Api-Version": "2022-11-28"
    };
    if (body) headers["Content-Type"] = "application/json";
    return fetchT("https://api.github.com" + path, { method: method, headers: headers, body: body ? JSON.stringify(body) : undefined, cache: "no-store", timeout: 20000 });
  }
  function repoPath() { return "/repos/" + encodeURIComponent(CFG.owner) + "/" + encodeURIComponent(CFG.repo); }
  function ghError(status, phase) {
    if (status === 401) return "Token GitHub non valido o scaduto. Scollega e incolla un nuovo token.";
    if (status === 403) return "Il token non ha il permesso di scrivere: serve \"Contents: Read and write\" sul repository " + CFG.repo + " (oppure limite di richieste raggiunto, riprova tra poco).";
    if (status === 404) return "Repository non trovato o token senza accesso a " + CFG.owner + "/" + CFG.repo + ".";
    if (status === 409 || status === 422) return "Il file è stato modificato nello stesso momento (dal bot o da Telegram). Riprova.";
    return "Errore GitHub (" + status + ") durante " + phase + ". Riprova.";
  }
  function connectGithub() {
    var tok = String($("ghToken").value || "").trim();
    if (!tok) { formMsg("err", "Incolla prima il token GitHub."); return; }
    if (!store.set(TOKEN_KEY, tok)) { formMsg("err", "Impossibile salvare il token su questo dispositivo (memoria del browser non disponibile)."); return; }
    var btn = $("ghSaveToken");
    btn.disabled = true;
    btn.textContent = "Verifico…";
    ghFetch("GET", repoPath()).then(function (r) {
      if (r.ok) {
        $("ghToken").value = "";
        renderGhStatus();
        formMsg("ok", "GitHub collegato! Ora puoi salvare le impostazioni.");
      } else {
        store.del(TOKEN_KEY);
        formMsg("err", ghError(r.status, "la verifica"));
      }
    }).catch(function () {
      // offline: teniamo il token, verrà verificato al primo salvataggio
      $("ghToken").value = "";
      renderGhStatus();
      formMsg("info", "Token salvato, ma non ho potuto verificarlo (sei offline?). Verrà controllato al primo salvataggio.");
    }).then(function () {
      btn.disabled = false;
      btn.textContent = "Collega";
    });
  }

  /* Legge settings.json dal repo (per sha e valori aggiornati), applica mutate() e scrive. Un tentativo extra in caso di conflitto. */
  function writeSettings(mutate) {
    var path = repoPath() + "/contents/data/settings.json";
    var branch = CFG.dataBranch || CFG.branch || "main";
    function attempt(n0) {
      return ghFetch("GET", path + "?ref=" + encodeURIComponent(branch)).then(function (r) {
        if (r.status === 404) return { sha: null, remote: {} };
        if (!r.ok) throw { msg: ghError(r.status, "la lettura") };
        return r.json().then(function (j) {
          var remote = {};
          try { remote = JSON.parse(C.b64DecodeUtf8(j.content || "")) || {}; } catch (e) { remote = {}; }
          return { sha: j.sha, remote: remote };
        });
      }).then(function (cur) {
        var next = mutate(C.normalizeSettings(cur.remote));
        var body = {
          message: "Impostazioni aggiornate dall'app",
          content: C.b64EncodeUtf8(JSON.stringify(next, null, 2) + "\n"),
          branch: branch
        };
        if (cur.sha) body.sha = cur.sha;
        return ghFetch("PUT", path, body).then(function (r) {
          if (r.ok) return next;
          if ((r.status === 409 || r.status === 422) && n0 < 1) return attempt(n0 + 1);
          throw { msg: ghError(r.status, "il salvataggio") };
        });
      });
    }
    return attempt(0).catch(function (e) {
      if (e && e.msg) throw e;
      throw { msg: "Connessione assente o GitHub non raggiungibile: impostazioni non salvate." };
    });
  }
  function applyForm(target, f) {
    ["capitale_iniziale", "leva", "rischio_pct", "pausa", "coppie_attive", "notifiche_apertura", "notifiche_chiusura", "report_settimanale"]
      .forEach(function (k) { target[k] = f[k]; });
    return target;
  }
  function afterSave(saved, okText) {
    data.settings = saved;
    store.set(SAVED_KEY, JSON.stringify({ t: Date.now(), settings: saved }));
    settingsDirty = false;
    formMsg("ok", okText);
    toast("Salvato");
    renderAll();
  }
  function preSaveCheck() {
    if (DEMO) { formMsg("info", "Modalità demo: le impostazioni non vengono salvate."); return false; }
    if (!CFG.owner || !CFG.repo) { formMsg("err", "config.js non è configurato (owner/repo mancanti)."); return false; }
    if (!getToken()) {
      formMsg("err", "Per salvare devi prima collegare GitHub (qui sotto).");
      var gc = $("ghToken");
      if (gc) { gc.scrollIntoView({ behavior: "smooth", block: "center" }); }
      return false;
    }
    return true;
  }
  function saveFromForm() {
    var f = readForm();
    var errs = C.validateSettings(f);
    if (errs.length) { formMsg("err", errs.join(" ")); return; }
    if (!preSaveCheck()) return;
    var btn = $("saveBtn");
    btn.disabled = true;
    btn.textContent = "Salvataggio…";
    formMsg("info", "Salvataggio su GitHub in corso…");
    writeSettings(function (remote) { return applyForm(remote, f); }).then(function (saved) {
      afterSave(saved, "Salvato! Il bot userà le nuove impostazioni entro 15 minuti.");
    }).catch(function (e) {
      formMsg("err", (e && e.msg) || "Errore sconosciuto.");
    }).then(function () {
      btn.disabled = false;
      btn.textContent = "Salva impostazioni";
    });
  }
  function resetAccount() {
    var f = readForm();
    var errs = C.validateSettings(f);
    if (errs.length) { formMsg("err", errs.join(" ")); return; }
    if (!preSaveCheck()) return;
    var ok = window.confirm("Azzerare il conto virtuale?\n\nAl prossimo giro il bot chiuderà le posizioni virtuali e il conto ripartirà da " +
      C.fmtEur(f.capitale_iniziale) + "." + (settingsDirty ? "\n\nVerranno salvate anche le modifiche non salvate qui sopra." : ""));
    if (!ok) return;
    var btn = $("resetBtn");
    btn.disabled = true;
    formMsg("info", "Invio richiesta di azzeramento…");
    writeSettings(function (remote) {
      var next = settingsDirty ? applyForm(remote, f) : remote;
      next.reset_conto = true;
      return next;
    }).then(function (saved) {
      afterSave(saved, "Richiesta inviata! Il bot azzererà il conto virtuale entro 15 minuti.");
    }).catch(function (e) {
      formMsg("err", (e && e.msg) || "Errore sconosciuto.");
    }).then(function () { btn.disabled = false; });
  }

  /* ================= pensieri del bot (scheda "Pensieri") ================= */
  function renderThoughts() {
    var box = $("thoughtsBody");
    if (!box) return;
    var st = data.state || {}, th = obj(st.thoughts);
    var ICON = { wait: "⏳", ready: "👀", done: "✅", no: "✋", open: "📈", study: "📝" };
    var lp = obj(st.last_prices);
    function row(k) {
      var x = th[k], now = lp[k] && n(lp[k].price), extra = "";
      if (now !== null && n(x.lvl) !== null && x.dir) {          // quanto manca al prezzo che farebbe scattare il segnale
        var gap = (n(x.lvl) - now) * x.dir, units = Math.abs(gap) / C.pipSize(k);
        var u = C.unitName(k), nf = units >= 10 ? Math.round(units) : Math.round(units * 10) / 10;
        extra = '<div class="th-live">Prezzo ora <b>' + esc(C.fmtPrice(now, k)) + "</b> · " + (gap > 0 ?
          "mancano " + String(nf).replace(".", ",") + " " + u + (x.dir === 1 ? " di salita" : " di discesa") :
          "è già oltre: decide la chiusura dell'ora") + "</div>";
      }
      return '<div class="th-row"><div class="th-ic">' + (ICON[x.kind] || "💭") + '</div><div class="th-body"><div class="th-top"><b>' +
        esc(C.fmtPair(k)) + '</b><span class="muted">controllato alle ' + esc(C.fmtTime(x.t)) + "</span></div><div>" + esc(x.text) + "</div>" + extra + "</div></div>";
    }
    var keys = Object.keys(th).filter(function (k) { return th[k] && th[k].text; });
    var live = C.LIVE_PAIRS.filter(function (k) { return keys.indexOf(k) >= 0; });
    var paper = keys.filter(function (k) { return C.LIVE_PAIRS.indexOf(k) < 0; });
    var html = '<div class="card"><h3 class="card-title">🧠 Cosa sto guardando adesso</h3>' +
      (live.length ? live.map(row).join("") : '<div class="muted simple-empty">Ci scrivo cosa penso alla prossima chiusura oraria del mercato (quando la borsa è chiusa resto fermo).</div>') +
      '<div class="muted th-foot">👀 aspetto · ✋ oggi non entro · ✅ fatto · 📈 operazione aperta · ⏳ sto guardando la notte. Le decisioni le prendo a ogni ora che chiude (per questo il testo cambia solo allo scoccare dell\'ora); il prezzo qui sopra invece si aggiorna di continuo.</div></div>';
    if (paper.length) html += '<div class="card"><h3 class="card-title">📝 Solo sulla carta</h3><div class="muted th-foot" style="margin:-4px 0 6px">Strumenti che seguo per studio, senza soldi sul conto.</div>' + paper.map(row).join("") + "</div>";
    var sig = arr(data.signals).slice(-20).reverse();
    html += '<div class="card"><h3 class="card-title">🗒️ Ultime decisioni</h3>' + (sig.length ? sig.map(function (g) {
      var ok = g.status === "aperto";
      return '<div class="th-row"><div class="th-ic">' + (ok ? "✅" : "✋") + '</div><div class="th-body"><div class="th-top"><b>' + esc(C.fmtPair(g.pair)) + " · " +
        (g.side === "BUY" ? "compra" : "vende") + '</b><span class="muted">' + esc(C.fmtDateTime(g.time)) + "</span></div><div>" +
        (ok ? "Aperta sul conto." : "Non aperta: " + esc(g.note || "filtro del bot")) + (g.strategy === "livelli" ? " 📐" : "") + "</div></div></div>";
    }).join("") : '<div class="muted simple-empty">Ancora nessuna decisione.</div>') + "</div>";
    box.innerHTML = html;
  }

  /* ================= navigazione ================= */
  function showTab(name, noHash) {
    if (!document.getElementById("tab-" + name)) name = "conto";
    currentTab = name;
    Array.prototype.forEach.call(document.querySelectorAll(".tab"), function (s) {
      var show = s.getAttribute("data-tab") === name;
      if (show && s.hidden) { s.classList.remove("tab-enter"); void s.offsetWidth; s.classList.add("tab-enter"); }
      s.hidden = !show;
    });
    Array.prototype.forEach.call(document.querySelectorAll(".tab-btn"), function (b) { b.classList.toggle("active", b.getAttribute("data-tab") === name); });
    if (!noHash) { try { history.replaceState(null, "", location.pathname + location.search + "#" + name); } catch (e) { /* ignora */ } }
    window.scrollTo(0, 0);
    if (name === "grafici") loadTradingView();
    if (name === "conto") drawEquityChart();     // ridisegna con la larghezza corretta
  }

  function renderTechLog() {
    var box = $("techLog");
    if (!box) return;
    var logs = arr(data.log).slice(-20).reverse();
    box.innerHTML = logs.length ? logs.map(function (l) {
      return '<div class="log-item"><span class="log-dot lv-' + esc(l.level) + '"></span><div><div>' + esc(l.msg) +
        '</div><div class="log-time">' + esc(C.fmtDateTime(l.t)) + "</div></div></div>";
    }).join("") : '<div class="muted">Nessun evento.</div>';
  }

  function renderAll() {
    renderHeader();
    try { renderTechLog(); } catch (e) { console.error(e); }
    try { renderLiveTickers(); } catch (e) { console.error(e); }
    try { renderConto(); } catch (e) { console.error(e); $("contoBody").innerHTML = emptyState("Errore di visualizzazione", "I dati del conto hanno un formato inatteso.", ICONS.clock); }
    try { renderPositions(); } catch (e) { console.error(e); }
    try { renderStats(); } catch (e) { console.error(e); }
    try { renderThoughts(); } catch (e) { console.error(e); }
    try { fillForm(false); } catch (e) { console.error(e); }
  }

  /* ================= pull to refresh ================= */
  function setupPullToRefresh() {
    var ptr = $("ptr");
    var startY = null, dist = 0, TH = 70;
    window.addEventListener("touchstart", function (e) {
      if (currentTab === "grafici" || window.scrollY > 0 || loading || e.touches.length !== 1) { startY = null; return; }
      startY = e.touches[0].clientY; dist = 0;
    }, { passive: true });
    window.addEventListener("touchmove", function (e) {
      if (startY === null) return;
      dist = (e.touches[0].clientY - startY) * 0.5;
      if (dist <= 0 || window.scrollY > 0) { ptr.style.opacity = 0; ptr.style.transform = ""; return; }
      var d = Math.min(dist, 100);
      ptr.style.opacity = Math.min(1, d / TH);
      ptr.style.transform = "translateY(" + d + "px) rotate(" + (d * 3) + "deg)";
      ptr.classList.toggle("ready", d >= TH);
    }, { passive: true });
    window.addEventListener("touchend", function () {
      if (startY === null) return;
      var go = dist >= TH;
      startY = null;
      ptr.classList.remove("ready");
      if (go) {
        ptr.classList.add("loading");
        ptr.style.transform = "translateY(70px)";
        loadAll(true).then(function () {
          ptr.classList.remove("loading");
          ptr.style.opacity = 0; ptr.style.transform = "";
        });
      } else {
        ptr.style.opacity = 0; ptr.style.transform = "";
      }
    }, { passive: true });
  }

  /* ================= avvio ================= */
  function init() {
    if (CFG.profile === "fusion") {     // secondo bot: titolo diverso e pulsante per tornare al bot base
      document.title = "Fusione · Forex Bot";
      var bn = $("brandName"); if (bn) bn.textContent = "🧬 Fusione";
      var sw = $("profileSwitch"); if (sw) { sw.textContent = "Bot base"; sw.href = "./?base"; }
    } else {
      var sw2 = $("profileSwitch"); if (sw2) sw2.href = "./";
    }
    if (DEMO) $("demoPill").hidden = false;
    if (!DEMO && (!CFG.owner || !CFG.repo)) {
      var b = $("globalBanner");
      b.className = "banner banner-err";
      b.textContent = "Configurazione mancante: imposta owner e repo in config.js.";
      b.hidden = false;
    }
    $("tabbar").addEventListener("click", function (e) {
      var b = e.target.closest(".tab-btn");
      if (b) showTab(b.getAttribute("data-tab"));
    });
    $("refreshBtn").addEventListener("click", function () { loadAll(true); });
    $("contoBody").addEventListener("click", function (e) {
      if (e.target.closest(".goto-op")) { showTab("posizioni"); return; }
      var b = e.target.closest("#eqRange button");
      if (!b) return;
      eqRange = b.getAttribute("data-r");
      store.set(RANGE_KEY, eqRange);
      Array.prototype.forEach.call(document.querySelectorAll("#eqRange button"), function (x) { x.classList.toggle("active", x === b); });
      drawEquityChart();
    });
    renderPairSelector();
    $("pairSelector").addEventListener("click", function (e) {
      var b = e.target.closest(".pair-btn");
      if (!b) return;
      chartPair = b.getAttribute("data-pair");
      store.set(PAIR_KEY, chartPair);
      renderPairSelector();
      if (tvLoaded) showTvChart(); else loadTradingView();
    });
    $("tvRetry").addEventListener("click", function () { tvPairShown = null; loadTradingView(); });
    setupSettingsForm();
    setupPullToRefresh();

    var resizeT = null;
    window.addEventListener("resize", function () {
      clearTimeout(resizeT);
      resizeT = setTimeout(function () {
        if (currentTab === "conto") drawEquityChart();
      }, 200);
    });
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible" && Date.now() - lastLoad > 30000) loadAll(false);
    });

    showTab((location.hash || "").replace("#", "") || "conto", true);
    renderAll();
    loadAll(false);
    setInterval(function () { if (document.visibilityState !== "hidden") loadAll(false); }, REFRESH_MS);
    setInterval(renderHeader, 5000);
    startLive();
    setTimeout(loadLiveQuotes, 800);

    if ("serviceWorker" in navigator) {
      window.addEventListener("load", function () {
        navigator.serviceWorker.register("sw.js").then(function (reg) {
          // controlla subito (e ogni 10 minuti) se c'è una versione nuova dell'app
          reg.update().catch(function () {});
          setInterval(function () { reg.update().catch(function () {}); }, 600000);
        }).catch(function (e) { console.warn("Service worker non registrato", e); });
        // quando la versione nuova è pronta, ricarica una volta da sola
        var reloaded = false;
        navigator.serviceWorker.addEventListener("controllerchange", function () {
          if (reloaded) return; reloaded = true; window.location.reload();
        });
      });
    }
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
