import { esc, inr, fmtDate, fmtDateTime, fmtRange, highlightAmounts, fmtValue } from "./format.js";
import { sankeySVG, flowColors } from "./sankey.js";

const ICON = {
  overview: "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z",
  flow: "M3 7h5c5 0 5 10 10 10h3M3 17h5c2 0 3-1.5 4-3.5M15 7h6",
  claims: "M6 3h9l3 3v15H6zM9 10h6M9 14h6M9 18h4",
  letters: "M3 6h18v12H3zM3 7l9 6 9-6",
  audio: "M4 10v4M8 7v10M12 4v16M16 8v8M20 11v2",
  documents: "M8 3h11v14H8zM5 7v14h11",
  trace: "M3 12h4l3-7 4 14 3-7h4",
  assumptions: "M10 6h10M10 12h10M10 18h10M4 6l1.5 1.5L8 5M4 12l1.5 1.5L8 11M4 18l1.5 1.5L8 17",
  swap: "M7 7h12l-3-3M17 17H5l3 3",
  check: "M5 12.5l4.5 4.5L19 7.5",
  cross: "M7 7l10 10M17 7L7 17",
  arrow: "M5 12h14M13 6l6 6-6 6",
  download: "M12 4v11M7 10l5 5 5-5M5 20h14",
  info: "M12 8h.01M11 12h1v5h1M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z",
  alert: "M12 9v4M12 17h.01M10.3 3.9 2.4 18a2 2 0 0 0 1.7 3h15.8a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z",
  doc: "M7 3h7l5 5v13H7zM14 3v5h5",
  play: "M8 5v14l11-7z",
  pause: "M8 5h3v14H8zM13 5h3v14h-3z",
};
const svg = (name, extra = "") => `<svg viewBox="0 0 24 24" aria-hidden="true" ${extra}><path d="${ICON[name]}"/></svg>`;

const VIEWS = [
  { id: "overview", label: "Your summary", title: "Your summary" },
  { id: "letters", label: "Letters to insurers", title: "Letters to insurers" },
  { id: "audio", label: "Listen to the briefing", title: "Audio briefing" },
  { id: "flow", label: "Where the money goes", title: "Where the money goes", detail: true },
  { id: "claims", label: "Claim calculations", title: "Claim calculations", detail: true },
  { id: "documents", label: "Documents & evidence", title: "Documents & evidence", detail: true },
  { id: "trace", label: "Agent activity", title: "Agent activity", detail: true },
  { id: "assumptions", label: "Assumptions", title: "Assumptions", detail: true },
];
const DETAIL_HINT = {
  flow: "A picture of each bill splitting between the two plans and you.",
  claims: "Every step of each plan’s calculation, with the policy clause behind it.",
  documents: "The papers the agent read, what it extracted and how sure it is.",
  trace: "Each step the agent took, including retries and checks.",
  assumptions: "What the agent had to assume where the papers or rules were silent.",
};
const STAGES = [
  [["load_household", "insurer_gateway"], "Checking your cover with both insurers"],
  [["intake", "validate"], "Reading your documents"],
  [["build_claims", "fetch_plans", "preauth_check"], "Matching the bills to both plans"],
  [["cob"], "Working out who pays"],
  [["outputs", "briefing", "letters", "finalize"], "Writing the letters and the briefing"],
];
const SHARE_NAME = { deductible: "deductible", coinsurance: "your share of the bill (coinsurance)", not_covered: "items not covered" };
const HOT = new Set(["retry", "circuit_open", "verifier_fail", "reextract", "degraded", "validation_fail", "error"]);
const PASS = new Set(["verifier_pass", "circuit_close"]);
const PLAN_NAME = { plan_a: "Plan A", plan_b: "Plan B" };
const MODE_NAME = { standard_cob: "Standard order", irdai_choice: "Lowest-cost order" };
const BASIS_NAME = { standard_cob: "Standard rule", irdai_choice: "Your choice (IRDAI)" };
const ROLE_NAME = { primary: "Pays first", secondary: "Pays second" };
const STATUS_TEXT = {
  submitted: "Submitted", ready: "Ready", draft_not_submitted: "Draft · not submitted", blocked: "Blocked",
  completed: "Completed", completed_with_warnings: "Completed with warnings", running: "Running", failed: "Failed",
  text_only: "Text only",
};
const STATUS_TONE = { submitted: "ok", ready: "ok", completed: "ok", draft_not_submitted: "warn", text_only: "warn", completed_with_warnings: "warn", blocked: "bad", failed: "bad" };

const state = {
  runs: [], run: null, runId: null, mode: "standard_cob", view: "overview",
  trace: new Map(), es: null, starting: false, pending: [], evidence: [],
  flow: "household", letter: null, lang: null, doc: null, kind: "all", openField: null, audio: null,
};

const $ = (sel, root = document) => root.querySelector(sel);
const isSample = () => state.run?.run_id === "sample" || state.runs.find((r) => r.id === state.runId)?.sample;
const artifact = (path) => `/api/runs/${encodeURIComponent(state.runId)}/artifacts/${path.split("/").map(encodeURIComponent).join("/")}`;

function toast(title, body) {
  const t = $("#toast");
  t.innerHTML = `<b>${esc(title)}</b>${esc(body || "")}`;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, 6000);
}

async function getJSON(url, opts) {
  const r = await fetch(url, opts);
  if (!r.ok) {
    let detail = r.statusText;
    try { detail = (await r.json()).detail || detail; } catch { }
    const err = new Error(detail);
    err.status = r.status;
    throw err;
  }
  return r.json();
}

function person(id) {
  return state.run?.household?.people?.find((p) => p.id === id)?.name?.split(" ")[0] || (id ? id[0].toUpperCase() + id.slice(1) : "—");
}
function claimOf(id) { return state.run?.claims?.find((c) => c.claim_id === id); }
const fieldName = (k) => {
  const t = k.replace(/_paise$/, "").replace(/_inr$/, "").replace(/_/g, " ").replace(/\bid\b/g, "ID").replace(/\bdob\b/i, "date of birth").replace(/\buhid\b/i, "UHID").replace(/\bdoa\b/i, "admission date").replace(/\bdos\b/i, "surgery date").replace(/\blos\b/i, "stay");
  return t.charAt(0).toUpperCase() + t.slice(1);
};
function claimTitle(id) {
  const hh = state.run?.cost_flows?.find((f) => f.claim_id === "household");
  const node = hh?.nodes.find((n) => n.id === `bill:${id}`) || state.run?.cost_flows?.find((f) => f.claim_id === id)?.nodes.find((n) => n.id === `bill:${id}`);
  if (node?.label?.includes("·")) return node.label.split("·").pop().trim();
  const c = claimOf(id);
  if (!c) return id;
  return c.claim_type === "inpatient_planned" ? "planned surgery" : "outpatient treatment";
}
function insurerOf(plan) {
  return state.run?.household?.coverages?.find((c) => c.plan_id === plan)?.insurer || (plan === "plan_a" ? "Insurer1" : "Insurer2");
}
const planLabel = (plan) => `${insurerOf(plan)} · ${PLAN_NAME[plan] || plan}`;

function evidenceList() { return state.run?.evidence?.length ? state.run.evidence : state.evidence; }
function clauseText(ref) {
  const ev = evidenceList().find((e) => e.source === ref || e.id === ref);
  if (ev) return ev.quote || ev.detail?.text || ev.source;
  const a = state.run?.assumptions?.find((x) => x.id === ref);
  return a ? a.text : "";
}
const clause = (ref) => `<span class="chip clause" tabindex="0" data-tip-id="${esc(ref)}" data-tip="${esc(clauseText(ref))}">${esc(ref)}</span>`;
const statusChip = (s) => `<span class="chip ${STATUS_TONE[s] || ""}">${esc(STATUS_TEXT[s] || s)}</span>`;

function head(eyebrow, title, lede, right = "") {
  return `<div class="section-head"><div><div class="eyebrow">${eyebrow}</div><h1>${title}</h1>${lede ? `<p>${lede}</p>` : ""}</div>${right}</div>`;
}
function empty(title, body) { return `<div class="panel empty"><h3>${esc(title)}</h3><p>${esc(body)}</p></div>`; }
function pendingNote() {
  if (state.run?.status === "running") return empty("The analysis is still running", "Results appear here as soon as it finishes. Progress is on Your summary.");
  if (state.run?.status === "failed") return empty("The analysis did not finish", (state.run.degradations || []).join(" ") || "Run a new analysis to try again.");
  return empty("Nothing to show for this analysis", "This stage did not produce output. Agent activity shows the reason.");
}

const joinAnd = (xs) => (xs.length < 2 ? xs.join("") : `${xs.slice(0, -1).join(", ")} and ${xs[xs.length - 1]}`);
const claimName = (id) => `${person(claimOf(id)?.patient_id || state.run?.cob?.claims.find((c) => c.claim_id === id)?.patient_id)}’s ${claimTitle(id)}`;
const orderText = (o) => o.map((p) => PLAN_NAME[p] || p).join(", then ");
const finished = (r) => r.status && r.status.startsWith("completed");

function orderInsight() {
  const cob = state.run?.cob;
  const sc = cob?.scenarios || [];
  const rec = sc.find((s) => s.recommended);
  const std = sc.find((s) => s.mode === "standard_cob");
  if (!rec || !std) return null;
  const changed = Object.entries(rec.claim_orders).filter(([id, o]) => std.claim_orders[id] && std.claim_orders[id].join() !== o.join());
  const saving = std.household_oop_paise - rec.household_oop_paise;
  if (saving <= 0 || !changed.length) return null;
  const usingBest = cob.claims.every((c) => (rec.claim_orders[c.claim_id] || []).join() === c.order.join());
  const usingStd = cob.claims.every((c) => (std.claim_orders[c.claim_id] || []).join() === c.order.join());
  const other = state.runs.find((r) => !r.sample && r.id !== state.runId && finished(r) && r.mode === (usingBest ? "standard_cob" : "irdai_choice"));
  return { rec, std, changed, saving, usingBest, usingStd, other, count: sc.length };
}

function renderNav() {
  const asks = (state.run?.issues || []).filter((i) => i.needs_user).length + state.pending.length;
  const counts = { overview: asks ? [asks, true] : null, trace: state.trace.size ? [state.trace.size] : null, letters: state.run?.letters?.length ? [state.run.letters.length] : null };
  const link = (v) => {
    const c = counts[v.id];
    return `<a href="#/${v.id}" class="${state.view === v.id ? "active" : ""}" ${state.view === v.id ? 'aria-current="page"' : ""}>${svg(v.id)}<span>${v.label}</span>${c ? `<span class="count${c[1] ? " alert" : ""}">${c[0]}</span>` : ""}</a>`;
  };
  $("#nav").innerHTML = VIEWS.filter((v) => !v.detail).map(link).join("") +
    `<div class="nav-group">How we worked this out</div>` + VIEWS.filter((v) => v.detail).map(link).join("");
}

function renderRuns() {
  $("#run-select").innerHTML = state.runs.map((r) => {
    const label = r.sample ? "Sample analysis" : `${fmtDateTime(r.created_at)} · ${MODE_NAME[r.mode] || r.mode || ""}`;
    return `<option value="${esc(r.id)}" ${r.id === state.runId ? "selected" : ""}>${esc(label)}</option>`;
  }).join("") || `<option>No analyses yet</option>`;
  document.querySelectorAll(".segmented button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.mode === state.mode)));
  const busy = state.starting || state.run?.status === "running";
  $("#run-btn").disabled = busy;
  $("#run-label").textContent = busy ? "Analysing…" : "Run a new analysis";
}

function renderTopbar() {
  const v = VIEWS.find((x) => x.id === state.view);
  const r = state.run;
  const meta = r ? [isSample() ? "Sample analysis" : `${r.status === "running" ? "Started" : "Analysed"} ${fmtDateTime(r.created_at)}`, MODE_NAME[r.mode], v.detail && !isSample() ? r.run_id : ""].filter(Boolean).join(" · ") : "";
  const badge = !r ? "" : isSample()
    ? `<span class="badge-sample"><i></i>Sample data. Run a new analysis for live results</span>`
    : `<span class="badge-live ${r.status === "running" ? "running" : ""}"><i></i>${esc(STATUS_TEXT[r.status] || r.status)}</span>`;
  $("#topbar").innerHTML = `<div class="crumb"><h2>${esc(v.title)}</h2><span class="meta" title="${esc(r?.run_id || "")}">${esc(meta)}</span></div><span class="spacer"></span>${badge}`;
}

function progressPanel() {
  const evs = traceEvents();
  const seen = STAGES.map(([nodes]) => evs.some((e) => nodes.includes(e.node)));
  const at = seen.lastIndexOf(true);
  const last = evs[evs.length - 1];
  const rows = STAGES.map(([, label], i) => {
    const cls = i < at ? "done" : i === at ? "now" : "";
    return `<li class="${cls}"><span class="mark">${i < at ? svg("check") : ""}</span>${esc(label)}</li>`;
  }).join("");
  return `<section class="hero"><div><div class="eyebrow">Analysis in progress</div><h1>Working out who pays what</h1>
      <p class="lede">This usually takes a minute or two. The page fills in by itself when the analysis is done.</p></div></section>
    <div class="panel progress"><ol>${rows}</ol>
      <p class="latest"><span>${last ? `Latest: ${esc(last.message)}` : "Starting up…"}</span><a href="#/trace">Watch every step</a></p></div>`;
}

function nextSteps(ins) {
  const r = state.run;
  const cob = r.cob;
  const items = [];
  state.pending.forEach((q) => items.push({ title: "Answer a question from the agent", detail: esc(q.text), tone: "ask" }));
  (r.issues || []).filter((i) => i.needs_user).forEach((i) => items.push({ title: esc(i.question || i.message), detail: i.question ? esc(i.message) : "", tone: "ask" }));
  if (ins) {
    const what = joinAnd(ins.changed.map(([id, o]) => `${claimName(id)} from ${PLAN_NAME[o[0]] || o[0]} first`));
    items.push(ins.usingBest
      ? { title: `Claim ${esc(what)}`, detail: `This is the recommended order. It saves ${inr(ins.saving)} compared with the standard order.` }
      : { title: `Decide the claim order: ${esc(what)} saves ${inr(ins.saving)}`, detail: `This page shows the standard order. <a href="#/overview/choice">See the two options</a>` });
  }
  const extras = cob.non_claimable_costs || [];
  (r.issues || []).filter((i) => !i.needs_user && (i.severity === "warning" || i.severity === "blocker") && !(extras.length && i.code === "NOT_CLAIMABLE")).forEach((i) => {
    const c = i.code === "BILL_UNPAID" && (r.claims || []).find((x) => (x.flags || []).includes("bill_unpaid"));
    items.push(c
      ? { title: `Pay the ${inr(c.billed_total_paise)} bill for ${esc(claimName(c.claim_id))} and keep the receipt`, detail: esc(i.resolution || i.message) }
      : { title: esc(i.message), detail: esc(i.resolution || "") });
  });
  const need = (r.preauth_requirements || []).filter((q) => q.required);
  [...new Set(need.map((q) => q.claim_id))].forEach((cid) => {
    const reqs = need.filter((q) => q.claim_id === cid);
    const plans = [...new Set(reqs.map((q) => q.plan_id))];
    const letters = (r.letters || []).filter((l) => l.claim_id === cid && plans.includes(l.plan_id));
    const sent = letters.filter((l) => l.status === "submitted");
    const date = claimOf(cid)?.service_start;
    const who = joinAnd(plans.map((p) => `${insurerOf(p)} (${PLAN_NAME[p] || p})`));
    const refs = sent.map((l) => l.submission?.reference_id).filter(Boolean);
    const state_ = sent.length === plans.length
      ? `The request letters are sent${refs.length ? ` (reference ${esc(refs.join(", "))})` : ""}. Check that each approval has arrived.`
      : `${sent.length} of ${plans.length} request letters sent. ${letters.length > sent.length ? "The rest are drafted and need sending." : ""}`;
    const why = [...new Set(reqs.map((q) => q.reason))].map(esc).join(" ");
    items.push({ title: `Get pre-approval from ${esc(who)} for ${esc(claimName(cid))}${date ? ` before ${fmtDate(date)}` : ""}`, detail: `${state_} ${why} <a href="#/letters">Read the letters</a>` });
  });
  extras.forEach((n) => {
    const doc = (r.documents || []).find((d) => d.doc_id === n.doc_id);
    items.push({ title: `Set aside ${n.approximate ? "about " : ""}${inr(n.amount_paise)} for the ${esc(String(n.description || "extra cost").toLowerCase())}`, detail: `It is not part of the insurance claim, so neither plan pays for it.${n.note ? ` Noted on the ${esc((doc?.doc_type || "document").replace(/_/g, " "))}: “${esc(n.note)}”` : ""}` });
  });
  const carry = (cob.carryover || []).filter((c) => c.amount_paise > 0);
  const note = carry.length ? `<div class="goodnews">${svg("info")}<p><b>Good to know.</b> ${carry.map((c) => `${inr(c.amount_paise)} of deductible ${esc(person(c.person_id))} met on ${esc(PLAN_NAME[c.plan_id] || c.plan_id)} also counts toward ${esc(c.next_plan_year)}`).join("; ")}. A deductible is what you pay before a plan starts paying.</p></div>` : "";
  if (!items.length && !note) return "";
  return `<section class="block" id="next"><div class="block-title"><h3>What to do next</h3><span class="aside">${items.length} ${items.length === 1 ? "step" : "steps"}, in order</span></div>
    ${items.length ? `<ol class="steps">${items.map((it, i) => `<li class="${it.tone || ""}"><span class="n">${i + 1}</span><div><h4>${it.title}</h4>${it.detail ? `<p>${it.detail}</p>` : ""}</div></li>`).join("")}</ol>` : `<p class="muted" style="padding:16px 0">Nothing needs doing right now.</p>`}
    ${note}</section>`;
}

function choicePanel(ins) {
  if (!ins) return "";
  const lines = (s) => ins.changed.map(([id]) => `<li>${esc(claimName(id))}: <b>${esc(orderText(s.claim_orders[id]))}</b></li>`).join("");
  const option = (s, title, current, best) => `<div class="opt ${best ? "best" : ""}"><div class="opt-top"><span class="k">${title}</span>${current ? `<span class="chip">Shown on this page</span>` : ""}</div>
    <div class="pay"><small>Your family pays</small><span class="num">${inr(s.household_oop_paise)}</span></div><ul>${lines(s)}</ul></div>`;
  const label = ins.usingBest
    ? (ins.other ? "Open the standard-order analysis" : "")
    : (ins.other ? "Open the analysis that uses this order" : "Run the analysis with this order");
  const action = label ? `<button type="button" class="${ins.usingBest ? "btn-ghost" : "btn-primary"}" data-action="switch-order">${esc(label)}</button>` : "";
  return `<section class="callout choice" id="choice">
    <div class="choice-head"><div class="k">Your choice</div>
      <h3>${ins.usingBest ? `You are using the order that saves <em class="num">${inr(ins.saving)}</em>` : `Change which plan you claim from first and save <em class="num">${inr(ins.saving)}</em>`}</h3>
      <p>When you hold more than one policy, India’s insurance regulator (IRDAI) lets you choose which one to claim from first. The order changes what you pay.</p></div>
    <div class="opts">${option(ins.std, "Standard order", ins.usingStd, false)}${option(ins.rec, "Recommended", ins.usingBest, true)}</div>
    <div class="choice-foot">${action}<a href="#/claims/scenarios">Compare all ${ins.count} possible orders</a></div></section>`;
}

function viewOverview() {
  const r = state.run;
  const cob = r?.cob;
  if (!cob) return r?.status === "running" ? progressPanel() : head("Your summary", "What your family pays", "") + pendingNote();
  const billed = cob.claims.reduce((s, c) => s + c.billed_paise, 0);
  const oop = cob.household_oop_paise;
  const ins = orderInsight();
  const names = cob.claims.map((c) => `${person(c.patient_id)}’s ${claimTitle(c.claim_id)}`);
  const extras = (cob.non_claimable_costs || []).filter((n) => n.amount_paise > 0);
  const extraLine = extras.length ? `<p class="hero-note">Plus ${extras.map((n) => `${n.approximate ? "about " : ""}${inr(n.amount_paise)} for the ${esc(String(n.description || "extra cost").toLowerCase())}`).join(" and ")}, which is outside the claim.</p>` : "";
  const bestLine = ins && !ins.usingBest ? `<p class="hero-note save">You could pay ${inr(ins.rec.household_oop_paise)} instead. <a href="#/overview/choice">See how</a></p>` : "";

  const cards = cob.claims.map((c) => {
    const claim = claimOf(c.claim_id);
    const p = c.primary, s = c.secondary, m = c.member_responsibility_paise;
    const pct = (v) => (c.billed_paise ? (v / c.billed_paise) * 100 : 0);
    const bar = [[p.paid_paise, nodeTint(p.plan_id)], [s.paid_paise, nodeTint(s.plan_id)], [m, flowColors.member]]
      .filter(([v]) => v > 0).map(([v, col]) => `<span style="flex-grow:${pct(v)};background:${col}"></span>`).join("");
    const bd = Object.entries(c.member_breakdown || {}).filter(([, v]) => v > 0).map(([k, v]) => `${SHARE_NAME[k] || k.replace(/_/g, " ")} ${inr(v)}`).join(", ");
    return `<article class="panel claim-card">
      <header><div><h3>${esc(person(c.patient_id))} · ${esc(claimTitle(c.claim_id))}</h3>
        <p class="sub">${esc(claim?.provider || "")}${claim ? ` · ${fmtRange(claim.service_start, claim.service_end)}` : ""}</p></div>
        <dl class="billed"><dt>${claim?.claim_type === "inpatient_planned" ? "Estimate" : "Bill"}</dt><dd class="num">${inr(c.billed_paise)}</dd></dl></header>
      <div class="split-bar" aria-hidden="true">${bar}</div>
      <ol class="payers">
        <li><span class="step">1</span><div class="who"><b>${esc(planLabel(p.plan_id))}</b><span><i class="swatch" style="background:${nodeTint(p.plan_id)}"></i>Pays first</span></div><span class="amt num">${inr(p.paid_paise)}</span></li>
        <li><span class="step">2</span><div class="who"><b>${esc(planLabel(s.plan_id))}</b><span><i class="swatch" style="background:${nodeTint(s.plan_id)}"></i>Pays second, towards what is left</span></div><span class="amt num">${inr(s.paid_paise)}</span></li>
        <li class="member"><span class="step">${svg("check", 'style="width:12px;height:12px;stroke:currentColor;fill:none;stroke-width:2"')}</span><div class="who"><b>${esc(person(c.patient_id))} pays</b><span>${esc(bd || "Nothing. The two plans cover it in full")}</span></div><span class="amt num ${m ? "" : "zero"}">${inr(m)}</span></li>
      </ol>
      <a class="card-link" href="#/claims">See the calculation ${svg("arrow")}</a></article>`;
  }).join("");

  const letters = (r.letters || []).map((l) => `<li><div class="ins"><b>${esc(l.insurer)} · ${esc(PLAN_NAME[l.plan_id])}</b><span>${esc(ROLE_NAME[l.role] || l.role)} · ${esc(person(l.patient_id))}’s ${esc(claimTitle(l.claim_id))}</span></div>
    <div class="chips">${statusChip(l.status)}${l.verification?.passed ? `<span class="chip ok">${svg("check")}Facts checked</span>` : `<span class="chip bad">Not verified</span>`}</div></li>`).join("");
  const details = VIEWS.filter((v) => v.detail).map((v) => `<li><a href="#/${v.id}">${svg(v.id)}<div><b>${esc(v.label)}</b><span>${esc(DETAIL_HINT[v.id])}</span></div>${svg("arrow")}</a></li>`).join("");

  return `<section class="hero"><div>
      <div class="eyebrow">${esc(joinAnd((r.household?.people || []).map((p) => p.name.split(" ")[0])) || "Your household")} · ${cob.claims.length} ${cob.claims.length === 1 ? "claim" : "claims"}</div>
      <h1>Your family pays <span class="figure">${inr(oop)}</span></h1>
      <p class="lede">For ${esc(joinAnd(names))}, your two insurers cover ${inr(billed - oop)} of ${inr(billed)}.</p>${bestLine}${extraLine}</div>
    <dl class="stats"><div class="stat"><dt>Bills &amp; estimates</dt><dd>${inr(billed)}</dd></div><div class="stat"><dt>Insurers pay</dt><dd>${inr(billed - oop)}</dd></div><div class="stat"><dt>You pay</dt><dd>${inr(oop)}</dd></div></dl></section>
    ${nextSteps(ins)}
    ${choicePanel(ins)}
    <section class="block"><div class="block-title"><h3>Who pays what</h3><span class="aside">When two plans cover one person, one pays first and the other pays towards what is left.</span></div>
    <div class="claims-grid">${cards}</div></section>
    <div class="two-col">
      <section><div class="block-title"><h3>Ready for you</h3><a class="aside" href="#/letters">Read the letters</a></div>
        <ul class="list preauth-list">${letters || `<li><span class="muted">No letters were needed for this analysis.</span></li>`}</ul>
        ${miniPlayer()}</section>
      <section><div class="block-title"><h3>How we worked this out</h3></div>
        <ul class="list details-list">${details}</ul></section>
    </div>`;
}

function briefingAudio(b) {
  if (!b?.audio_path || isSample()) return null;
  return artifact(`briefing/${b.audio_path.split(/[\\/]/).pop()}`);
}
function miniPlayer() {
  const b = (state.run?.briefings || [])[0];
  if (!b) return "";
  const src = briefingAudio(b);
  return `<div class="panel player">
    <button class="play" type="button" id="mini-play" ${src ? "" : "disabled"} aria-label="Play briefing">${svg("play", 'style="fill:currentColor"')}</button>
    <div><div class="ptitle"><b>Listen to a ${b.duration_s ? `${Math.round(b.duration_s / 60) || 1}-minute` : "short"} summary</b><span>${src ? (b.duration_s ? `${Math.round(b.duration_s)}s` : "") : "Text only"}</span></div>
      <div class="track"><span id="mini-track"></span></div></div>
    ${src ? `<audio id="mini-audio" preload="metadata" src="${esc(src)}"></audio>` : ""}</div>`;
}

function displayFlow(f) {
  const sink = f.nodes.find((n) => n.id === "member");
  const cats = new Set(f.links.filter((l) => l.target === "member" && l.source.startsWith("member:")).map((l) => l.source));
  if (!sink || !cats.size) return { ...f, nodes: f.nodes.map(billLabel) };
  return {
    ...f,
    nodes: f.nodes.filter((n) => n.id !== "member").map((n) => (cats.has(n.id) ? { ...n, label: `${sink.label} · ${n.label.toLowerCase()}` } : billLabel(n))),
    links: f.links.filter((l) => l.target !== "member"),
  };
}

function billLabel(n) {
  if (!n.id.startsWith("bill:")) return n;
  const id = n.id.slice(5);
  return { ...n, label: `${person(claimOf(id)?.patient_id)} · ${claimTitle(id)}` };
}

function nodeTint(plan) { return plan === "plan_b" ? flowColors.insurer2 : flowColors.insurer1; }

function viewFlow() {
  const flows = state.run?.cost_flows || [];
  if (!flows.length) return head("How we worked this out", "Where the money goes", "") + pendingNote();
  if (!flows.find((f) => f.claim_id === state.flow)) state.flow = flows[0].claim_id;
  const order = ["household", ...flows.map((f) => f.claim_id).filter((x) => x !== "household")].filter((x) => flows.find((f) => f.claim_id === x));
  const label = (id) => (id === "household" ? "Household" : `${person(claimOf(id)?.patient_id)} · ${claimTitle(id)}`);
  const toggle = `<div class="toggle" role="group" aria-label="Flow">${order.map((id) => `<button type="button" data-flow="${esc(id)}" aria-pressed="${id === state.flow}">${esc(label(id))}</button>`).join("")}</div>`;
  const f = flows.find((x) => x.claim_id === state.flow);
  const sum = (pred) => f.links.filter(pred).reduce((s, l) => s + l.value_paise, 0);
  const billed = sum((l) => l.source.startsWith("bill"));
  const pa = sum((l) => l.target === "plan_a");
  const pb = sum((l) => l.target === "plan_b");
  const member = sum((l) => l.target === "member") || (billed - pa - pb);
  return head("How we worked this out", "Where the money goes", "Each band is sized by rupees. Insurer payments in navy; what the member pays in coral.", toggle) +
    `<div class="panel sankey-wrap">${sankeySVG(displayFlow(f), { minBand: 4 }) || `<p class="muted">No flow data.</p>`}
      <div class="legend"><span><span class="swatch" style="background:${flowColors.insurer1}"></span>${esc(planLabel("plan_a"))}</span><span><span class="swatch" style="background:${flowColors.insurer2}"></span>${esc(planLabel("plan_b"))}</span><span><span class="swatch" style="background:${flowColors.member}"></span>Member pays</span><span class="muted">Zero-value flows are omitted.</span></div>
      <dl class="flow-summary"><div><dt>Billed</dt><dd>${inr(billed)}</dd></div><div><dt>${esc(planLabel("plan_a"))}</dt><dd>${inr(pa)}</dd></div><div><dt>${esc(planLabel("plan_b"))}</dt><dd>${inr(pb)}</dd></div><div class="${member ? "coral" : ""}"><dt>${state.flow === "household" ? "Household" : esc(person(claimOf(state.flow)?.patient_id))} pays</dt><dd>${inr(member)}</dd></div></dl></div>`;
}

function stepsTable(a) {
  const rows = (a.steps || []).map((s) => `<tr><td class="n">${s.step}</td><td>${esc(s.label)}</td><td class="formula">${esc(s.formula)}</td><td>${(s.rule_refs || []).map(clause).join(" ") || `<span class="dim">—</span>`}</td><td class="amt r">${s.result_paise ? inr(s.result_paise) : `<span class="dim">—</span>`}</td></tr>`).join("");
  return `<div class="panel adj"><div class="adj-head"><h4>${ROLE_NAME[a.role] || a.role}<span>${esc(planLabel(a.plan_id))}</span></h4><div class="paid"><small>Pays</small>${inr(a.paid_paise)}</div></div>
    <div class="table-wrap"><table class="data"><thead><tr><th>#</th><th>Step</th><th>Formula</th><th>Clause</th><th class="r">Amount</th></tr></thead><tbody>${rows}
    <tr class="total"><td></td><td colspan="3">${esc(PLAN_NAME[a.plan_id])} pays</td><td class="amt r">${inr(a.paid_paise)}</td></tr></tbody></table></div></div>`;
}

function viewClaims() {
  const cob = state.run?.cob;
  if (!cob) return head("How we worked this out", "Claim calculations", "") + pendingNote();
  const blocks = cob.claims.map((c) => {
    const claim = claimOf(c.claim_id);
    const m = c.member_responsibility_paise;
    const lines = (claim?.lines || []).map((l) => `<tr><td>${esc(l.description)}${(l.flags || []).length ? `<div style="margin-top:4px">${l.flags.map((f) => `<span class="cat">${esc(f.replace(/_/g, " "))}</span>`).join(" ")}</div>` : ""}</td><td class="mono">${esc(l.cpt || "—")}</td><td class="num r">${l.cpt_units}</td><td class="num r">${l.sessions}</td><td class="amt r">${inr(l.billed_paise)}</td></tr>`).join("");
    const inv = Object.entries(c.invariants || {}).map(([k, ok]) => `<li><span class="tick ${ok ? "" : "no"}">${svg(ok ? "check" : "cross")}</span>${esc(k.replace(/_/g, " ").replace(/\ble\b/g, "≤"))}</li>`).join("");
    return `<section class="claim-block">
      <div class="claim-head"><div><div class="eyebrow">${esc(c.claim_id)}</div><h2>${esc(person(c.patient_id))} · ${esc(claimTitle(c.claim_id))}</h2><p class="sub">${esc(claim?.provider || "")} · ${claim ? fmtRange(claim.service_start, claim.service_end) : ""} · ${inr(c.billed_paise)}</p></div>
        <dl class="result"><dt>${esc(person(c.patient_id))} pays</dt><dd class="${m ? "" : "zero"}">${inr(m)}</dd></dl></div>
      <div class="order"><div><p>${esc(c.order_rule)}</p><div class="chips">${(c.order_rule_refs || []).map(clause).join("")}</div></div>
        <div class="order-seq"><span class="pill first"><b>${esc(PLAN_NAME[c.order[0]])}</b> first</span>${svg("arrow")}<span class="pill"><b>${esc(PLAN_NAME[c.order[1]])}</b> second</span></div></div>
      <div class="adj-grid">${stepsTable(c.primary)}${stepsTable(c.secondary)}</div>
      <div class="sub-grid"><div><div class="sub-title">Line items</div><div class="panel"><div class="table-wrap"><table class="data"><thead><tr><th>Service</th><th>CPT</th><th class="r">Units</th><th class="r">Sessions</th><th class="r">Billed</th></tr></thead><tbody>${lines}</tbody></table></div></div></div>
        <div><div class="sub-title">Invariants</div><div class="panel panel-pad" style="padding:8px 20px"><ul class="list inv">${inv}</ul></div></div></div>
    </section>`;
  }).join("");
  const sc = cob.scenarios.map((s) => {
    const [code, ...rest] = s.label.split(":");
    const orders = Object.entries(s.claim_orders).map(([id, o]) => `<div>${esc(person(claimOf(id)?.patient_id))}: ${o.map((p) => esc(PLAN_NAME[p])).join(" → ")}</div>`).join("");
    const floater = Object.entries(s.floater_remaining_paise || {}).map(([k, v]) => `<div>${esc(PLAN_NAME[k] || k)} ${inr(v)}</div>`).join("") || "—";
    return `<tr class="${s.recommended ? "hl" : ""}"><td class="mono" style="font-weight:600">${esc(rest.length ? code : "")}</td><td>${esc(rest.length ? rest.join(":").trim() : s.label)}${s.recommended ? ` <span class="chip solid">Recommended</span>` : ""}<div class="muted" style="margin-top:4px;font-size:12px">${esc(s.rationale)}</div></td><td>${esc(BASIS_NAME[s.mode] || s.mode)}</td><td style="white-space:nowrap">${orders}</td><td class="num r" style="white-space:nowrap">${floater}</td><td class="amt r" style="font-family:var(--serif);font-size:16px${s.recommended ? ";color:var(--coral-deep)" : ""}">${inr(s.household_oop_paise)}</td></tr>`;
  }).join("");
  return head("How we worked this out", "Claim calculations", "How each plan’s share is computed under coordination of benefits (COB), step by step, with the clause behind every number. Hover a clause to read it.") + blocks +
    `<section class="block" id="scenarios"><div class="block-title"><h3>Scenario comparison</h3><span class="aside">What the family pays under each possible claim order</span></div>
      <div class="table-wrap"><table class="data"><thead><tr><th></th><th>Scenario</th><th>Basis</th><th>Claim order</th><th class="r">Floater left</th><th class="r">Household pays</th></tr></thead><tbody>${sc}</tbody></table></div></section>`;
}

function viewLetters() {
  const letters = state.run?.letters || [];
  if (!letters.length) return head("Pre-approval requests", "Letters to insurers", "") + pendingNote();
  const cur = letters.find((l) => l.letter_id === state.letter) || letters[0];
  state.letter = cur.letter_id;
  const items = letters.map((l) => `<button type="button" class="panel letter-item ${l.letter_id === cur.letter_id ? "active" : ""}" data-letter="${esc(l.letter_id)}">
    <div class="top"><span class="chip ${l.role === "primary" ? "solid" : ""}">${esc(ROLE_NAME[l.role] || l.role)}</span>${statusChip(l.status)}</div>
    <h4>${esc(l.insurer)} · ${esc(PLAN_NAME[l.plan_id])}</h4><p class="subj">${esc(l.subject)}</p>
    <dl><dt>Verification</dt><dd>${l.verification?.passed ? `<span class="chip ok">${svg("check")}${l.verification.claims_checked} facts checked</span>` : `<span class="chip bad">${(l.verification?.unsupported || []).length} unsupported</span>`}</dd>
      <dt>Reference</dt><dd class="mono">${esc(l.submission?.reference_id || "—")}</dd>
      <dt>Submitted</dt><dd>${l.submission ? fmtDateTime(l.submission.submitted_at) : "—"}</dd>
      <dt>Letter id</dt><dd class="mono">${esc(l.letter_id)}</dd></dl></button>`).join("");
  const pdf = isSample() ? `<span class="btn-ghost" aria-disabled="true" style="opacity:.5;cursor:not-allowed" title="PDFs are available for live runs">${svg("download")}PDF</span>`
    : `<a class="btn-ghost" href="${esc(artifact(`letters/${(cur.pdf_path || `${cur.letter_id}.pdf`).split(/[\\/]/).pop()}`))}" download>${svg("download")}Download PDF</a>`;
  return head("Pre-approval requests", "Letters to insurers", "A planned surgery needs each insurer’s approval in advance (pre-authorisation). Every amount, code and date in a letter is checked against the evidence ledger before it is submitted.") +
    `<div class="letters"><div>${items}</div><div class="panel preview"><div class="preview-bar"><span class="t">${esc(cur.subject)}</span>${pdf}</div>
      <iframe class="preview-frame" title="Letter preview" sandbox="" srcdoc="${esc(cur.html || "<p>No HTML preview.</p>")}"></iframe></div></div>`;
}

function viewAudio() {
  const bs = state.run?.briefings || [];
  if (!bs.length) return head("Spoken summary", "Audio briefing", "") + pendingNote();
  const cur = bs.find((b) => b.language === state.lang) || bs[0];
  state.lang = cur.language;
  const langName = { "en-IN": "English", "hi-IN": "हिन्दी · Hindi" };
  const src = briefingAudio(cur);
  return head("Spoken summary", "Audio briefing", "A short explainer of who pays what, written for the household and checked against the numbers.") +
    `<div class="tabs" role="tablist">${bs.map((b) => `<button type="button" role="tab" data-lang="${esc(b.language)}" aria-selected="${b.language === cur.language}">${esc(langName[b.language] || b.language)}</button>`).join("")}</div>
    <div class="brief"><div class="transcript" lang="${esc(cur.language)}">${highlightAmounts(cur.script)}</div>
      <aside class="brief-side"><div class="panel audio-box">${src ? `<audio controls preload="metadata" src="${esc(src)}"></audio>` : `<div class="none">${svg("info")}<span>Audio is not available for this run, so the briefing is shown as text. ${isSample() ? "Live runs attach a WAV file here." : ""}</span></div>`}</div>
      <dl><div><dt>Status</dt><dd>${statusChip(cur.status)}</dd></div><div><dt>Verification</dt><dd>${cur.verification?.passed ? `<span class="chip ok">${svg("check")}Passed</span>` : `<span class="chip bad">Failed</span>`}</dd></div>
        <div><dt>Facts checked</dt><dd class="num">${cur.verification?.claims_checked ?? "—"}</dd></div><div><dt>Attempts</dt><dd class="num">${cur.verification?.attempts ?? "—"}</dd></div>
        <div><dt>Duration</dt><dd class="num">${cur.duration_s ? `${Math.round(cur.duration_s)} s` : "—"}</dd></div></dl></aside></div>`;
}

function viewDocuments() {
  const docs = state.run?.documents || [];
  if (!docs.length) return head("Inputs", "Documents & evidence", "") + pendingNote();
  const cur = docs.find((d) => d.doc_id === state.doc) || docs[0];
  state.doc = cur.doc_id;
  const thumb = (d) => {
    const src = `/api/inputs/${encodeURIComponent(d.file)}`;
    const img = d.media_type.startsWith("image/") ? `<img src="${src}" alt="" loading="lazy">`
      : d.media_type === "application/pdf" ? `<img src="${src}/pages/1.png?dpi=60" alt="" loading="lazy">`
        : `<div class="ph" data-text-src="${src}"></div>`;
    return `<button type="button" class="panel thumb ${d.doc_id === cur.doc_id ? "active" : ""}" data-doc="${esc(d.doc_id)}"><div class="img">${img}</div><div class="cap"><b>${esc(d.doc_type.replace(/_/g, " "))}</b><span class="mono">${esc(d.file)}</span></div></button>`;
  };
  const viewer = (d) => {
    const src = `/api/inputs/${encodeURIComponent(d.file)}`;
    const pages = d.pages?.length ? d.pages : [{ page: 1, kind: "image" }];
    const body = d.media_type.startsWith("image/") ? `<figure><img src="${src}" alt="${esc(d.file)}"></figure>`
      : d.media_type === "application/pdf" ? pages.map((pg) => `<figure><img src="${src}/pages/${pg.page}.png" alt="${esc(d.file)} page ${pg.page}" loading="lazy"><figcaption>Page ${pg.page} of ${pages.length} · ${pg.kind === "text" ? "text layer" : "scanned image"}</figcaption></figure>`).join("")
        : `<pre class="doc-text" data-text-src="${src}" data-full="1"></pre>`;
    return `<section class="block"><div class="block-title"><h3>Source document · ${esc(d.doc_type.replace(/_/g, " "))}</h3><a class="btn-ghost" href="${src}" target="_blank" rel="noopener">${svg("doc")}Open original</a></div>
      <div class="doc-viewer">${body}</div></section>`;
  };
  const ev = Object.fromEntries(evidenceList().map((e) => [e.id, e]));
  const fields = Object.entries(cur.fields || {}).map(([k, f]) => {
    const open = state.openField === `${cur.doc_id}:${k}`;
    const c = Math.round((f.confidence ?? 0) * 100);
    const quotes = (f.evidence_ids || []).map((id) => ev[id]).filter(Boolean);
    return `<tr class="field-row ${open ? "open" : ""}" data-field="${esc(`${cur.doc_id}:${k}`)}"><td><span class="caret">›</span> <span class="field-key" title="${esc(k)}">${esc(fieldName(k))}</span></td><td>${fmtValue(k, f.value)}</td><td><span class="pill ${esc(f.status)}">${esc(f.status.replace(/_/g, " "))}</span></td><td><div class="conf"><div class="bar"><span class="${c < 80 ? "low" : ""}" style="width:${c}%"></span></div><small>${c}%</small></div></td></tr>` +
      (open ? `<tr class="ev-row"><td colspan="4">${quotes.length ? quotes.map((e) => `<blockquote>${esc(e.quote || "No quote recorded")}<div class="src">${esc(e.id)} · ${esc(e.source)}${e.page ? ` · p.${e.page}` : ""}${e.method ? ` · ${esc(e.method)}` : ""}</div></blockquote>`).join("") : `<span class="muted">No evidence attached.</span>`}</td></tr>` : "");
  }).join("");
  const li = (cur.line_items || []).map((l) => `<tr><td>${esc(l.description)}${l.corrected_by_hand ? ` <span class="chip warn">hand-corrected</span>` : ""}</td><td class="mono">${esc(l.code_on_document || "—")}</td><td class="num r">${l.units_printed ?? "—"} → ${l.units_final}</td><td class="amt r">${l.amount_printed_paise != null && l.amount_printed_paise !== l.amount_final_paise ? `<s class="dim">${inr(l.amount_printed_paise)}</s> ` : ""}${inr(l.amount_final_paise)}</td></tr>`).join("");
  const issues = (state.run.issues || []).map((i) => `<tr><td><span class="chip ${i.severity === "info" ? "" : i.severity === "warning" ? "warn" : "bad"}">${esc(i.severity)}</span></td><td class="mono">${esc(i.code)}</td><td>${esc(i.message)}${i.resolution ? `<div class="muted" style="margin-top:4px;font-size:12px">Resolved: ${esc(i.resolution)}</div>` : ""}</td><td>${i.needs_user ? `<span class="chip bad">Needs you</span>` : ""}</td></tr>`).join("");
  return head("How we worked this out", "Documents &amp; evidence", "The four inputs the agent read, what it extracted, and how sure it is. Expand a field to see the exact source text.") +
    `<div class="thumbs">${docs.map(thumb).join("")}</div>
    ${viewer(cur)}
    <section class="block"><div class="block-title"><h3>Extracted fields · ${esc(cur.doc_type.replace(/_/g, " "))}</h3><span class="aside">${esc((cur.methods_used || []).join(" · "))}</span></div>
      <div class="table-wrap"><table class="data"><thead><tr><th>Field</th><th>Value</th><th>Status</th><th>Confidence</th></tr></thead><tbody>${fields || `<tr><td colspan="4" class="muted">No fields.</td></tr>`}</tbody></table></div></section>
    ${li ? `<section class="block"><div class="block-title"><h3>Line items</h3></div><div class="table-wrap"><table class="data"><thead><tr><th>Description</th><th>Code on document</th><th class="r">Units</th><th class="r">Amount</th></tr></thead><tbody>${li}</tbody></table></div></section>` : ""}
    <section class="block"><div class="block-title"><h3>Issues</h3><span class="aside">${(state.run.issues || []).length} across the run</span></div>
      <div class="table-wrap"><table class="data"><thead><tr><th>Severity</th><th>Code</th><th>Detail</th><th></th></tr></thead><tbody>${issues}</tbody></table></div></section>`;
}

function traceEvents() { return [...state.trace.values()].sort((a, b) => a.seq - b.seq); }
function fmtTs(ts) {
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return "";
  return `${d.toLocaleTimeString("en-GB", { hour12: false })}.${String(d.getMilliseconds()).padStart(3, "0")}`;
}
function traceItem(e) {
  const tone = HOT.has(e.kind) ? "hot" : PASS.has(e.kind) ? "pass" : "";
  return `<li class="${tone}" data-seq="${e.seq}"><span class="ts">#${e.seq} · ${fmtTs(e.ts)}</span><span class="msg">${esc(e.message)}</span><span class="kind ${tone}">${esc(e.kind)}</span></li>`;
}
function traceBody() {
  const evs = traceEvents();
  const shown = state.kind === "all" ? evs : evs.filter((e) => e.kind === state.kind);
  const groups = [];
  shown.forEach((e) => {
    const last = groups[groups.length - 1];
    if (last && last.node === e.node) last.events.push(e);
    else groups.push({ node: e.node, events: [e] });
  });
  return groups.map((g) => `<div class="tl-group"><div class="tl-node">${esc(g.node)}<span>${g.events.length} event${g.events.length > 1 ? "s" : ""}</span></div><ul class="tl-events">${g.events.map(traceItem).join("")}</ul></div>`).join("")
    || `<div class="empty"><h3>No events yet</h3><p>${state.run?.status === "running" ? "Waiting for the agent to report." : "Nothing matches this filter."}</p></div>`;
}
function viewTrace() {
  const evs = traceEvents();
  const counts = evs.reduce((m, e) => ({ ...m, [e.kind]: (m[e.kind] || 0) + 1 }), {});
  const kinds = Object.keys(counts).sort((a, b) => (HOT.has(b) - HOT.has(a)) || a.localeCompare(b));
  const live = state.es ? `<span class="badge-live running"><i></i>Streaming live</span>` : "";
  return head("How we worked this out", "Agent activity", "Every node, tool call, retry and verification the agent made, in order. Recovery events are marked in coral.", live) +
    `<div class="filters" id="kind-filters"><button type="button" data-kind="all" aria-pressed="${state.kind === "all"}">All<span class="c">${evs.length}</span></button>${kinds.map((k) => `<button type="button" data-kind="${esc(k)}" aria-pressed="${state.kind === k}">${HOT.has(k) ? `<span class="swatch" style="background:var(--coral);border-radius:50%;width:6px;height:6px"></span>` : ""}${esc(k)}<span class="c">${counts[k]}</span></button>`).join("")}</div>
    <div class="timeline" id="timeline">${traceBody()}</div>`;
}

function viewAssumptions() {
  const as = state.run?.assumptions || [];
  const deg = state.run?.degradations || [];
  return head("How we worked this out", "Assumptions", "Everything the agent had to assume because the inputs or rules did not say. Each one is referenced from the numbers it affects.") +
    (deg.length ? `<div class="notice">${svg("alert")}<div><b>Degraded output.</b> ${deg.map(esc).join(" ")}</div></div>` : "") +
    (as.length ? `<div class="table-wrap"><table class="data"><thead><tr><th>ID</th><th>Category</th><th>Assumption</th></tr></thead><tbody>${as.map((a) => `<tr><td class="mono" style="white-space:nowrap">${esc(a.id)}</td><td><span class="cat">${esc(a.category.replace(/_/g, " "))}</span></td><td>${esc(a.text)}</td></tr>`).join("")}</tbody></table></div>` : pendingNote());
}

const RENDER = { overview: viewOverview, flow: viewFlow, claims: viewClaims, letters: viewLetters, audio: viewAudio, documents: viewDocuments, trace: viewTrace, assumptions: viewAssumptions };

function render({ animate = true } = {}) {
  renderNav();
  renderTopbar();
  const view = $("#view");
  view.innerHTML = state.run ? RENDER[state.view]() : `<div class="empty"><h3>Loading…</h3></div>`;
  if (animate) { view.classList.remove("view-enter"); void view.offsetWidth; view.classList.add("view-enter"); }
  view.querySelectorAll("[data-text-src]").forEach(async (el) => {
    try { const t = await (await fetch(el.dataset.textSrc)).text(); el.textContent = el.dataset.full ? t : t.slice(0, 400); } catch { }
  });
  wireMini();
}

function wireMini() {
  const a = $("#mini-audio"), btn = $("#mini-play"), track = $("#mini-track");
  if (!a || !btn) return;
  btn.onclick = () => (a.paused ? a.play() : a.pause());
  a.onplay = () => { btn.innerHTML = svg("pause", 'style="fill:currentColor"'); };
  a.onpause = () => { btn.innerHTML = svg("play", 'style="fill:currentColor"'); };
  a.ontimeupdate = () => { track.style.width = `${a.duration ? (a.currentTime / a.duration) * 100 : 0}%`; };
}

function route() {
  const [, v, anchor] = location.hash.split("/");
  state.view = VIEWS.some((x) => x.id === v) ? v : "overview";
  render();
  if (anchor) requestAnimationFrame(() => document.getElementById(anchor)?.scrollIntoView({ behavior: "smooth", block: "start" }));
  else window.scrollTo(0, 0);
}

function stopStream() { if (state.es) { state.es.close(); state.es = null; } }
function startStream(id) {
  stopStream();
  const es = new EventSource(`/api/runs/${encodeURIComponent(id)}/events`);
  state.es = es;
  let queued = false;
  es.addEventListener("trace", (msg) => {
    try {
      const e = JSON.parse(msg.data);
      if (state.runId !== id || state.trace.has(e.seq)) return;
      state.trace.set(e.seq, e);
    } catch { return; }
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      renderNav();
      if (state.view === "overview" && !state.run?.cob) render({ animate: false });
      if (state.view === "trace") {
        const tl = $("#timeline");
        if (tl) tl.innerHTML = traceBody();
      }
    });
  });
  es.addEventListener("done", async () => {
    stopStream();
    if (state.runId !== id) return;
    await refreshRuns();
    await loadRun(id, { stream: false });
  });
  es.onerror = () => { if (es.readyState === EventSource.CLOSED) stopStream(); };
}

async function loadExtras(id) {
  state.pending = [];
  state.evidence = [];
  if (isSample() || state.run?.status === "running") return;
  try {
    const raw = await getJSON(artifact("pending_questions.json"));
    const list = Array.isArray(raw) ? raw : raw?.questions || raw?.pending || [];
    state.pending = list.map((q) => (typeof q === "string" ? { text: q } : { id: q.id || q.issue_id, text: q.question || q.text || q.message || JSON.stringify(q) }));
  } catch { }
  if (!state.run?.evidence?.length) {
    try {
      const raw = await getJSON(artifact("evidence.json"));
      state.evidence = Array.isArray(raw) ? raw : raw?.evidence || Object.values(raw || {});
    } catch { }
  }
  if (state.runId !== id) state.pending = [];
}

async function loadRun(id, { stream = true } = {}) {
  state.runId = id;
  try {
    state.run = await getJSON(`/api/runs/${encodeURIComponent(id)}`);
  } catch (err) {
    toast("Could not load this analysis", err.message);
    return;
  }
  state.trace = new Map((state.run.trace || []).map((e) => [e.seq, e]));
  state.mode = state.run.mode || state.mode;
  await loadExtras(id);
  renderRuns();
  render({ animate: false });
  if (stream && !isSample() && (state.run.status === "running" || !state.trace.size)) startStream(id);
}

async function refreshRuns() {
  try { state.runs = await getJSON("/api/runs"); } catch { state.runs = []; }
}

async function startRun(mode = state.mode) {
  state.starting = true;
  renderRuns();
  try {
    const res = await getJSON("/api/runs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode }) });
    toast("Analysis started", "This takes a minute or two. Progress shows on Your summary.");
    await refreshRuns();
    if (!state.runs.find((r) => r.id === res.run_id)) state.runs.unshift({ id: res.run_id, mode: res.mode, created_at: new Date().toISOString(), status: "running" });
    stopStream();
    await loadRun(res.run_id);
    if (state.view !== "overview") location.hash = "#/overview";
    startStream(res.run_id);
  } catch (err) {
    toast(err.status === 501 ? "The analysis cannot run here yet" : "Could not start the analysis", err.message);
  } finally {
    state.starting = false;
    renderRuns();
  }
}

function switchOrder() {
  const ins = orderInsight();
  if (!ins) return;
  if (ins.other) { stopStream(); loadRun(ins.other.id).then(() => window.scrollTo(0, 0)); }
  else if (!ins.usingBest) startRun("irdai_choice");
}

function wire() {
  $("#run-select").addEventListener("change", (e) => { stopStream(); loadRun(e.target.value); });
  document.querySelectorAll(".segmented button").forEach((b) => b.addEventListener("click", () => { state.mode = b.dataset.mode; renderRuns(); }));
  $("#run-btn").addEventListener("click", () => startRun());
  window.addEventListener("hashchange", route);

  $("#view").addEventListener("click", (e) => {
    if (e.target.closest('[data-action="switch-order"]')) { switchOrder(); return; }
    const t = e.target.closest("[data-flow],[data-letter],[data-lang],[data-doc],[data-kind],[data-field]");
    if (!t) return;
    if (t.dataset.flow) state.flow = t.dataset.flow;
    else if (t.dataset.letter) state.letter = t.dataset.letter;
    else if (t.dataset.lang) state.lang = t.dataset.lang;
    else if (t.dataset.doc) { state.doc = t.dataset.doc; state.openField = null; }
    else if (t.dataset.kind) state.kind = t.dataset.kind;
    else if (t.dataset.field) state.openField = state.openField === t.dataset.field ? null : t.dataset.field;
    const y = window.scrollY;
    render({ animate: false });
    window.scrollTo(0, y);
  });

  const tip = $("#tooltip");
  const show = (el) => {
    const r = el.getBoundingClientRect();
    tip.innerHTML = `<div class="tid">${esc(el.dataset.tipId)}</div>${el.dataset.tip ? esc(el.dataset.tip) : `<span style="opacity:.6">No clause text in this run’s evidence.</span>`}`;
    tip.hidden = false;
    const w = tip.offsetWidth;
    tip.style.left = `${Math.min(window.innerWidth - w - 16, Math.max(16, r.left + r.width / 2 - w / 2))}px`;
    const below = r.bottom + 8 + tip.offsetHeight > window.innerHeight;
    tip.style.top = `${below ? r.top - tip.offsetHeight - 8 : r.bottom + 8}px`;
    requestAnimationFrame(() => tip.classList.add("show"));
  };
  const hide = () => { tip.classList.remove("show"); tip.hidden = true; };
  document.addEventListener("mouseover", (e) => { const el = e.target.closest("[data-tip-id]"); if (el) show(el); });
  document.addEventListener("mouseout", (e) => { if (e.target.closest("[data-tip-id]")) hide(); });
  document.addEventListener("focusin", (e) => { const el = e.target.closest("[data-tip-id]"); if (el) show(el); });
  document.addEventListener("focusout", hide);
  window.addEventListener("scroll", hide, { passive: true });
}

async function boot() {
  wire();
  await refreshRuns();
  const [, v] = location.hash.split("/");
  state.view = VIEWS.some((x) => x.id === v) ? v : "overview";
  render();
  try {
    const latest = await getJSON("/api/runs/latest");
    state.runId = latest.run_id;
    await loadRun(latest.run_id);
  } catch (err) {
    $("#view").innerHTML = empty("No analysis yet", err.message);
  }
}

boot();
