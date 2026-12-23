// Shared helpers. Text from the web and brokers is always added with textContent, never as HTML,
// so a listing cannot put its own code into this page.
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "onclick") node.addEventListener("click", v);
    else if (k === "class") node.className = v;
    else if (v !== false && v != null) node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat(Infinity)) if (c != null && c !== false) node.append(c instanceof Node ? c : String(c));
  return node;
}
function safeLink(url, text) {   // only real web links become clickable
  return /^https?:\/\//i.test(url || "") ? el("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, text) : null;
}
function goTo(url) {               // the same check, drawn as a button
  const a = safeLink(url, "Go to Listing");
  if (a) a.className = "button";
  return a;
}
async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Something went wrong (error " + r.status + ").");
  return data;
}
function ago(time) {
  const min = Math.round((Date.now() - new Date(time)) / 60000);
  return min < 1 ? "just now" : min < 60 ? min + " min ago" : min < 1440 ? Math.round(min / 60) + " h ago" : Math.round(min / 1440) + " days ago";
}
const MARK = { confirmed: "✓", unknown: "?", contradicted: "✕" };
