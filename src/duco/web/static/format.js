export function groupIndian(n) {
  const s = String(n);
  if (s.length <= 3) return s;
  let head = s.slice(0, -3);
  const tail = s.slice(-3);
  const parts = [];
  while (head.length > 2) {
    parts.unshift(head.slice(-2));
    head = head.slice(0, -2);
  }
  if (head) parts.unshift(head);
  return `${parts.join(",")},${tail}`;
}

export function inr(paise, { symbol = true, decimals = false } = {}) {
  if (paise === null || paise === undefined || Number.isNaN(Number(paise))) return "—";
  const n = Math.round(Number(paise));
  const sign = n < 0 ? "-" : "";
  const abs = Math.abs(n);
  const rupee = Math.floor(abs / 100);
  const p = abs % 100;
  const body = groupIndian(rupee) + (decimals || p ? `.${String(p).padStart(2, "0")}` : "");
  return `${sign}${symbol ? "₹" : ""}${body}`;
}

const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
export const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ESC[c]);

export function fmtDate(iso, opts = { day: "numeric", month: "short", year: "numeric" }) {
  if (!iso) return "—";
  const d = new Date(iso.length === 10 ? `${iso}T00:00:00` : iso);
  return Number.isNaN(d.getTime()) ? esc(iso) : d.toLocaleDateString("en-IN", opts);
}

export function fmtDateTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return esc(iso);
  return `${d.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}, ${d.toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })}`;
}

export function fmtRange(a, b) {
  if (!a) return "—";
  if (!b || a === b) return fmtDate(a);
  const da = new Date(`${a}T00:00:00`);
  const db = new Date(`${b}T00:00:00`);
  if (da.getFullYear() === db.getFullYear() && da.getMonth() === db.getMonth()) {
    return `${da.getDate()}–${fmtDate(b)}`;
  }
  return `${fmtDate(a, { day: "numeric", month: "short" })} – ${fmtDate(b)}`;
}

export function highlightAmounts(text) {
  return esc(text).replace(/(₹\s?[0-9]+(?:,[0-9]+)*(?:\.[0-9]{1,2})?)/g, "<mark>$1</mark>");
}

export function fmtValue(key, value) {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "number" && /(total|amount|paise|brace|received|billed)/i.test(key)) return inr(value);
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return esc(value);
}
