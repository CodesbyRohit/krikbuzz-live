/* Krikbuzz Live — Modular Frontend Application
 * - Incremental DOM updates (zero full-page thrash on each ball)
 * - Automatic WebSocket reconnect with exponential backoff + jitter + replay
 * - IndexedDB offline persistence + explicit offline state & last-updated time
 * - Grounded AI Ask-the-Match + Voice (EN/HI, editable transcript, TTS)
 * - Genuine Web Push subscription/unsubscribe + Service Worker safe upgrade
 * - Safe textContent rendering everywhere (zero innerHTML for user content)
 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const RUNTIME_CFG = window.KRIKBUZZ_CONFIG || {};
  const API_BASE = String(RUNTIME_CFG.apiBase || "").trim().replace(/\/+$/, "");
  const WS_BASE = String(
    RUNTIME_CFG.wsBase ||
      (API_BASE ? API_BASE.replace(/^http/i, "ws") : location.origin.replace(/^http/i, "ws"))
  )
    .trim()
    .replace(/\/+$/, "");
  const MATCH_ID = "demo";
  const API_ROOT = `/api/matches/${MATCH_ID}`;
  const apiUrl = (path) => `${API_BASE}${path.startsWith("/api/") ? path : `${API_ROOT}/${path}`}`;
  const QUICK_EMOJIS = ["🔥", "🏏", "👏", "🎉", "😱"];
  const IDB = window.KrikbuzzIDB;
  const Charts = window.KrikbuzzCharts;

  // State
  const state = {
    balls: [],
    chat: [],
    leaderboard: [],
    prevRanks: new Map(),
    summaries: [],
    user: null,
    token: localStorage.getItem("kb_token") || "",
    signupMode: false,
    ws: null,
    wsAttempts: 0,
    reconnectTimer: null,
    lastUpdatedAt: 0,
    online: navigator.onLine,
    nextBallEtaTs: null,
    simInterval: 2.3,
    myPreds: null,
    activeTab: "live",
    lastPredictionKey: "",
    renderedBallSeqs: new Map(),
    lastRenderedSeq: 0,
    lastRenderedOverDivider: "",
    toastTimer: null,
    flashTimer: null,
    countdownTimer: null,
    recognition: null,
    listening: false,
    waitingSW: null,
    pushSub: null,
    vapidKey: null,
  };

  const latestBall = () => state.balls[state.balls.length - 1] || null;

  // Safe DOM helpers
  function mk(tag, cls = "", text = "") {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text !== "" && text !== undefined && text !== null) el.textContent = String(text);
    return el;
  }

  function toast(msg, ms = 3600) {
    const el = $("toast");
    el.textContent = msg;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      el.textContent = "";
    }, ms);
  }

  function formatTime(tsMs) {
    if (!tsMs) return "—";
    try {
      return new Date(tsMs).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    } catch {
      return "—";
    }
  }

  function chipEl(b) {
    const ev = b.event;
    const c = mk("span", "chip", String(ev));
    c.dataset.v = String(ev);
    c.setAttribute("aria-label", eventLabel(ev));
    return c;
  }

  function eventLabel(ev) {
    if (ev === "W") return "Wicket";
    if (ev === "Wd") return "Wide, 1 extra";
    if (ev === "Nb") return "No-ball, 1 extra";
    if (ev === "Nb+1") return "No-ball plus 1 run";
    if (ev === "Nb+4") return "No-ball plus 4 runs";
    if (ev === "Lb1") return "Leg-bye, 1 run";
    if (ev === "B1") return "Bye, 1 run";
    if (ev === 4) return "Four runs";
    if (ev === 6) return "Six runs";
    if (ev === 0) return "Dot ball";
    return `${ev} run${ev === 1 ? "" : "s"}`;
  }

  function urlBase64ToUint8Array(base64String) {
    const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
    const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
    const raw = atob(base64);
    const out = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  // API client
  async function api(path, opts = {}) {
    const url = apiUrl(path);
    const headers = { "Content-Type": "application/json" };
    if (state.token) headers.Authorization = `Bearer ${state.token}`;
    const fetchOpts = { method: opts.method || (opts.body ? "POST" : "GET"), headers };
    if (opts.body !== undefined) fetchOpts.body = JSON.stringify(opts.body);

    const res = await fetch(url, fetchOpts);
    let data = {};
    try {
      data = await res.json();
    } catch {
      data = { error: `Request failed (${res.status})` };
    }
    if (res.status === 401 && !path.startsWith("/api/auth/") && !opts.silentAuth) {
      if (state.token) {
        clearSession(false);
      }
      openAuthDialog();
    }
    if (!res.ok) {
      const err = new Error(data.error || `HTTP ${res.status}`);
      err.status = res.status;
      err.code = data.code;
      throw err;
    }
    return data;
  }

  // Theme
  function initTheme() {
    const saved = localStorage.getItem("kb_theme");
    const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    setTheme(saved || (prefersDark ? "dark" : "light"));
    $("theme-btn").addEventListener("click", () => {
      const cur = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      setTheme(cur);
    });
  }

  function setTheme(theme) {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("kb_theme", theme);
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = theme === "dark" ? "#071915" : "#052E26";
  }

  // Auth
  function clearSession(callServer = true) {
    const tok = state.token;
    state.token = "";
    state.user = null;
    state.myPreds = null;
    localStorage.removeItem("kb_token");
    renderAccount();
    renderPredictions();
    if (callServer && tok) {
      fetch(apiUrl("/api/auth/logout"), {
        method: "POST",
        headers: { Authorization: `Bearer ${tok}` },
      }).catch(() => {});
    }
  }

  async function restoreSession() {
    if (!state.token) {
      renderAccount();
      return;
    }
    try {
      const r = await api("/api/auth/me", { silentAuth: true });
      state.user = r.user;
      renderAccount();
      loadMyPredictions();
    } catch {
      clearSession(false);
    }
  }

  function renderAccount() {
    const btn = $("account-btn");
    const simBtn = $("sim-btn");
    if (state.user) {
      btn.textContent = `${state.user.name.split(" ")[0]} · Out`;
      simBtn.hidden = state.user.role !== "admin";
    } else {
      btn.textContent = "Sign in";
      simBtn.hidden = true;
    }
  }

  function openAuthDialog() {
    const dlg = $("auth-dialog");
    if (!dlg.open) dlg.showModal();
  }

  function initAuthUI() {
    $("account-btn").addEventListener("click", () => {
      if (state.token && state.user) {
        clearSession(true);
        toast("Signed out");
      } else {
        openAuthDialog();
      }
    });
    $("auth-close").addEventListener("click", () => $("auth-dialog").close());
    $("auth-toggle").addEventListener("click", () => {
      state.signupMode = !state.signupMode;
      $("auth-name-wrap").hidden = !state.signupMode;
      $("auth-name").required = state.signupMode;
      $("auth-title").textContent = state.signupMode ? "Create account" : "Sign in";
      $("auth-toggle").textContent = state.signupMode ? "I already have an account" : "Create account";
      $("auth-error").textContent = "";
      $("auth-password").autocomplete = state.signupMode ? "new-password" : "current-password";
    });
    $("auth-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      $("auth-error").textContent = "";
      const payload = {
        email: $("auth-email").value.trim(),
        password: $("auth-password").value,
      };
      if (state.signupMode) payload.name = $("auth-name").value.trim();
      try {
        const res = await api(`/api/auth/${state.signupMode ? "signup" : "login"}`, { body: payload });
        state.token = res.token;
        state.user = res.user;
        localStorage.setItem("kb_token", res.token);
        $("auth-password").value = "";
        $("auth-dialog").close();
        renderAccount();
        loadMyPredictions();
        renderPredictions();
        renderLeaderboard();
        toast(`Signed in as ${res.user.name}`);
      } catch (err) {
        $("auth-error").textContent = err.message;
      }
    });

    $("sim-btn").addEventListener("click", async () => {
      try {
        await api("simulate", { body: {} });
        toast("Simulated next delivery");
      } catch (err) {
        toast(err.message);
      }
    });
  }

  // Navigation (Desktop Tabs + Mobile Bottom Nav)
  function initNav() {
    document.body.dataset.mobileView = "live";
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchDesktopTab(btn.dataset.tab));
    });
    document.querySelectorAll(".mnav-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const view = btn.dataset.mnav;
        document.body.dataset.mobileView = view;
        document.querySelectorAll(".mnav-btn").forEach((x) => x.classList.toggle("active", x === btn));
        if (["live", "scorecard", "analysis", "summaries"].includes(view)) {
          switchDesktopTab(view);
        }
        window.scrollTo({ top: 0, behavior: "auto" });
      });
    });

    // Sticky mini score bar when hero scrolls out of view on mobile
    const hero = document.querySelector(".hero");
    if ("IntersectionObserver" in window && hero) {
      const obs = new IntersectionObserver(
        (entries) => {
          $("mini-bar").classList.toggle("visible", !entries[0].isIntersecting);
        },
        { threshold: 0.1 }
      );
      obs.observe(hero);
    }
  }

  function switchDesktopTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".tab-btn").forEach((b) => {
      const active = b.dataset.tab === tab;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", String(active));
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      const active = p.id === `panel-${tab}`;
      p.hidden = !active;
      p.classList.toggle("active", active);
    });
    const b = latestBall();
    if (b) {
      if (tab === "scorecard") renderScorecard(b);
      if (tab === "analysis") renderAnalytics(b);
      if (tab === "summaries") renderSummaries();
    }
  }

  // Connection Status UI
  function setConnStatus(mode, text) {
    const pill = $("conn-pill");
    const mini = $("mini-status");
    const cls = mode === "live" ? "status-live" : mode === "offline" ? "status-offline" : "status-sync";
    pill.className = `status-pill ${cls}`;
    $("status-text").textContent = text;
    mini.className = `status-pill ${cls}`;
    mini.textContent = text;
    const isOffline = mode === "offline";
    $("offline-banner").hidden = !isOffline;
    if (isOffline && state.lastUpdatedAt) {
      $("offline-updated").textContent = `Last updated ${formatTime(state.lastUpdatedAt)}`;
    }
  }

  // Rendering: Hero + Over Chips + Milestone flash
  function renderHero(b, isNewBall = false) {
    if (!b) return;
    const batTeam = b.team || "IND";
    const matchInnings = b.matchInnings || (b.innings % 2 === 1 ? 1 : 2);
    const prev = b.prevInnings;

    const indScore = batTeam === "IND" ? `${b.runs}/${b.wickets} (${b.overs})` : prev && prev.team === "IND" ? `${prev.runs}/${prev.wickets} (${prev.overs})` : "Yet to bat";
    const ausScore = batTeam === "AUS" ? `${b.runs}/${b.wickets} (${b.overs})` : prev && prev.team === "AUS" ? `${prev.runs}/${prev.wickets} (${prev.overs})` : "Yet to bat";

    $("team-a-score").textContent = indScore;
    $("team-b-score").textContent = ausScore;
    $("team-a-row").classList.toggle("batting", batTeam === "IND");
    $("team-b-row").classList.toggle("batting", batTeam === "AUS");
    $("team-a-bat").hidden = batTeam !== "IND" || !!b.end;
    $("team-b-bat").hidden = batTeam !== "AUS" || !!b.end;

    const scoreEl = $("hero-score");
    scoreEl.textContent = `${batTeam} ${b.runs}/${b.wickets}`;
    $("mini-score").textContent = `${batTeam} ${b.runs}/${b.wickets}`;
    $("mini-overs").textContent = `${b.overs} ov`;
    $("hero-overs").textContent = `${b.overs} ov`;
    $("match-meta").textContent = `T20 • Match #${b.matchNumber || Math.ceil((b.innings || 1) / 2)} • Inn ${matchInnings}`;
    $("free-hit-pill").hidden = !b.freeHit;
    $("last-updated").textContent = `Updated ${formatTime(state.lastUpdatedAt || b.ts * 1000)}`;

    let ctx = "";
    if (b.result) {
      ctx = b.result;
    } else if (b.end) {
      ctx = `${batTeam} innings complete at ${b.runs}/${b.wickets} — next innings starting shortly.`;
    } else if (b.target) {
      ctx = `Target ${b.target} · Need ${b.runsNeeded} run${b.runsNeeded === 1 ? "" : "s"} from ${b.ballsRemaining} ball${b.ballsRemaining === 1 ? "" : "s"}`;
    } else {
      ctx = `${batTeam} batting first · ${b.ballsRemaining ?? Math.max(0, 120 - (b.legal || 0))} balls remaining`;
    }
    $("hero-context").textContent = ctx;

    $("m-crr").textContent = Number(b.runRate || 0).toFixed(2);
    const hasRRR = b.target !== null && b.target !== undefined && !b.end;
    $("m-rrr-wrap").hidden = !hasRRR;
    if (hasRRR) $("m-rrr").textContent = Number(b.requiredRunRate || 0).toFixed(2);
    $("m-proj-wrap").hidden = hasRRR || b.projectedScore === null || b.projectedScore === undefined;
    if (!$("m-proj-wrap").hidden) $("m-proj").textContent = `${b.projectedScore} (est.)`;
    const p = b.partnership;
    $("m-pship").textContent = p ? `${p.runs} (${p.balls})` : "—";
    $("m-phase").textContent = b.phase || "Powerplay";

    $("over-label").textContent = `Over ${b.over} (${b.overRuns || 0} runs)`;
    const overBalls = state.balls.filter((x) => x.innings === b.innings && x.over === b.over);
    $("over-chips").replaceChildren(...overBalls.map(chipEl));

    if (isNewBall) {
      scoreEl.classList.remove("bump");
      void scoreEl.offsetWidth;
      scoreEl.classList.add("bump");
      if (b.event === "W") flashBanner(`WICKET! ${b.batter} out (${b.dismissal || b.bowler})`, true);
      else if (b.event === 6) flashBanner(`SIX! ${b.batter} clears the rope`, false);
      else if (b.event === 4 || b.event === "Nb+4") flashBanner(`FOUR! Boundary by ${b.batter}`, false);
    }
  }

  function flashBanner(text, isWicket) {
    const el = $("event-flash");
    el.textContent = text;
    el.classList.toggle("is-wicket", isWicket);
    el.hidden = false;
    clearTimeout(state.flashTimer);
    state.flashTimer = setTimeout(() => {
      el.hidden = true;
    }, 3200);
  }

  // Rendering: Crease strip
  function renderCrease(b) {
    if (!b) return;
    const bs = b.batterStats || {};
    const squad = b.innings % 2 === 1
      ? ["Arjun", "Dev", "Kabir", "Raj", "Aman", "Ravi", "Jai", "Shiv", "Neel", "Ishaan", "Om"]
      : ["Max", "Finn", "Jack", "Lee", "Tom", "Dan", "Will", "Sam", "Josh", "Ben", "Pat"];
    const pair = Array.isArray(b.pair) ? b.pair : [0, 1];
    const sName = squad[pair[0]] || b.batter;
    const nsName = squad[pair[1]] || b.nonStriker;
    const sStat = bs[sName] || { runs: 0, balls: 0, sr: 0 };
    const nsStat = bs[nsName] || { runs: 0, balls: 0, sr: 0 };

    const bWrap = $("crease-batters");
    const r1 = mk("div", "crease-row");
    r1.append(mk("span", "crease-name crease-striker", sName), mk("span", "crease-stat", `${sStat.runs} (${sStat.balls}) · SR ${sStat.sr}`));
    const r2 = mk("div", "crease-row");
    r2.append(mk("span", "crease-name", nsName), mk("span", "crease-stat", `${nsStat.runs} (${nsStat.balls}) · SR ${nsStat.sr}`));
    bWrap.replaceChildren(r1, r2);

    const wWrap = $("crease-bowler");
    const wName = b.bowler || "—";
    const wStat = (b.bowlerStats || {})[wName] || { overs: "0.0", runs: 0, wickets: 0, economy: 0 };
    const wr = mk("div", "crease-row");
    wr.append(mk("span", "crease-name", `🎳 ${wName}`), mk("span", "crease-stat", `${wStat.wickets}/${wStat.runs} (${wStat.overs})`));
    const wr2 = mk("div", "crease-row");
    wr2.append(mk("span", "muted-label", "Economy"), mk("span", "crease-stat", Number(wStat.economy || 0).toFixed(2)));
    wWrap.replaceChildren(wr, wr2);
  }

  // Incremental Ball Feed Rendering (never destroys unchanged rows!)
  function createBallRow(b) {
    const row = mk("div", "ball-row");
    row.dataset.seq = String(b.seq);
    const ov = mk("span", "ball-over tabular", b.overs);
    const chip = chipEl(b);
    const body = mk("div", "ball-body");
    const txt = mk("div", "ball-text", b.commentary || `${b.batter} · ${b.event}`);
    txt.dataset.role = "commentary";
    const meta = mk("div", "ball-meta");
    const src = mk("span", `src-tag ${b.commentarySource === "ai" ? "is-ai" : ""}`, b.commentarySource === "ai" ? "AI" : "Live");
    src.dataset.role = "src";
    meta.append(src, mk("span", "tabular", `#${b.seq} · ${b.team} ${b.runs}/${b.wickets}`));
    body.append(txt, meta);
    row.append(ov, chip, body);
    return row;
  }

  function syncBallFeed() {
    const feed = $("ball-feed");
    const recent = state.balls.slice(-45).reverse();
    $("ball-count-meta").textContent = `${state.balls.length} cached balls`;
    if (!recent.length) return;

    // Remove skeletons on first real render
    if (state.renderedBallSeqs.size === 0) {
      feed.replaceChildren();
    }

    const frag = document.createDocumentFragment();
    const newSeqs = [];
    for (const b of recent) {
      if (state.renderedBallSeqs.has(b.seq)) break;
      newSeqs.push(b);
    }

    if (newSeqs.length === recent.length && state.renderedBallSeqs.size > 0) {
      // Full reset (e.g. jump after long reconnect)
      feed.replaceChildren();
      state.renderedBallSeqs.clear();
    }

    for (const b of newSeqs) {
      if (b.done) {
        const div = mk("div", "over-divider");
        div.append(
          mk("span", "", `End of Over ${b.over} · ${b.bowler || ""}`),
          mk("span", "tabular", `${b.overRuns} runs · ${b.team} ${b.runs}/${b.wickets}`)
        );
        frag.append(div);
      }
      const row = createBallRow(b);
      state.renderedBallSeqs.set(b.seq, row);
      frag.append(row);
    }
    if (frag.childNodes.length) {
      feed.prepend(frag);
      // Trim excess DOM nodes
      while (feed.children.length > 75) {
        const last = feed.lastElementChild;
        if (last && last.dataset && last.dataset.seq) {
          state.renderedBallSeqs.delete(Number(last.dataset.seq));
        }
        feed.removeChild(last);
      }
    }
  }

  function updateCommentaryInDOM(seq, text, source) {
    const row = state.renderedBallSeqs.get(seq);
    if (!row) return;
    const txt = row.querySelector('[data-role="commentary"]');
    if (txt) txt.textContent = text;
    const src = row.querySelector('[data-role="src"]');
    if (src && source === "ai") {
      src.textContent = "AI";
      src.classList.add("is-ai");
    }
  }

  // Rendering: Scorecard
  function renderScorecard(b) {
    if (!b) return;
    $("sc-batting-title").textContent = `${b.teamName || b.team} batting`;
    $("sc-total").textContent = `${b.runs}/${b.wickets} (${b.overs} ov)`;

    const batters = Object.values(b.batterStats || {}).sort((a, c) => (a.order || 99) - (c.order || 99));
    const batBody = $("sc-batters-body");
    batBody.replaceChildren(
      ...batters.map((p) => {
        const tr = mk("tr");
        const nameTd = mk("td", "batter-cell");
        nameTd.append(mk("strong", "", p.name + (p.out ? "" : "*")), mk("small", "", p.dismissal || "not out"));
        tr.append(
          nameTd,
          mk("td", "num", p.runs),
          mk("td", "num", p.balls),
          mk("td", "num", p.fours),
          mk("td", "num", p.sixes),
          mk("td", "num", Number(p.sr || 0).toFixed(1))
        );
        return tr;
      })
    );

    const ex = b.extras || { total: 0, wides: 0, noballs: 0, legbyes: 0, byes: 0 };
    $("sc-extras").textContent = `Extras: ${ex.total} (Wd ${ex.wides}, Nb ${ex.noballs}, Lb ${ex.legbyes}, B ${ex.byes})`;

    const bowlers = Object.values(b.bowlerStats || {}).filter((w) => w.legal > 0 || w.runs > 0);
    $("sc-bowlers-body").replaceChildren(
      ...bowlers.map((w) => {
        const tr = mk("tr");
        tr.append(
          mk("td", "", w.name),
          mk("td", "num", w.overs),
          mk("td", "num", w.maidens || 0),
          mk("td", "num", w.runs),
          mk("td", "num", w.wickets),
          mk("td", "num", Number(w.economy || 0).toFixed(2))
        );
        return tr;
      })
    );

    if (Charts) Charts.wicketTimeline($("sc-fow"), b);

    const prev = b.prevInnings;
    $("prev-inn-card").hidden = !prev;
    if (prev) {
      $("prev-inn-title").textContent = `Previous innings · ${prev.team}`;
      $("prev-inn-score").textContent = `${prev.runs}/${prev.wickets} (${prev.overs} ov, RR ${prev.runRate})`;
      $("prev-inn-batters").replaceChildren(
        ...(prev.topBatters || []).map((p) => {
          const tr = mk("tr");
          tr.append(mk("td", "", p.name), mk("td", "num", p.runs), mk("td", "num", p.balls), mk("td", "num", Number(p.sr || 0).toFixed(1)));
          return tr;
        })
      );
      $("prev-inn-bowlers").replaceChildren(
        ...(prev.topBowlers || []).map((w) => {
          const tr = mk("tr");
          tr.append(mk("td", "", w.name), mk("td", "num", w.overs), mk("td", "num", w.runs), mk("td", "num", w.wickets), mk("td", "num", Number(w.economy || 0).toFixed(2)));
          return tr;
        })
      );
    }
  }

  // Rendering: Analytics
  function renderAnalytics(b) {
    if (!b || !Charts) return;
    Charts.runsPerOver($("chart-rpo"), b);
    Charts.wormChart($("chart-worm"), b);
    Charts.runRateChart($("chart-rr"), b);
    Charts.momentumChart($("chart-mom"), b);
    Charts.boundaryBreakdown($("chart-dist"), b, state.balls);
    Charts.wicketTimeline($("chart-wkts"), b);
    Charts.batterBars($("chart-batters"), b);
    Charts.partnershipBars($("chart-pships"), b);
  }

  // Rendering: Summaries
  function renderSummaries() {
    const wrap = $("summaries-list");
    if (!state.summaries.length) {
      wrap.replaceChildren(mk("p", "empty-msg", "Summaries are generated automatically when an innings concludes."));
      return;
    }
    wrap.replaceChildren(
      ...state.summaries.map((s) => {
        const card = mk("div", "summary-card");
        const head = mk("div", "card-head");
        head.append(
          mk("h3", "", `${s.finalScore || s.team}`),
          mk("span", `src-tag ${s.source === "ai" ? "is-ai" : ""}`, s.source === "ai" ? "AI" : "Verified")
        );
        card.append(head, mk("p", "", s.narrative || ""));
        const ul = mk("ul", "summary-highlights");
        (s.highlights || []).forEach((h) => {
          const li = mk("li", "");
          li.append(document.createTextNode(h.text + " "), mk("span", "seq-pill tabular", `#${h.seq}`));
          ul.append(li);
        });
        card.append(ul);
        return card;
      })
    );
  }

  // Rendering: Predictions + Countdown + Personal Stats
  function upcomingOver(b) {
    if (!b) return [1, 1];
    return b.end || b.over >= 20 ? [b.innings + 1, 1] : [b.innings, b.over + 1];
  }

  function renderPredictions() {
    const b = latestBall();
    if (!b) return;
    const [innings, over] = upcomingOver(b);
    const key = `${state.user ? state.user.email : "anon"}/${innings}/${over}`;
    $("pred-title").textContent = `Over ${over} · Runs?`;

    const existing = state.myPreds && state.myPreds.history
      ? state.myPreds.history.find((h) => h.innings === innings && h.over === over)
      : null;
    const localSel = existing ? existing.bucket : localStorage.getItem(`kb_pick_${key}`);

    const pill = $("pred-lock-pill");
    if (localSel) {
      pill.className = "badge badge-locked";
      pill.textContent = `Picked ${localSel}`;
    } else if (!state.user) {
      pill.className = "badge badge-subtle";
      pill.textContent = "Sign in to pick";
    } else {
      pill.className = "badge badge-open";
      pill.textContent = "Open";
    }

    if (state.lastPredictionKey !== key || $("pred-options").children.length === 0) {
      state.lastPredictionKey = key;
      $("pred-options").replaceChildren(
        ...["0-5", "6-10", "11+"].map((bucket) => {
          const btn = mk("button", "pred-btn", bucket);
          btn.type = "button";
          btn.dataset.bucket = bucket;
          btn.addEventListener("click", () => submitPrediction(innings, over, bucket, key));
          return btn;
        })
      );
    }

    $("pred-options").querySelectorAll(".pred-btn").forEach((btn) => {
      const isSel = btn.dataset.bucket === localSel;
      btn.classList.toggle("selected", isSel);
      btn.disabled = !!localSel;
    });

    // Personal stats
    const pBox = $("pred-personal");
    if (state.user && state.myPreds) {
      pBox.hidden = false;
      $("p-pts").textContent = String(state.myPreds.points || 0);
      $("p-rank").textContent = state.myPreds.rank ? `#${state.myPreds.rank}` : "—";
      $("p-acc").textContent = `${state.myPreds.accuracy || 0}%`;
      $("p-streak").textContent = String(state.myPreds.streak || 0);

      const lastScored = (state.myPreds.history || []).find((h) => h.points !== null);
      const lastEl = $("pred-last");
      if (lastScored) {
        lastEl.hidden = false;
        const label = lastScored.points === 10 ? "Exact (+10)" : lastScored.points === 3 ? "Adjacent (+3)" : "Miss (0)";
        lastEl.textContent = `Last result: Over ${lastScored.over} (${lastScored.actualRuns}r) · Pick ${lastScored.bucket} → ${label}`;
      } else {
        lastEl.hidden = true;
      }
    } else {
      pBox.hidden = true;
      $("pred-last").hidden = true;
    }
  }

  async function submitPrediction(innings, over, bucket, key) {
    const fb = $("pred-feedback");
    fb.className = "inline-feedback";
    fb.textContent = "";
    try {
      await api("predictions", { body: { innings, over, bucket } });
      localStorage.setItem(`kb_pick_${key}`, bucket);
      fb.textContent = `Locked ${bucket} for Over ${over}`;
      toast(`Prediction locked: ${bucket}`);
      await loadMyPredictions();
      api("leaderboard", { silentAuth: true })
        .then((r) => {
          if (r.leaderboard) {
            state.leaderboard = r.leaderboard;
            renderLeaderboard();
          }
        })
        .catch(() => {});
      renderPredictions();
    } catch (err) {
      fb.className = "inline-feedback err";
      fb.textContent = err.message;
      toast(err.message);
    }
  }

  async function loadMyPredictions() {
    if (!state.token) return;
    try {
      state.myPreds = await api("predictions/me", { silentAuth: true });
      renderPredictions();
    } catch {
      /* ignore */
    }
  }

  function startCountdownLoop() {
    clearInterval(state.countdownTimer);
    state.countdownTimer = setInterval(() => {
      const wrap = $("pred-countdown-wrap");
      if (!state.nextBallEtaTs || !state.online) {
        wrap.hidden = true;
        return;
      }
      const rem = Math.max(0, state.nextBallEtaTs - Date.now() / 1000);
      wrap.hidden = false;
      const pct = Math.min(100, (rem / Math.max(0.5, state.simInterval)) * 100);
      $("pred-countdown-fill").style.width = `${pct.toFixed(1)}%`;
      $("pred-countdown-text").textContent = rem > 0.05 ? `Next delivery in ${rem.toFixed(1)}s` : "Delivery due…";
    }, 200);
  }

  // Rendering: Leaderboard (top 10 with rank delta)
  function renderLeaderboard() {
    const list = state.leaderboard.slice(0, 10);
    $("lb-count").textContent = state.leaderboard.length ? `${state.leaderboard.length} player${state.leaderboard.length === 1 ? "" : "s"}` : "";
    const wrap = $("leaderboard-list");
    if (!list.length) {
      wrap.replaceChildren(mk("p", "empty-msg", "No predictions yet. Pick the next over to climb the board."));
      return;
    }
    const nextRanks = new Map();
    wrap.replaceChildren(
      ...list.map((entry, idx) => {
        const rank = entry.rank || idx + 1;
        const id = entry.userId || entry.name;
        nextRanks.set(id, rank);
        const prevR = state.prevRanks.get(id);
        const arrow = prevR && prevR !== rank ? (rank < prevR ? " ↑" : " ↓") : "";
        const isMe = state.user && entry.userId && entry.userId === state.user.id;
        const row = mk("div", `lb-row ${isMe ? "is-me" : ""}`);
        const rk = mk("span", "lb-rank", `#${rank}${arrow}`);
        const nm = mk("div", "");
        nm.append(mk("span", "lb-name", entry.name));
        if (entry.scored > 0) {
          nm.append(mk("small", "lb-sub", `${entry.exact} exact · ${entry.adjacent} adj · ${entry.accuracy}%`));
        }
        row.append(rk, nm, mk("span", "lb-pts", `${entry.points} pts`));
        return row;
      })
    );
    state.prevRanks = nextRanks;
  }

  // Rendering: Fan Chat + Emoji Reactions + Client Dedup
  function mergeChat(messages) {
    const map = new Map(state.chat.map((m) => [m.id, m]));
    for (const m of messages) {
      if (m && m.id !== undefined) map.set(m.id, { ...map.get(m.id), ...m });
    }
    state.chat = [...map.values()].sort((a, b) => a.id - b.id).slice(-50);
    renderChat();
  }

  function renderChat() {
    const box = $("chat-messages");
    if (!state.chat.length) {
      box.replaceChildren(mk("p", "empty-msg", "Be the first fan to cheer!"));
      return;
    }
    const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
    box.replaceChildren(
      ...state.chat.map((m) => {
        const el = mk("div", "chat-msg");
        el.dataset.msgId = String(m.id);
        const head = mk("div", "chat-msg-head");
        head.append(mk("strong", "", m.name), mk("time", "", m.ts ? formatTime(m.ts * 1000) : ""));
        const txt = mk("div", "chat-msg-text", m.text);
        const reacts = mk("div", "chat-reactions");
        const rMap = m.reactions || {};
        QUICK_EMOJIS.forEach((em) => {
          const count = rMap[em] || 0;
          const btn = mk("button", `react-btn ${count > 0 ? "active" : ""}`, count > 0 ? `${em} ${count}` : em);
          btn.type = "button";
          btn.setAttribute("aria-label", `React ${em} to ${m.name}'s message`);
          btn.addEventListener("click", () => toggleReaction(m.id, em));
          reacts.append(btn);
        });
        el.append(head, txt, reacts);
        return el;
      })
    );
    if (nearBottom) box.scrollTop = box.scrollHeight;
  }

  async function toggleReaction(msgId, emoji) {
    try {
      const r = await api(`chat/${msgId}/react`, { body: { emoji } });
      const msg = state.chat.find((m) => m.id === msgId);
      if (msg && r.reactions) {
        msg.reactions = r.reactions;
        renderChat();
      }
    } catch (err) {
      toast(err.message);
    }
  }

  function initChatUI() {
    document.querySelectorAll(".cheer-chip").forEach((btn) => {
      btn.addEventListener("click", () => sendChat(btn.dataset.cheer));
    });
    $("chat-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const input = $("chat-input");
      const val = input.value.trim();
      if (!val) return;
      sendChat(val, () => {
        input.value = "";
      });
    });
  }

  async function sendChat(text, onOk) {
    const fb = $("chat-feedback");
    fb.textContent = "";
    const clientMsgId = `c-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    try {
      const msg = await api("chat", { body: { text, clientMsgId } });
      mergeChat([msg]);
      if (onOk) onOk();
    } catch (err) {
      fb.textContent = err.message;
      toast(err.message);
    }
  }

  // Ask the Match + Voice + TTS
  function initAskAndVoice() {
    document.querySelectorAll(".prompt-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("ask-input").value = btn.dataset.q;
        submitAsk(btn.dataset.q);
      });
    });
    $("ask-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const q = $("ask-input").value.trim() || $("ask-input").placeholder;
      submitAsk(q);
    });

    // TTS playback
    const hasTTS = "speechSynthesis" in window;
    $("tts-btn").addEventListener("click", () => {
      if (!hasTTS) return;
      if (window.speechSynthesis.speaking) {
        window.speechSynthesis.cancel();
        $("tts-btn").textContent = "Listen";
        return;
      }
      const text = $("answer-text").textContent;
      if (!text) return;
      const utt = new SpeechSynthesisUtterance(text);
      utt.lang = $("voice-lang").value || "en-IN";
      utt.onend = () => { $("tts-btn").textContent = "Listen"; };
      utt.onerror = () => { $("tts-btn").textContent = "Listen"; };
      $("tts-btn").textContent = "Stop";
      window.speechSynthesis.speak(utt);
    });

    // Voice SpeechRecognition
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    $("voice-open-btn").addEventListener("click", () => {
      const panel = $("voice-panel");
      panel.hidden = !panel.hidden;
      if (!SpeechRec) {
        $("voice-status").textContent = "Speech recognition unsupported";
        $("voice-listen-btn").disabled = true;
        $("voice-fallback").hidden = false;
        $("voice-fallback").textContent = "Your browser does not support Web Speech API. You can still type or paste a question above.";
      }
    });

    $("voice-cancel-btn").addEventListener("click", () => {
      stopListening();
      $("voice-transcript").value = "";
      $("voice-panel").hidden = true;
    });

    $("voice-submit-btn").addEventListener("click", () => {
      stopListening();
      const q = $("voice-transcript").value.trim();
      if (!q) {
        toast("Speak or type a question first");
        return;
      }
      $("ask-input").value = q;
      $("voice-panel").hidden = true;
      submitAsk(q);
    });

    $("voice-listen-btn").addEventListener("click", () => {
      if (!SpeechRec) return;
      if (state.listening) {
        stopListening();
        return;
      }
      try {
        const rec = new SpeechRec();
        rec.lang = $("voice-lang").value || "en-IN";
        rec.interimResults = true;
        rec.continuous = false;
        rec.maxAlternatives = 1;
        state.recognition = rec;
        state.listening = true;
        $("voice-status").textContent = "Listening… speak now";
        $("voice-status").classList.add("listening");
        $("voice-listen-btn").textContent = "Stop";

        rec.onresult = (ev) => {
          let text = "";
          for (let i = 0; i < ev.results.length; i++) {
            text += ev.results[i][0].transcript;
          }
          $("voice-transcript").value = text.trim();
        };
        rec.onerror = (ev) => {
          const msg = ev.error === "not-allowed"
            ? "Microphone permission denied. Allow mic access or type your question."
            : "Could not capture speech. Try again or edit the text box.";
          $("voice-status").textContent = msg;
          stopListening(false);
        };
        rec.onend = () => {
          stopListening(true);
        };
        rec.start();
      } catch {
        $("voice-status").textContent = "Voice unavailable. Type your question instead.";
        stopListening(false);
      }
    });
  }

  function stopListening(resetLabel = true) {
    state.listening = false;
    $("voice-status").classList.remove("listening");
    $("voice-listen-btn").textContent = "Start";
    if (resetLabel && $("voice-transcript").value.trim()) {
      $("voice-status").textContent = "Review transcript and click Submit";
    } else if (resetLabel) {
      $("voice-status").textContent = "Ready to listen";
    }
    if (state.recognition) {
      try { state.recognition.stop(); } catch { /* ignore */ }
      state.recognition = null;
    }
  }

  async function submitAsk(question) {
    if (!question) return;
    try {
      const r = await api("ask", { body: { question } });
      $("answer-box").hidden = false;
      $("answer-text").textContent = r.answer;
      $("answer-seq").textContent = `seq #${r.seq}`;
      $("answer-source").textContent = r.refused ? "Guardrail" : (r.source === "ai" ? "AI + Verified" : "Verified Data");
      $("tts-btn").hidden = !("speechSynthesis" in window);
      $("tts-btn").textContent = "Listen";
    } catch (err) {
      toast(err.message);
    }
  }

  // Genuine Web Push Notifications UI
  function initPushUI() {
    $("push-btn").addEventListener("click", async () => {
      $("push-dialog").showModal();
      await refreshPushState();
    });
    $("push-close").addEventListener("click", () => $("push-dialog").close());
    $("push-subscribe-btn").addEventListener("click", subscribePush);
    $("push-unsub-btn").addEventListener("click", unsubscribePush);
  }

  async function refreshPushState() {
    const label = $("push-state");
    if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
      label.textContent = "Web Push is not supported in this browser.";
      $("push-subscribe-btn").disabled = true;
      return;
    }
    try {
      const reg = await navigator.serviceWorker.ready;
      const sub = await reg.pushManager.getSubscription();
      state.pushSub = sub;
      $("push-dot").hidden = !sub;
      $("push-unsub-btn").hidden = !sub;
      $("push-subscribe-btn").textContent = sub ? "Update preferences" : "Enable alerts";
      if (sub) label.textContent = `Subscribed (permission: ${Notification.permission})`;
      else if (Notification.permission === "denied") label.textContent = "Notifications blocked in browser settings.";
      else label.textContent = "Not subscribed yet. Click Enable alerts to opt in.";
    } catch {
      label.textContent = "Service worker initializing… try again in a moment.";
    }
  }

  async function subscribePush() {
    try {
      const perm = await Notification.requestPermission();
      if (perm !== "granted") {
        toast("Notification permission denied");
        await refreshPushState();
        return;
      }
      const keyRes = await api("/api/push/vapid-public-key", { silentAuth: true });
      if (!keyRes.enabled || !keyRes.publicKey) {
        toast("Push service not enabled on server");
        return;
      }
      const reg = await navigator.serviceWorker.ready;
      const sub = await reg.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: urlBase64ToUint8Array(keyRes.publicKey),
      });
      const jsonSub = sub.toJSON();
      await api("/api/push/subscribe", {
        body: {
          endpoint: jsonSub.endpoint,
          keys: jsonSub.keys,
          matchId: MATCH_ID,
          notifyWickets: $("push-wickets").checked,
          notifyInnings: $("push-innings").checked,
        },
        silentAuth: true,
      });
      state.pushSub = sub;
      await refreshPushState();
      toast("Wicket push alerts enabled");
    } catch (err) {
      toast(err.message || "Could not enable push alerts");
    }
  }

  async function unsubscribePush() {
    try {
      if (state.pushSub) {
        const ep = state.pushSub.endpoint;
        await state.pushSub.unsubscribe();
        await fetch(apiUrl("/api/push/subscribe"), {
          method: "DELETE",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ endpoint: ep }),
        });
        state.pushSub = null;
      }
      await refreshPushState();
      toast("Push alerts unsubscribed");
    } catch {
      toast("Failed to unsubscribe");
    }
  }

  // Service Worker registration with safe update prompt
  function initServiceWorker() {
    if (!("serviceWorker" in navigator)) return;
    navigator.serviceWorker.register("/sw.js").then((reg) => {
      if (reg.waiting) showUpdateBanner(reg.waiting);
      reg.addEventListener("updatefound", () => {
        const nw = reg.installing;
        if (!nw) return;
        nw.addEventListener("statechange", () => {
          if (nw.state === "installed" && navigator.serviceWorker.controller) {
            showUpdateBanner(nw);
          }
        });
      });
    }).catch(() => {});

    let refreshing = false;
    navigator.serviceWorker.addEventListener("controllerchange", () => {
      if (!refreshing) {
        refreshing = true;
        window.location.reload();
      }
    });

    $("sw-reload").addEventListener("click", () => {
      if (state.waitingSW) state.waitingSW.postMessage({ type: "SKIP_WAITING" });
    });
  }

  function showUpdateBanner(worker) {
    state.waitingSW = worker;
    $("sw-banner").hidden = false;
  }

  // Apply new ball & persist to IndexedDB
  let rafQueued = false;
  function scheduleRender(isNewBall = false) {
    if (rafQueued) return;
    rafQueued = true;
    requestAnimationFrame(() => {
      rafQueued = false;
      const b = latestBall();
      if (!b) return;
      renderHero(b, isNewBall);
      renderCrease(b);
      syncBallFeed();
      renderPredictions();
      if (state.activeTab === "scorecard") renderScorecard(b);
      if (state.activeTab === "analysis") renderAnalytics(b);
    });
  }

  function ingestBall(ball, isLive = true) {
    if (!ball || typeof ball.seq !== "number") return;
    const prev = latestBall();
    if (prev && ball.seq <= prev.seq) return;
    state.balls.push(ball);
    if (state.balls.length > 260) state.balls = state.balls.slice(-240);
    state.lastUpdatedAt = Date.now();
    if (ball.nextBallEtaTs) state.nextBallEtaTs = ball.nextBallEtaTs;
    if (IDB) {
      IDB.putBalls([ball]);
      if (ball.seq % 30 === 0) IDB.pruneBalls(260);
    }
    scheduleRender(isLive);
  }

  // Hydration + Realtime WebSocket (backoff + jitter + ordered replay)
  async function hydrateFromCache() {
    if (!IDB) return;
    const cached = await IDB.loadAllBalls(240);
    const snap = await IDB.getKV("snapshot");
    if (cached.length) {
      state.balls = cached;
      state.lastUpdatedAt = (snap && snap.lastUpdatedAt) || Date.now();
      scheduleRender(false);
    }
    const lb = await IDB.getKV("leaderboard");
    if (lb && Array.isArray(lb.value)) {
      state.leaderboard = lb.value;
      renderLeaderboard();
    }
    const ch = await IDB.getKV("chat");
    if (ch && Array.isArray(ch.value)) {
      state.chat = ch.value;
      renderChat();
    }
  }

  async function refreshSideData() {
    try {
      const [chatR, lbR, sumR] = await Promise.all([
        api("chat", { silentAuth: true }),
        api("leaderboard", { silentAuth: true }),
        api("summaries", { silentAuth: true }),
      ]);
      if (chatR.chat) {
        mergeChat(chatR.chat);
        if (IDB) IDB.setKV("chat", state.chat);
      }
      if (lbR.leaderboard) {
        state.leaderboard = lbR.leaderboard;
        renderLeaderboard();
        if (IDB) IDB.setKV("leaderboard", lbR.leaderboard);
      }
      if (sumR.summaries) {
        state.summaries = sumR.summaries;
        if (state.activeTab === "summaries") renderSummaries();
      }
    } catch {
      /* offline or transient */
    }
  }

  async function connectWS() {
    clearTimeout(state.reconnectTimer);
    if (!navigator.onLine) {
      state.online = false;
      setConnStatus("offline", "Offline");
      return;
    }
    try {
      setConnStatus("sync", "Syncing…");
      // Catch up initial snapshot or missed gap via HTTP if needed
      if (!latestBall()) {
        const meta = await api("/api/matches", { silentAuth: true });
        const m = meta.matches && meta.matches[0];
        if (m) {
          state.simInterval = m.simIntervalSeconds || 2.3;
          state.nextBallEtaTs = m.nextBallEtaTs || null;
          if (m.score) {
            const since = Math.max(0, m.score.seq - 120);
            const r = await api(`balls?since=${since}`, { silentAuth: true });
            state.balls = r.balls || [];
            if (IDB) IDB.putBalls(state.balls);
            state.lastUpdatedAt = Date.now();
            scheduleRender(false);
          }
        }
      }

      const sinceSeq = latestBall() ? latestBall().seq : 0;
      const wsUrl = `${WS_BASE}/ws?matchId=${MATCH_ID}&since=${sinceSeq}`;
      const ws = new WebSocket(wsUrl);
      state.ws = ws;

      ws.onopen = () => {
        state.wsAttempts = 0;
        state.online = true;
        setConnStatus("live", "LIVE");
        refreshSideData();
        if (state.token) loadMyPredictions();
      };

      ws.onmessage = (ev) => {
        let msg;
        try {
          msg = JSON.parse(ev.data);
        } catch {
          return;
        }
        if (msg.type === "ball") {
          const cur = latestBall();
          if (cur && msg.seq > cur.seq + 1) {
            // Gap detected client-side — close to trigger clean ordered replay
            ws.close();
            return;
          }
          ingestBall(msg, true);
        } else if (msg.type === "commentary") {
          const b = state.balls.find((x) => x.seq === msg.seq);
          if (b) {
            b.commentary = msg.commentary;
            b.commentarySource = msg.commentarySource || "ai";
            if (IDB) IDB.putBalls([b]);
          }
          updateCommentaryInDOM(msg.seq, msg.commentary, msg.commentarySource);
        } else if (msg.type === "chat") {
          mergeChat([msg]);
        } else if (msg.type === "reaction") {
          const m = state.chat.find((x) => x.id === msg.messageId);
          if (m) {
            m.reactions = msg.reactions;
            renderChat();
          }
        } else if (msg.type === "leaderboard") {
          state.leaderboard = msg.leaderboard || [];
          renderLeaderboard();
          if (IDB) IDB.setKV("leaderboard", state.leaderboard);
          if (state.token) loadMyPredictions();
        } else if (msg.type === "innings_summary") {
          if (msg.summary) {
            state.summaries = [
              { innings: msg.innings, team: msg.team, ...msg.summary },
              ...state.summaries.filter((s) => s.innings !== msg.innings),
            ];
            if (state.activeTab === "summaries") renderSummaries();
          }
        }
      };

      ws.onclose = () => {
        state.ws = null;
        scheduleReconnect();
      };
      ws.onerror = () => {
        try { ws.close(); } catch { /* ignore */ }
      };
    } catch {
      scheduleReconnect();
    }
  }

  function scheduleReconnect() {
    clearTimeout(state.reconnectTimer);
    if (!navigator.onLine) {
      state.online = false;
      setConnStatus("offline", "Offline");
      return;
    }
    const base = Math.min(1000 * Math.pow(1.6, state.wsAttempts), 15000);
    const jitter = Math.random() * 500;
    state.wsAttempts += 1;
    setConnStatus("offline", "Reconnecting…");
    state.reconnectTimer = setTimeout(connectWS, base + jitter);
  }

  // Network listeners
  window.addEventListener("online", () => {
    state.online = true;
    state.wsAttempts = 0;
    toast("Back online — syncing missed deliveries");
    connectWS();
  });
  window.addEventListener("offline", () => {
    state.online = false;
    setConnStatus("offline", "Offline");
  });

  // Boot
  async function boot() {
    initTheme();
    initNav();
    initAuthUI();
    initChatUI();
    initAskAndVoice();
    initPushUI();
    initServiceWorker();
    startCountdownLoop();

    await hydrateFromCache();
    await restoreSession();
    connectWS();
  }

  boot();
})();
