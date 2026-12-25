const $ = (id) => document.getElementById(id),
  store = localStorage,
  root = "/api/matches/demo/";
let balls = JSON.parse(store.cache || "[]"),
  timer,
  signup = false,
  history = [],
  online = false;
const latest = () => balls.at(-1);
function toast(s) {
  $("toast").textContent = s;
  clearTimeout(timer);
  timer = setTimeout(() => ($("toast").textContent = ""), 4000);
}
async function api(path, data) {
  const res = await fetch(path.startsWith("/") ? path : root + path, {
    method: data ? "POST" : "GET",
    headers: {
      Authorization: "Bearer " + (store.token || ""),
      "Content-Type": "application/json",
    },
    body: JSON.stringify(data),
  });
  if (res.status === 401 && !path.startsWith("/")) {
    $("modal").showModal();
  }
  const obj = await res.json();
  if (!res.ok) throw Error(obj.error);
  return obj;
}
function account() {
  $("account").textContent = store.token ? "Sign out" : "Sign in";
}
account();
$("account").onclick = () => {
  if (store.token) {
    delete store.token;
    account();
    draw();
  } else $("modal").showModal();
};
$("toggle").onclick = () => {
  signup = !signup;
  $("login")[0].hidden = !signup;
  $("login")[0].required = signup;
  $("title").textContent = signup ? "Create account" : "Sign in";
  $("toggle").textContent = signup ? "Sign in" : "Create account";
  $("error").textContent = "";
};
$("login").onsubmit = async (e) => {
  e.preventDefault();
  let [n, m, p] = e.target;
  try {
    let r = await api("/api/auth/" + (signup ? "signup" : "login"), {
      name: n.value,
      email: m.value,
      password: p.value,
    });
    store.token = r.token;
    store.email = r.user.email;
    account();
    $("modal").close();
    p.value = "";
    draw();
    toast("Signed in as " + r.user.name);
  } catch (err) {
    $("error").textContent = err.message;
  }
};
function node(s, cls = "", tag = "div") {
  let el = document.createElement(tag);
  el.className = cls;
  el.textContent = s;
  return el;
}
function chip(b) {
  let v = node(b.event, "chip");
  v.dataset.v = b.event;
  return v;
}
function draw() {
  let b = latest();
  if (!b) return;
  store.cache = JSON.stringify(balls);
  $("score").textContent = b.team + " " + b.runs + "/" + b.wickets;
  $("details").textContent =
    b.overs +
    " ov  ·  CRR " +
    b.runRate.toFixed(2) +
    "  ·  " +
    (b.end ? "Innings over" : b.target ? "Target " + b.target : "vs AUS");
  $("chips").replaceChildren(
    ...balls
      .filter((x) => x.innings === b.innings && x.over === b.over)
      .map(chip),
  );
  $("feeds").replaceChildren(
    ...balls
      .slice(-30)
      .reverse()
      .map((x) => {
        let row = node("", "row feed");
        row.append(node(x.overs, "", "time"), chip(x), node(x.commentary));
        return row;
      }),
  );
  const [innings, over] =
    b.end || b.over === 20 ? [b.innings + 1, 1] : [b.innings, b.over + 1];
  const key = [store.email, innings, over].join("/");
  $("prediction").textContent = "Over " + over + " · How many runs?";
  if ($("options").dataset.key === key) return;
  $("options").dataset.key = key;
  $("options").replaceChildren(
    ...["0-5", "6-10", "11+"].map((bucket) => {
      let btn = node(bucket, store[key] === bucket ? "selected" : "", "button");
      btn.onclick = async () => {
        try {
          await api("predictions", { innings, over, bucket });
          store[key] = bucket;
          btn.className = "selected";
          toast("Prediction locked");
        } catch (e) {
          toast(e.message);
        }
      };
      return btn;
    }),
  );
}
function chat(msg) {
  history = [...new Map([...history, ...msg].map((x) => [x.id, x])).values()]
    .sort((a, b) => a.id - b.id)
    .slice(-40);
  let el = $("messages");
  el.replaceChildren(...history.map((x) => node(x.name + " · " + x.text)));
  if (!history.length) el.textContent = "Be the first to cheer.";
  el.scrollTop = el.scrollHeight;
}
function rank(list) {
  $("leaders").replaceChildren(
    ...list.map((x, i) =>
      node(i + 1 + ". " + x.name + " · " + x.points + " pts"),
    ),
  );
  if (!list.length) $("leaders").textContent = "No predictions yet.";
}
for (let id of ["chat", "ask"])
  $(id).onsubmit = async (e) => {
    e.preventDefault();
    let input = e.target[0];
    try {
      let r = await api(
        id,
        id === "ask"
          ? { question: input.value || input.placeholder }
          : { text: input.value },
      );
      if (r.answer) $("answer").textContent = r.answer + " · #" + r.seq;
      input.value = "";
    } catch (e) {
      toast(e.message);
    }
  };
let Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
if (Speech) {
  $("voice").hidden = false;
  $("voice").onclick = () => {
    let s = new Speech();
    s.lang = "en-IN";
    s.onresult = (e) => {
      $("ask")[0].value = e.results[0][0].transcript;
      $("ask").requestSubmit();
    };
    s.onerror = () => toast("Voice unavailable. Type your question.");
    s.start();
  };
}
let pending = false;
function redraw() {
  if (!pending) {
    pending = true;
    requestAnimationFrame(() => {
      pending = false;
      draw();
    });
  }
}
async function connect() {
  try {
    if (!latest()) {
      let b = (await api("/api/matches")).matches[0].score;
      balls = (await api("balls?since=" + Math.max(0, b.seq - 40))).balls;
      draw();
    }
    let ws = new WebSocket(
      location.origin.replace(/^http/, "ws") +
        "/ws?matchId=demo&since=" +
        latest().seq,
    );
    ws.onopen = () => {
      $("status").textContent = "● LIVE";
      api("chat")
        .then((r) => chat(r.chat))
        .catch((e) => toast(e.message));
      api("leaderboard")
        .then((r) => rank(r.leaderboard))
        .catch((e) => toast(e.message));
    };
    ws.onmessage = (e) => {
      let m = JSON.parse(e.data);
      if (m.type === "ball") {
        if (m.seq !== latest().seq + 1) {
          ws.close();
          return;
        }
        balls = [...balls.slice(-39), m];
        redraw();
      }
      if (m.type === "commentary") {
        let b = balls.find((x) => x.seq === m.seq);
        if (b) {
          b.commentary = m.commentary;
          redraw();
        }
      }
      if (m.type === "chat") chat([m]);
      if (m.type === "leaderboard") rank(m.leaderboard);
    };
    ws.onclose = retry;
  } catch {
    retry();
  }
}
function retry() {
  $("status").textContent = "OFFLINE · Retrying";
  setTimeout(connect, 1800);
}
draw();
connect();
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");
