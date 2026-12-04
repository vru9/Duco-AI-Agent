import { esc, inr } from "./format.js";

const COLORS = {
  bill: "#8A93A6",
  category: "#B8BDC9",
  member: "#FF6B5B",
  not_covered: "#C9CDD6",
  insurer1: "#14213D",
  insurer2: "#4F5E80",
};

const isMemberNode = (n) => n.kind === "member" || /^member(:|$)/.test(n.id);

function nodeColor(node) {
  if (isMemberNode(node)) return COLORS.member;
  if (node.kind === "insurer") {
    const t = `${node.id} ${node.label}`.toLowerCase();
    return /insurer2|plan_b|plan b/.test(t) ? COLORS.insurer2 : COLORS.insurer1;
  }
  return COLORS[node.kind] || COLORS.bill;
}

export function sankeySVG(flow, { width = 1040, minBand = 3 } = {}) {
  const all = Object.fromEntries(flow.nodes.map((n) => [n.id, n]));
  const links = flow.links
    .filter((l) => all[l.source] && all[l.target] && Number(l.value_paise) > 0)
    .map((l) => ({ ...l, value: Number(l.value_paise) }));
  const used = new Set(links.flatMap((l) => [l.source, l.target]));
  const nodes = flow.nodes.filter((n) => used.has(n.id)).map((n) => ({ ...n, in: [], out: [] }));
  const byId = Object.fromEntries(nodes.map((n) => [n.id, n]));
  links.forEach((l) => { byId[l.source].out.push(l); byId[l.target].in.push(l); });
  if (!nodes.length || !links.length) return "";

  const depth = {};
  const visit = (n, d, seen) => {
    if (seen.has(n.id)) return;
    depth[n.id] = Math.max(depth[n.id] ?? 0, d);
    const next = new Set(seen).add(n.id);
    n.out.forEach((l) => visit(byId[l.target], d + 1, next));
  };
  nodes.filter((n) => !n.in.length).forEach((n) => visit(n, 0, new Set()));
  nodes.forEach((n) => { depth[n.id] ??= 0; });
  const maxDepth = Math.max(...Object.values(depth));
  nodes.forEach((n) => { if (!n.out.length && n.in.length) depth[n.id] = maxDepth; });

  const cols = Array.from({ length: maxDepth + 1 }, () => []);
  const rank = (n) => (isMemberNode(n) ? 2 : n.kind === "not_covered" ? 1 : 0);
  nodes.forEach((n, i) => { n.idx = i; cols[depth[n.id]].push(n); });
  cols.forEach((c) => c.sort((a, b) => rank(a) - rank(b) || a.idx - b.idx));

  const padTop = 28;
  const innerH = 360;
  const gap = 36;
  const nodeW = 12;
  const left = 196;
  const right = 236;
  const value = (n) => Math.max(n.in.reduce((s, l) => s + l.value, 0), n.out.reduce((s, l) => s + l.value, 0));
  const k = Math.min(...cols.map((c) => {
    const tot = c.reduce((s, n) => s + value(n), 0);
    return tot > 0 ? (innerH - gap * (c.length - 1)) / tot : Infinity;
  }));
  links.forEach((l) => { l.h = l.value > 0 ? Math.max(minBand, l.value * k) : 0; });
  nodes.forEach((n) => {
    n.value = value(n);
    n.h = Math.max(n.in.reduce((s, l) => s + l.h, 0), n.out.reduce((s, l) => s + l.h, 0), 2);
  });

  const span = width - left - right - nodeW;
  let height = 0;
  cols.forEach((c, ci) => {
    const x = left + (maxDepth ? (span * ci) / maxDepth : 0);
    const total = c.reduce((s, n) => s + n.h, 0) + gap * (c.length - 1);
    let y = padTop + Math.max(0, (innerH - total) / 2);
    c.forEach((n) => { n.x = x; n.y = y; y += n.h + gap; });
    height = Math.max(height, y - gap);
  });
  const H = Math.ceil(height + padTop + 8);

  nodes.forEach((n) => {
    n.out.sort((a, b) => byId[a.target].y - byId[b.target].y);
    n.in.sort((a, b) => byId[a.source].y - byId[b.source].y);
    let so = 0;
    n.out.forEach((l) => { l.sy = n.y + so; so += l.h; });
    let ti = 0;
    n.in.forEach((l) => { l.ty = n.y + ti; ti += l.h; });
  });

  const parts = [];
  const labels = [];
  links.forEach((l) => {
    const s = byId[l.source];
    const t = byId[l.target];
    const x0 = s.x + nodeW;
    const x1 = t.x;
    const xm = (x0 + x1) / 2;
    const color = nodeColor(t);
    const isMember = isMemberNode(t);
    const title = `${esc(s.label)} → ${esc(t.label)}: ${inr(l.value)}`;
    if (l.h === 0) {
      const y0 = l.sy + 0.5;
      const y1 = l.ty + 0.5;
      parts.push(`<path d="M${x0},${y0} C${xm},${y0} ${xm},${y1} ${x1},${y1}" fill="none" stroke="${color}" stroke-width="1.25" stroke-dasharray="3 4"><title>${title}</title></path>`);
      labels.push({ x: xm, y: (y0 + y1) / 2, text: inr(l.value), member: isMember });
      return;
    }
    const a0 = l.sy, b0 = l.sy + l.h, a1 = l.ty, b1 = l.ty + l.h;
    parts.push(`<path class="link${isMember ? " member" : ""}" d="M${x0},${a0} C${xm},${a0} ${xm},${a1} ${x1},${a1} L${x1},${b1} C${xm},${b1} ${xm},${b0} ${x0},${b0} Z" fill="${color}"><title>${title}</title></path>`);
    const t0 = 0.22, u = 1 - t0;
    const lx = u ** 3 * x0 + 3 * u * t0 * xm + t0 ** 3 * x1;
    const ly = (u ** 3 + 3 * u * u * t0) * (a0 + b0) / 2 + (3 * u * t0 * t0 + t0 ** 3) * (a1 + b1) / 2;
    labels.push({ x: lx, y: ly, text: inr(l.value), member: isMember });
  });

  const groups = {};
  labels.forEach((lb) => { (groups[Math.round(lb.x)] ||= []).push(lb); });
  Object.values(groups).forEach((g) => {
    g.sort((a, b) => a.y - b.y);
    for (let i = 1; i < g.length; i++) if (g[i].y - g[i - 1].y < 16) g[i].y = g[i - 1].y + 16;
  });
  labels.forEach((lb) => {
    parts.push(`<text class="link-label" x="${lb.x}" y="${lb.y + 4}" text-anchor="middle" style="paint-order:stroke;stroke:#FBF7F0;stroke-width:5px;stroke-linejoin:round"${lb.member ? ' font-weight="600" fill="#C8402F"' : ""}>${esc(lb.text)}</text>`);
  });

  nodes.forEach((n) => {
    const color = nodeColor(n);
    parts.push(`<rect x="${n.x}" y="${n.y}" width="${nodeW}" height="${n.h}" rx="2" fill="${color}"><title>${esc(n.label)}: ${inr(n.value)}</title></rect>`);
    const d = depth[n.id];
    const cy = n.y + n.h / 2;
    const member = isMemberNode(n) ? " member" : "";
    if (d === 0) {
      parts.push(`<text class="node-label" x="${n.x - 12}" y="${cy - 3}" text-anchor="end">${esc(n.label)}</text>`);
      parts.push(`<text class="node-value${member}" x="${n.x - 12}" y="${cy + 16}" text-anchor="end">${inr(n.value)}</text>`);
    } else if (d === maxDepth) {
      parts.push(`<text class="node-label" x="${n.x + nodeW + 12}" y="${cy - 3}">${esc(n.label)}</text>`);
      parts.push(`<text class="node-value${member}" x="${n.x + nodeW + 12}" y="${cy + 16}">${inr(n.value)}</text>`);
    } else {
      parts.push(`<text class="node-label" x="${n.x + nodeW / 2}" y="${n.y - 22}" text-anchor="middle">${esc(n.label)}</text>`);
      parts.push(`<text class="node-value" x="${n.x + nodeW / 2}" y="${n.y - 6}" text-anchor="middle">${inr(n.value)}</text>`);
    }
  });

  const top = Math.min(0, ...nodes.filter((n) => depth[n.id] > 0 && depth[n.id] < maxDepth).map((n) => n.y - 40));
  return `<svg class="sankey" viewBox="0 ${top} ${width} ${H - top}" role="img" aria-label="Cost flow for ${esc(flow.claim_id)}">${parts.join("")}</svg>`;
}

export const flowColors = COLORS;
