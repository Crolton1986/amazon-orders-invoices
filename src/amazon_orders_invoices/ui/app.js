"use strict";
// Draws the checklist from /api/state and sends button presses to the tool.
let D = null; // last state from the tool
const V = { filter: "all", sel: new Set(), open: null, doc: "invoice", shut: new Map(), dlg: null, plan: null, seen: 0, note: null, dead: false, wait: false };

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const cents = (s) => Math.round(Number(s || 0) * 100);
const money = (c) => (c / 100).toLocaleString("en-US", { style: "currency", currency: "USD" });
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
const day = (iso, year) => iso ? new Date(iso + "T12:00").toLocaleDateString("en-US", { month: "short", day: "numeric", ...(year ? { year: "numeric" } : {}) }) : "";
const btn = (act, label, o = {}) =>
  `<button data-act="${act}" data-v="${esc(o.v)}" data-k="${esc(act + (o.k || "") + (o.v || ""))}" class="${o.c || ""}" ${o.off ? "disabled" : ""} ${o.title ? `title="${esc(o.title)}"` : ""}>${label}</button>`;

// ---- where things stand ----
const row = (ref) => D.rows.find((r) => r.ref === ref);
const pay = (id) => D.payments.find((p) => p.id === id);
const stage = (r) => !r.downloaded ? "download" : !r.filed ? "file" : r.kind === "invoice" && (r.signed === "unsigned" || r.signed === "unreadable") ? "sign" : "done";
const canSign = (r) => stage(r) === "sign" && r.signed === "unsigned";
const mismatch = (r) => r.payment && !pay(r.payment)?.balanced;
const busy = () => Boolean(D.job?.running);
const FILTERS = {
  all: ["All", () => true],
  download: ["Not downloaded", (r) => stage(r) === "download"],
  file: ["Not filed", (r) => stage(r) === "file"],
  sign: ["Not signed", (r) => stage(r) === "sign"],
  done: ["Done", (r) => stage(r) === "done"],
  bad: ["Payment mismatch", mismatch],
};
const signable = () => D.rows.filter(canSign);
const mismatchText = (p) => `This payment was ${money(cents(p.amount))}, but its invoices add up to ${money(cents(p.invoiced))}. Check it by hand.`;

// ---- pieces ----
function payTag(r) {
  if (r.kind === "credit") return '<span class="tag">Credit memo</span>';
  const bad = mismatch(r) ? ' <span class="tag bad">Mismatch</span>' : "";
  if (r.stage === "paid") return '<span class="tag ok">Paid</span>' + bad;
  if (r.stage === "processing") return '<span class="tag">Payment processing</span>';
  if (r.stage === "unpaid") return `<span class="tag warn">Unpaid${r.due ? ", due " + day(r.due) : ""}</span>`;
  return '<span class="tag">Other</span>';
}
const pdfLink = (kind, id, label, c = "sm", version = "") => `<a class="btn ${c}" target="_blank" rel="noopener" href="/pdf/${kind}/${encodeURIComponent(id)}${version ? "?v=" + version : ""}">${label}</a>`;
const payPdf = (p, kind, label) => p[kind] ? pdfLink(kind, p.id, label) : `<span class="btn sm off" title="This PDF isn't in Drive or on this PC.">${label}</span>`;
const orders = (r) => r.multiple ? "Multiple orders" : r.orders.join(", ") || "";

function header() {
  const tag = { ok: ["ok", "Logged in to Amazon"], saved: ["", "Amazon login saved"], expired: ["warn", "Amazon login expired"], none: ["warn", "Not logged in"] }[D.login];
  const out = D.login === "expired" || D.login === "none";
  const last = D.fetched ? "Last fetch: " + new Date(D.fetched).toLocaleString("en-US", { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" }) : "Nothing fetched yet";
  const extra = D.not_invoiced ? `. ${plural(D.not_invoiced, "order")} not invoiced yet` : "";
  return `<div class="head"><h1>Amazon invoices</h1><span class="grow mute">${last}${extra}</span><span class="tag ${tag[0]}">${tag[1]}</span>
    ${btn("login", out ? "Log in" : "Log in again", { c: out ? "pri" : "", off: busy() })}
    ${btn("fetch", "Fetch from Amazon", { off: busy() || out, title: out ? "Log in first" : "" })}
    ${btn("refresh", "Refresh", { off: busy() || V.wait, title: "Look at Drive again" })}</div>`;
}
function banner() {
  if (V.dead) return '<div class="banner bad" role="alert">The tool has stopped. Open "Amazon invoices" again, then use the new window.</div>';
  const j = D.job;
  let out = "";
  if (j?.running && j.name !== "login") out = `<div class="banner info" role="status"><progress></progress><span>${esc(j.message || "Working...")}</span></div>`;
  else if (V.wait) out = '<div class="banner info" role="status"><progress></progress><span>Checking your folders...</span></div>';
  else if (V.note) {
    const n = V.note, list = n.problems?.length ? `<ul>${n.problems.map((p) => `<li>${esc(p)}</li>`).join("")}</ul>` : "";
    out = `<div class="banner ${n.error ? "bad" : list ? "warn" : "ok"}" role="status"><div class="grow">${esc(n.error || n.message)}${list}</div>${btn("dismiss", "Dismiss")}</div>`;
  }
  if (D.signature_problem) out += `<div class="banner warn">${esc(D.signature_problem)}</div>`;
  return out;
}

// ---- the folder tree ----
function tree(rows) {
  const top = { kids: new Map(), rows: [] };
  const node = (place) => place.reduce((n, k) => {
    if (!n.kids.has(k)) n.kids.set(k, { kids: new Map(), rows: [] });
    return n.kids.get(k);
  }, top);
  rows.forEach((r) => node(r.place).rows.push(r));
  // A payment that matched no invoices still needs to be seen.
  if (V.filter === "all") D.payments.forEach((p) => { if (p.folder) node(p.folder).payment = p; });
  return top;
}
const deep = (n) => [...n.rows, ...[...n.kids.values()].flatMap(deep)];
const payOf = (name) => D.payments.find((p) => name.includes(p.id));
function rank(k) {
  const i = ["Not downloaded yet", "On this PC, not in Drive yet", "Unpaid invoices", "Payments Processing"].indexOf(k);
  return i >= 0 ? i : k.startsWith("Service Year") ? 5 : 4;
}
function order(a, b, depth) {
  if (depth === 0 && rank(a) !== rank(b)) return rank(a) - rank(b);
  const last = (k) => k === "No payment found";
  if (last(a) !== last(b)) return last(a) ? 1 : -1;
  return (payOf(b)?.id || b).localeCompare(payOf(a)?.id || a); // newest first
}
function isShut(path, rows, top) {
  if (V.filter !== "all") return false;
  if (!V.shut.has(path)) V.shut.set(path, top.startsWith("Service Year") && rows.every((r) => stage(r) === "done" && !mismatch(r)));
  return V.shut.get(path);
}
const mark = (ok, yes, no, na, c = "") => na ? `<td class="mk x ${c}">${na}</td>` : ok ? `<td class="mk y ${c}">✓ ${yes}</td>` : `<td class="mk n ${c}">${no}</td>`;
function line(r, d) {
  const signed = r.kind === "credit" ? '<td class="mk x">Not needed</td>' : mark(r.signed === "signed" || r.signed === "marked", r.signed === "marked" ? "By hand" : "Yes", r.signed === "unreadable" ? "Can't read PDF" : "Not yet", r.downloaded ? "" : "–");
  return `<tr class="d${Math.min(d, 4)} ${V.open === r.ref ? "on" : ""}"><td>${canSign(r) ? `<input type="checkbox" data-act="tick" data-v="${esc(r.ref)}" data-k="tick${esc(r.ref)}" aria-label="Select ${esc(r.ref)}" ${V.sel.has(r.ref) ? "checked" : ""}>` : ""}</td>
    <td><div class="in">${btn("open", esc(r.ref), { c: "link", v: r.ref })}<div class="mute small">${day(r.issued, true)}</div></div></td>
    <td class="hide">${esc(orders(r))}</td><td class="r num">${r.amount ? (r.kind === "credit" ? "−" : "") + money(Math.abs(cents(r.amount))) : ""}</td><td>${payTag(r)}</td>
    ${mark(r.downloaded, "Yes", r.available ? "Not yet" : "No PDF yet", "", "hide")}${mark(r.filed, "Yes", r.in_drive ? "Needs to move" : "Not yet", r.downloaded ? "" : "–")}${signed}
    <td class="hide">${r.downloaded ? pdfLink("invoice", r.ref, "Open PDF", "sm", r.version) : ""}</td></tr>`;
}
function walk(n, path, d) {
  return [...n.kids.keys()].sort((a, b) => order(a, b, d)).map((k) => {
    const c = n.kids.get(k), full = path ? path + "/" + k : k, all = deep(c), p = payOf(k), todo = all.filter(canSign);
    const shut = isShut(full, all, full.split("/")[0]);
    const left = [["download", "to download"], ["file", "to file"], ["sign", "to sign"]].map(([s, t]) => [all.filter((r) => stage(r) === s).length, t]).filter((x) => x[0]).map((x) => x.join(" ")).join(", ");
    const n2 = all.filter((r) => r.kind === "invoice").length, credits = all.length - n2;
    const what = plural(n2, "invoice") + (credits ? ", " + plural(credits, "credit memo") : "");
    return `<tr class="g d${Math.min(d, 4)} ${p ? "pay" : ""} ${p && V.open === p.id ? "on" : ""}"><td>${p && todo.length ? `<input type="checkbox" data-act="group" data-v="${esc(p.id)}" data-k="group${esc(p.id)}" aria-label="Select invoices to sign in ${esc(k)}" ${todo.every((r) => V.sel.has(r.ref)) ? "checked" : ""}>` : ""}</td>
      <td colspan="8"><div class="row in"><button class="tw" data-act="fold" data-v="${esc(full)}" data-k="fold${esc(full)}" aria-expanded="${!shut}" aria-label="${shut ? "Expand" : "Collapse"} ${esc(k)}">${shut ? "▸" : "▾"}</button>
      ${p ? btn("open", esc(k), { c: "link", v: p.id }) + `<span class="num">${money(cents(p.amount))}</span>` : `<b>${esc(k)}</b>`}
      <span class="mute grow">${what}${left ? `, <span class="left">${left}</span>` : all.length ? ", all done" : ""}</span>
      ${p && !p.balanced ? '<span class="tag bad">Mismatch</span>' : ""}${p ? `<span class="row hide">${payPdf(p, "receipt", "Receipt PDF")}${payPdf(p, "detail", "Detail PDF")}</span>` : ""}</div></td></tr>`
      + (shut ? "" : walk(c, full, d + 1) + c.rows.map((r) => line(r, d + 1)).join(""));
  }).join("");
}

// ---- side panel ----
const DOCS = { invoice: "Invoice", receipt: "Payment receipt", detail: "Payment detail" };
function sideInfo() {
  const r = V.open && row(V.open), p = V.open && (r ? pay(r.payment) : pay(V.open));
  if (!r && !p) return null;
  const docs = [...(r?.downloaded ? ["invoice"] : []), ...(p ? ["receipt", "detail"].filter((k) => p[k]) : [])];
  const doc = docs.includes(V.doc) ? V.doc : docs[0];
  const src = doc && (doc === "invoice" ? `/pdf/invoice/${encodeURIComponent(r.ref)}?v=${r.version}` : `/pdf/${doc}/${encodeURIComponent(p.id)}`);
  return { r, p, docs, doc, src };
}
function side(i) {
  const { r, p, docs, doc, src } = i;
  const where = r ? (r.in_drive ? r.place.join(" / ") : r.place[0]) + (r.target ? ` → ${r.target}` : "") : `${money(cents(p.amount))}${p.sent ? ", sent " + day(p.sent, true) : ""}`;
  let note = "";
  if (r) {
    const s = stage(r);
    note = canSign(r) ? btn("sign1", "Sign this invoice", { c: "pri", v: r.ref, off: busy() || Boolean(D.signature_problem) })
      : `<span class="mute grow">${s === "download" ? "Nothing to sign yet. Fetch checks for the PDF each time."
        : s === "file" ? "Click Preview filing to put this in its folder" + (r.signed === "unsigned" ? ", then sign it." : ".")
        : r.kind === "credit" ? "Credit memos don't need a signature."
        : r.signed === "marked" ? "Already initialed by hand, so the tool leaves it alone."
        : r.signed === "signed" ? "Signed. The unsigned original is saved." : "This PDF can't be read. Close it if it's open elsewhere, then refresh."}</span>`;
  } else note = `<span class="mute grow">Paid ${plural(D.rows.filter((x) => x.payment === p.id && x.kind === "invoice").length, "invoice")}.</span>`;
  return `<header><div class="grow"><div class="ref">${esc(r ? r.ref : "Payment " + p.id)}</div><div class="mute small">${esc(where)}</div></div>${btn("close", "Close")}</header>
    ${p && !p.balanced ? `<div class="banner warn">${mismatchText(p)}</div>` : ""}
    ${docs.length ? `<div class="tabs" role="group" aria-label="Document">${docs.map((k) => `<button data-act="doc" data-v="${k}" data-k="doc${k}" aria-pressed="${k === doc}">${k === "invoice" && r.kind === "credit" ? "Credit memo" : DOCS[k]}</button>`).join("")}</div>` : ""}
    <!--pdf-->
    <footer>${note}<span class="grow"></span>${src ? `<a class="btn" target="_blank" rel="noopener" href="${src}">Open PDF</a>` : ""}</footer>`;
}

// ---- dialogs ----
function dialog() {
  const box = (title, mid, buttons) => `<div class="ov"><div class="dlg" role="dialog" aria-modal="true" aria-label="${esc(title)}"><h2>${esc(title)}</h2><div class="mid">${mid}</div><footer>${buttons}</footer></div></div>`;
  if (D.job?.running && D.job.name === "login")
    return box("Finish signing in to Amazon", `<p>Amazon is opening in its own window. Sign in there, including any code it asks for. When your orders show up, come back and click the button below.</p>${D.job.message ? `<p class="left" role="alert">${esc(D.job.message)}</p>` : ""}`,
      btn("loginCancel", "Cancel") + btn("loginDone", "I'm signed in", { c: "pri" }));
  if (V.dlg === "plan") {
    const p = V.plan;
    if (!p) return box("File into Google Drive", "<p>Working out what goes where...</p>", btn("cancel", "Cancel", { c: "pri" }));
    if (!p.documents.length && !p.other.length) return box("Everything is filed", "<p>Drive matches your last fetch.</p>", btn("cancel", "Close", { c: "pri" }));
    const what = p.documents.length ? `File ${plural(p.documents.length, "PDF")}` : "Update Drive";
    return box(`${what}${p.documents.length ? " into Google Drive" : ""}`, (p.changed ? '<p class="left" role="alert">Something changed since the last preview, so nothing was filed. Here is the new one.</p>' : "")
      + p.documents.map((d) => `<div class="item"><b>${esc(d.name)}</b><div class="mute">From: ${esc(d.from)}</div><div>To: ${esc(d.to)}</div></div>`).join("")
      + (p.other.length ? `<h3>Also</h3>${p.other.map((o) => `<div class="item">${esc(o)}</div>`).join("")}` : ""),
      btn("cancel", "Cancel") + btn("file", what, { c: "pri", off: busy() }));
  }
  if (V.dlg === "sign") {
    const l = signable().filter((r) => V.sel.has(r.ref));
    return box(`Sign ${plural(l.length, "invoice")}, ${money(l.reduce((t, r) => t + cents(r.amount), 0))}`,
      l.map((r) => `<div class="item row"><b>${esc(r.ref)}</b><span class="mute grow">${esc(orders(r))}</span>${mismatch(r) ? '<span class="tag bad">Payment mismatch</span>' : ""}<span class="num">${money(cents(r.amount))}</span></div>`).join(""),
      btn("cancel", "Cancel") + btn("signAll", `Sign ${plural(l.length, "invoice")}`, { c: "pri", off: busy() || !l.length }));
  }
  return "";
}

// ---- drawing ----
function table() {
  if (!D.drive.ok) return `<div class="tbl"><div class="empty"><p><b>Can't find your Amazon folder:</b> ${esc(D.drive.path)}</p><p>Start Google Drive for desktop, or fix AOI_OUTPUT_DIR in .env and reopen this window.</p>${btn("refresh", "Look again", { c: "pri", k: "2" })}</div></div>`;
  if (!D.fetched) return '<div class="tbl"><div class="empty"><p>Nothing fetched yet. Log in, then click Fetch from Amazon.</p></div></div>';
  const rows = D.rows.filter(FILTERS[V.filter][1]), all = signable(), n = D.plan.changes, noSign = Boolean(D.signature_problem);
  return `<div class="tbl"><div class="filters">${Object.entries(FILTERS).map(([k, [t, f]]) => `<button data-act="filter" data-v="${k}" data-k="filter${k}" aria-pressed="${V.filter === k}"><b class="num">${D.rows.filter(f).length}</b>${t}</button>`).join("")}</div>
    <div class="bulk"><label class="row"><input type="checkbox" data-act="all" data-k="all" ${all.length && all.every((r) => V.sel.has(r.ref)) ? "checked" : ""} ${all.length ? "" : "disabled"}>Select all to sign</label><span class="grow"></span>
    ${btn("preview", n ? `Preview filing (${plural(n, "change")})` : "Everything is filed", { off: busy() || !n })}${btn("sign", V.sel.size ? `Sign ${V.sel.size} selected` : "Sign selected", { c: "pri", off: busy() || !V.sel.size || noSign })}</div>
    <div class="scroll"><table><thead><tr><th></th><th>Folder and invoice</th><th class="hide">Order</th><th class="r">Amount</th><th>Payment</th><th class="hide">Downloaded</th><th>Filed</th><th>Signed</th><th class="hide">PDF</th></tr></thead>
    <tbody>${rows.length ? walk(tree(rows), "", 0) : '<tr><td colspan="9" class="empty">Nothing here.</td></tr>'}</tbody></table></div></div>`;
}
let frame = null; // kept between draws so the PDF doesn't reload
function render() {
  const root = document.getElementById("root"), key = document.activeElement?.dataset?.k, top = document.querySelector(".scroll")?.scrollTop || 0;
  const i = sideInfo();
  let mainEl = root.querySelector("main");
  if (!mainEl) { root.innerHTML = '<div id="top"></div><main><div id="table"></div><aside class="side" hidden></aside></main><div id="dlg"></div>'; mainEl = root.querySelector("main"); }
  document.getElementById("top").innerHTML = header() + banner();
  document.getElementById("table").outerHTML = table().replace('<div class="tbl">', '<div class="tbl" id="table">');
  mainEl.className = i ? "compact" : "";
  const aside = root.querySelector("aside");
  aside.hidden = !i;
  if (!i) { aside.innerHTML = ""; frame = null; }
  else {
    aside.setAttribute("aria-label", i.r ? i.r.ref : "Payment " + i.p.id);
    const [before, after] = side(i).split("<!--pdf-->");
    if (!frame || frame.dataset.src !== (i.src || "")) {
      frame = document.createElement(i.src ? "iframe" : "div");
      frame.dataset.src = i.src || "";
      if (i.src) { frame.title = DOCS[i.doc] + " PDF"; frame.src = i.src + "#toolbar=0&navpanes=0&view=FitH"; }
      else { frame.className = "empty grow"; frame.textContent = "No PDF to show yet."; }
      aside.innerHTML = '<div class="b4"></div><div class="af"></div>';
      aside.insertBefore(frame, aside.lastChild);
    }
    aside.querySelector(".b4").innerHTML = before;
    aside.querySelector(".af").innerHTML = after;
  }
  document.getElementById("dlg").innerHTML = dialog();
  const scroll = document.querySelector(".scroll");
  if (scroll) scroll.scrollTop = top;
  const dlg = document.querySelector(".dlg"), old = key && [...document.querySelectorAll("[data-k]")].find((e) => e.dataset.k === key);
  if (dlg && !dlg.contains(old || null)) (dlg.querySelector("button.pri:not(:disabled)") || dlg.querySelector("button")).focus();
  else old?.focus();
}

// ---- talking to the tool ----
async function call(path, body) {
  let res;
  try {
    res = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  } catch { V.dead = true; throw new Error("stopped"); }
  if (res.status === 403) { V.dead = true; throw new Error("stopped"); }
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Something went wrong.");
  return data;
}
async function load(refresh) {
  V.wait = Boolean(refresh);
  if (D) render();
  try {
    const next = await call("/api/state" + (refresh ? "?refresh=1" : ""));
    if (!D && next.job) V.seen = next.job.running ? next.job.id - 1 : next.job.id;
    D = next;
    const ok = new Set(signable().map((r) => r.ref));
    V.sel = new Set([...V.sel].filter((x) => ok.has(x)));
  } finally { V.wait = false; }
}
async function run(path, body = {}) {
  V.note = null;
  Object.assign(D, await call(path, body));
  watch();
}
let watching = false;
async function watch() {
  if (watching) return;
  watching = true;
  try {
    render();
    while (D.job?.running) {
      await new Promise((r) => setTimeout(r, 500));
      const before = JSON.stringify([D.job, D.login]);
      const next = await call("/api/job");
      Object.assign(D, next);
      // Redrawing swallows a click in progress, so only do it when something changed.
      if (JSON.stringify([D.job, D.login]) !== before) render();
    }
    await load(false);
    if (D.job && D.job.id > V.seen) {
      V.seen = D.job.id;
      V.note = D.job;
      if (D.job.changed) { V.note = null; await preview(true); }
    }
  } catch (e) { fail(e); } finally { watching = false; render(); }
}
function fail(e) { if (!V.dead) V.note = { error: e.message }; if (D) render(); else document.getElementById("root").innerHTML = `<p class="empty">${V.dead ? "The tool has stopped. Open it again." : esc(e.message)}</p>`; }
async function preview(changed) {
  V.dlg = "plan"; V.plan = null; render();
  try { V.plan = { ...(await call("/api/plan")), changed }; } catch (e) { V.dlg = null; throw e; }
  render();
}

const ACT = {
  login: () => run("/api/login"),
  loginDone: () => call("/api/login/done", {}).then((x) => { Object.assign(D, x); }),
  loginCancel: () => call("/api/login/cancel", {}),
  fetch: () => run("/api/fetch"),
  refresh: () => { V.note = null; return load(true); },
  dismiss: () => { V.note = null; },
  cancel: () => { V.dlg = null; },
  preview: () => preview(false),
  file: () => { V.dlg = null; return run("/api/file", { plan: V.plan.id }); },
  sign: () => { V.dlg = "sign"; },
  signAll: () => { V.dlg = null; return run("/api/sign", { refs: signable().filter((r) => V.sel.has(r.ref)).map((r) => r.ref) }); },
  sign1: (v) => run("/api/sign", { refs: [v] }),
  open: (v) => { V.open = v; V.doc = row(v) ? "invoice" : "receipt"; },
  close: () => { V.open = null; },
  doc: (v) => { V.doc = v; },
  filter: (v) => { V.filter = v; },
  fold: (v) => { V.shut.set(v, !V.shut.get(v)); },
  tick: (v) => { if (!V.sel.delete(v)) V.sel.add(v); },
  group: (v) => { const l = signable().filter((r) => r.payment === v), on = l.every((r) => V.sel.has(r.ref)); l.forEach((r) => (on ? V.sel.delete(r.ref) : V.sel.add(r.ref))); },
  all: () => { const l = signable(), on = l.every((r) => V.sel.has(r.ref)); V.sel = new Set(on ? [] : l.map((r) => r.ref)); },
};
document.addEventListener("click", async (e) => {
  const t = e.target.closest("[data-act]");
  if (!t || t.disabled) return;
  try { await ACT[t.dataset.act](t.dataset.v); render(); } catch (err) { fail(err); }
});
document.addEventListener("keydown", (e) => {
  const dlg = document.querySelector(".dlg");
  if (e.key === "Escape" && D) { if (V.dlg) V.dlg = null; else if (!dlg) V.open = null; render(); }
  if (e.key === "Tab" && dlg) {
    const f = [...dlg.querySelectorAll("button:not(:disabled)")], i = f.indexOf(document.activeElement);
    e.preventDefault();
    f[(i + (e.shiftKey ? -1 : 1) + f.length) % f.length].focus();
  }
});
load(true).then(() => { render(); if (busy()) watch(); }).catch(fail);
