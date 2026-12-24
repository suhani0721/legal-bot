/* The chat page. All text from the server is added as plain text (never as HTML), so nothing in an
   answer or a web page can run code here. */
"use strict";
const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
};
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const log = $("log"), box = $("question");
const TOO_BIG = 20 * 1024 * 1024;
const OUT = {
  docx: ["📄 Word", "Word file"], pdf: ["📕 PDF", "PDF"], voice: ["🔊 Listen", "voice answer"],
  flow: ["🔀 Flowchart", "flowchart"], page: ["📖 Book page", "book page"],
};
let items = [], working = false, attached = null;

/* ---------- talking to the server ---------- */
class Problem extends Error {
  constructor(message, kind) { super(message); this.kind = kind; }
}
async function call(path, options = {}, again = true) {
  let resp;
  try {
    resp = await fetch("/chat/api/" + path, { credentials: "same-origin", ...options, headers: { "X-Chat": "1", ...options.headers } });
  } catch {
    throw new Problem("I can't reach the server. Please check your internet and try again.", "network");
  }
  if (resp.ok) return resp;
  let data = {};
  try { data = await resp.json(); } catch { /* not from our server, e.g. it is restarting */ }
  if (data.error === "session" && again) { await hello(); return call(path, options, false); }
  if (data.error === "code") openLock();
  throw new Problem(data.message || "The server is busy or restarting. Please try again in a minute.", data.error || "network");
}
const post = (path, body) => call(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

async function hello() {
  const me = await (await call("me", {}, false)).json();
  const select = $("language");
  if (select.length === 1) for (const l of me.languages) select.add(new Option(l.name, l.code));
  select.value = me.language;
  $("limit").textContent = me.limit;
  if (me.telegram) { $("telegram").hidden = false; $("telegram").querySelector("a").href = me.telegram; }
  return me;
}

/* ---------- keep the chat if the phone reloads this tab ---------- */
function remember(pending) {
  try { sessionStorage.setItem("chat", JSON.stringify({ items: items.slice(-40), pending: pending || null })); } catch { /* full or blocked */ }
}
function recall() {
  try { return JSON.parse(sessionStorage.getItem("chat")) || {}; } catch { return {}; }
}

/* ---------- showing an answer ---------- */
function inline(parent, text, a, card) {
  const parts = text.split(/(\*\*[^*]+?\*\*|\*[^*\s][^*]*?\*|\[\d{1,2}(?:\s*[,–-]\s*\d{1,2})*\]|https?:\/\/[^\s)\]]+)/);
  for (const part of parts) {
    if (!part) continue;
    if (/^\*\*.+\*\*$/s.test(part)) { inline(parent.appendChild(el("strong")), part.slice(2, -2), a, card); continue; }
    if (/^\*[^*].*\*$/s.test(part)) { inline(parent.appendChild(el("em")), part.slice(1, -1), a, card); continue; }
    if (/^\[\d/.test(part)) {
      const nums = part.match(/\d+/g).map(Number);
      if (nums.every((n) => a.sources.some((s) => s.n === n))) {
        for (const n of nums) {
          const b = el("button", "cite", n);
          b.type = "button";
          b.setAttribute("aria-label", "Show source " + n);
          b.onclick = () => {
            for (const li of card.querySelectorAll(".sources li")) li.classList.toggle("hit", li.dataset.n === String(n));
            card.querySelector(".sources li.hit").scrollIntoView({ block: "center", behavior: "smooth" });
          };
          parent.append(b);
        }
        continue;
      }
    }
    const link = /^https?:/.test(part) && a.sources.find((s) => s.url === part);
    if (link) { parent.append(outside(part, part)); continue; }
    parent.append(part);
  }
}
function outside(url, text) {
  const link = el("a", "", text);
  link.href = url; link.target = "_blank"; link.rel = "noopener noreferrer";
  return link;
}
function body(a, card) {
  const div = el("div", "text");
  div.lang = a.language;
  let list = null;
  for (const raw of a.text.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    const bullet = line.match(/^[-*•]\s+(.*)/), number = line.match(/^(\d{1,2})[.)]\s+(.*)/);
    if (bullet || number) {
      const tag = bullet ? "UL" : "OL";
      if (!list || list.tagName !== tag) {
        list = div.appendChild(el(tag.toLowerCase()));
        if (number) list.start = Number(number[1]);
      }
      inline(list.appendChild(el("li")), bullet ? bullet[1] : number[2], a, card);
      continue;
    }
    list = null;
    const head = line.match(/^#{1,6}\s*(.+)$/) || line.match(/^\*\*([^*]{1,80})\*\*:?$/);
    if (head) div.append(el("h3", "", head[1].replace(/\*\*/g, "")));
    else inline(div.appendChild(el("p")), line, a, card);
  }
  return div;
}
function sources(a) {
  const ul = el("ul", "sources");
  for (const s of a.sources) {
    const li = ul.appendChild(el("li"));
    li.dataset.n = s.n;
    li.append(el("b", "", s.n));
    const d = li.appendChild(el("div"));
    if (s.kind === "web") {
      d.append(s.url ? outside(s.url, s.title) : s.title);
      const trust = { official: "✅ official site", "full text": "✅ full text" }[s.trust] || "📰 secondary site";
      d.append(el("small", "", `${s.domain} · ${trust}`));
    } else {
      d.append(s.heading ? `${s.title}: ${s.heading}` : s.title);
      d.append(el("small", "", s.book + (s.page ? `, page ${s.page}` : "")));
    }
  }
  return ul;
}
function answerCard(a) {
  const card = el("article", "answer " + a.route);
  card.append(el("p", "origin", a.label));
  const text = body(a, card);
  if (a.rtl) text.dir = "rtl";
  card.append(text);
  if (a.sources.length) card.append(sources(a));
  if (a.unconfirmed) card.append(el("p", "check", "Parts marked ⚠️ were not found in the sources. Check them before relying on them."));
  if (a.route !== "general") card.append(el("p", "legal", "AI research help. Verify before relying on it in court."));
  const actions = card.appendChild(el("div", "actions"));
  const extra = card.appendChild(el("div", "extra"));
  for (const kind of a.outputs) {
    const b = actions.appendChild(el("button", "", OUT[kind][0]));
    b.type = "button"; b.dataset.kind = kind;
    b.onclick = () => make(a, kind, b, extra);
  }
  for (const [rating, label] of [[1, "👍 Helpful"], [-1, "👎 Not helpful"]]) {
    const b = actions.appendChild(el("button", "rate", label));
    b.type = "button"; b.setAttribute("aria-pressed", String(a.rated === rating));
    if (a.rated) b.disabled = true;
    b.onclick = async () => {
      const both = actions.querySelectorAll(".rate");
      both.forEach((x) => { x.disabled = true; });
      try {
        await post("feedback", { id: a.id, rating });
        a.rated = rating; b.setAttribute("aria-pressed", "true"); remember();
      } catch (e) { both.forEach((x) => { x.disabled = false; }); extra.append(el("p", "", e.message)); }
    };
  }
  return card;
}

/* ---------- Word / PDF / voice / flowchart / book page ---------- */
async function make(a, kind, button, extra, auto = false) {
  const old = button.textContent;
  button.disabled = true; button.textContent = "Preparing…";
  extra.querySelectorAll("p").forEach((p) => p.remove());
  try {
    const resp = await call(`out/${encodeURIComponent(a.id)}/${kind}`);
    const url = URL.createObjectURL(await resp.blob());
    if (kind === "docx" || kind === "pdf") {
      const link = el("a", "", `Save the ${OUT[kind][1]}`);
      link.href = url; link.download = "legal-answer." + kind;
      extra.appendChild(el("p")).append(link);  // stays, in case the browser blocks the automatic download
      link.click();
    } else if (kind === "voice") {
      extra.querySelector("audio")?.remove();
      const audio = extra.appendChild(el("audio"));
      audio.controls = true; audio.src = url;
      if (!auto) audio.play().catch(() => {});
    } else {
      extra.querySelector(`figure[data-kind="${kind}"]`)?.remove();
      const fig = extra.appendChild(el("figure")), img = el("img");
      fig.dataset.kind = kind; img.src = url;
      img.alt = decodeURIComponent(resp.headers.get("X-Caption") || "") || OUT[kind][1];
      const link = el("a"); link.href = url; link.download = kind === "flow" ? "flowchart.png" : "book-page.png"; link.append(img);
      fig.append(link, el("figcaption", "", img.alt + " (tap the picture to save it)"));
      if (!auto) { await img.decode().catch(() => {}); fig.scrollIntoView({ block: "nearest", behavior: "smooth" }); }
    }
  } catch (e) {
    extra.append(el("p", "", e.message));
  }
  button.disabled = false; button.textContent = old;
}

/* ---------- the conversation ---------- */
function show(item) {
  let node;
  if (item.kind === "me") {
    node = el("div", "mine"); node.dir = "auto";
    if (item.file) node.append(el("span", "file", "📎 " + item.file));
    if (item.text) node.append(item.text);
  } else if (item.kind === "answer") node = answerCard(item.answer);
  else node = el("p", "note" + (item.bad ? " bad" : ""), item.text);
  log.append(node);
  $("welcome").hidden = true;
  return node;
}
function add(item) { items.push(item); return show(item); }
const toEnd = () => { $("scroll").scrollTop = $("scroll").scrollHeight; };
function setWorking(on) {
  working = on;
  for (const id of ["send", "mic", "attach", "clear"]) $(id).disabled = on;
}
let tipTimer;
function tip(text) {
  $("tip").textContent = text; $("tip").hidden = !text;
  clearTimeout(tipTimer);
  if (text) tipTimer = setTimeout(() => tip(""), 7000);
}

async function send(text, file, shownName) {
  if (working) return;
  setWorking(true);
  const mine = add({ kind: "me", text, file: file ? shownName || file.name : "" });
  const status = log.appendChild(el("p", "note wait", file ? "Sending your file" : "Sending"));
  toEnd();
  try {
    const form = new FormData();
    form.append("question", text);
    if (file) form.append("file", file, file.name);
    const { job } = await (await call("ask", { method: "POST", body: form })).json();
    remember(job);
    await follow(job, status, mine);
  } catch (e) {
    status.remove();
    add({ kind: "note", bad: true, text: e.message });
    // Give the question back, so it does not have to be typed again.
    if (!file && !box.value) { box.value = text; grow(); }
    remember(); toEnd();
  }
  setWorking(false);
}

async function follow(job, status, mine) {
  let misses = 0, heard = false, noted = false;
  const started = Date.now();
  while (Date.now() - started < 5 * 60 * 1000) {
    await wait(1000);
    let s;
    try { s = await (await call("job/" + job)).json(); misses = 0; }
    catch (e) {
      if (e.kind === "network" && ++misses < 40) { await wait(1500); continue; }  // phone locked or signal lost
      throw e;
    }
    if (s.heard && !heard) {
      heard = true;
      const me = items.findLast((i) => i.kind === "me");
      if (me) me.text = [s.heard, me.text].filter(Boolean).join("\n");
      if (mine) mine.append(s.heard);
      remember(job);
    }
    if (s.note && !noted) { noted = true; status.before(add({ kind: "note", text: s.note })); remember(job); }
    status.textContent = s.text.replace(/\.+$/, "");
    if (s.status === "error") throw new Problem(s.text, "answer");
    if (s.status === "done") {
      status.remove();
      const card = add({ kind: "answer", answer: s.answer });
      remember();
      (mine || card).scrollIntoView({ block: "start", behavior: "smooth" });
      autoOutputs(s.answer, card);
      return;
    }
  }
  throw new Problem("This is taking too long. Please try again.", "answer");
}
async function autoOutputs(a, card) {
  for (const kind of a.wants) await make(a, kind, card.querySelector(`[data-kind="${kind}"]`), card.querySelector(".extra"), true);
}

/* ---------- typing, files, voice ---------- */
function grow() { box.style.height = "auto"; box.style.height = box.scrollHeight + 2 + "px"; }
box.addEventListener("input", grow);
box.addEventListener("keydown", (e) => {
  // On a computer Enter sends (Shift+Enter = new line). On a phone Enter makes a new line.
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !matchMedia("(pointer: coarse)").matches) {
    e.preventDefault(); $("composer").requestSubmit();
  }
});
$("composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = box.value.trim(), file = attached;
  if (working || (!text && !file)) return;
  box.value = ""; grow(); attach(null); tip("");
  send(text, file);
});
function attach(file) {
  if (file && file.size > TOO_BIG) { tip("That file is too big (max 20 MB)."); file = null; }
  attached = file;
  $("chip").hidden = !file;
  $("chip-name").textContent = file ? "📎 " + file.name : "";
  $("file").value = "";
}
$("attach").onclick = () => $("file").click();
$("file").onchange = (e) => { if (e.target.files[0]) { attach(e.target.files[0]); box.focus(); } };
$("chip-remove").onclick = () => attach(null);
$("examples").onclick = (e) => { if (e.target.tagName === "BUTTON") send(e.target.textContent, null); };

let rec = null;
$("mic").onclick = async () => {
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) return tip("This browser can't record. Please open the link in Chrome or Safari.");
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
  catch { return tip("Please allow the microphone for this page, then tap the mic again."); }
  const type = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg"].find((t) => MediaRecorder.isTypeSupported(t));
  const recorder = new MediaRecorder(stream, type ? { mimeType: type, audioBitsPerSecond: 32000 } : {});
  const chunks = [], started = Date.now();
  try { recorder.start(); }
  catch { stream.getTracks().forEach((t) => t.stop()); return tip("The recording could not start. Please try again, or type your question."); }
  recorder.ondataavailable = (e) => chunks.push(e.data);
  recorder.onstop = () => {
    stream.getTracks().forEach((t) => t.stop());
    clearInterval(rec.clock);
    const keep = rec.keep;
    rec = null;
    $("recording").hidden = true; $("typing").hidden = false;
    if (!keep) return;
    if (Date.now() - started < 700) return tip("That was too short. Tap the mic, speak, then tap Send.");
    const mime = recorder.mimeType || "audio/webm";
    const ext = mime.includes("mp4") ? "mp4" : mime.includes("ogg") ? "ogg" : "webm";
    const text = box.value.trim();
    box.value = ""; grow();
    send(text, new File(chunks, "voice." + ext, { type: mime }), "Voice message");
  };
  const tick = () => {
    const s = Math.floor((Date.now() - started) / 1000);
    $("timer").textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
    if (s >= 180) stop(true);
  };
  rec = { recorder, keep: false, clock: setInterval(tick, 250) };
  tick();
  $("typing").hidden = true; $("recording").hidden = false; $("rec-send").focus();
};
function stop(keep) { if (rec && rec.recorder.state !== "inactive") { rec.keep = keep; rec.recorder.stop(); } }
$("rec-send").onclick = () => stop(true);
$("rec-cancel").onclick = () => stop(false);

/* ---------- language, clear, access code ---------- */
$("language").onchange = async (e) => {
  try { await post("language", { language: e.target.value }); }
  catch (err) { tip(err.message); }
};
$("clear").onclick = async () => {
  try { await post("clear"); } catch (err) { return tip(err.message); }
  items = []; log.replaceChildren(); $("welcome").hidden = false; attach(null); remember();
};
function openLock() { if (!$("lock").open) $("lock").showModal(); }
$("lock").addEventListener("cancel", (e) => e.preventDefault());
async function enter(code) {
  $("code-error").textContent = "";
  try { await post("code", { code }); $("lock").close(); box.focus(); }
  catch (e) { $("code-error").textContent = e.message; openLock(); }
}
$("code-form").onsubmit = (e) => { e.preventDefault(); enter($("code").value.trim()); };

/* ---------- start ---------- */
(async () => {
  const slow = setTimeout(() => tip("Waking up the server. This can take a minute."), 2500);
  let me;
  for (let tries = 0; !me; tries++) {
    try { me = await hello(); }
    catch (e) { if (tries >= 20) { clearTimeout(slow); tip(e.message); return; } await wait(3000); }
  }
  clearTimeout(slow); tip("");
  // A link like .../chat#code=NYAYA2027 enters the access code by itself.
  const code = new URLSearchParams(location.hash.slice(1)).get("code");
  if (code) history.replaceState(null, "", location.pathname);
  if (me.locked) { if (code) await enter(code); else openLock(); }
  const saved = recall();
  items = saved.items || [];
  const nodes = items.map(show);
  if (items.length) toEnd();
  if (saved.pending) {
    setWorking(true);
    const status = log.appendChild(el("p", "note wait", "Still working on your question"));
    toEnd();
    try { await follow(saved.pending, status, nodes.at(-1)); }
    catch (e) { status.remove(); add({ kind: "note", bad: true, text: e.message }); remember(); toEnd(); }
    setWorking(false);
  }
})();
