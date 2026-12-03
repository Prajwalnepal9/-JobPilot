const $ = (id) => document.getElementById(id);
const say = (t) => ($("msg").textContent = t);
chrome.storage.local.get(["server", "token"]).then((v) => { $("server").value = v.server || ""; $("token").value = v.token || ""; });

$("save").onclick = async () => {
  try {
    const url = new URL($("server").value.trim());
    const local = ["localhost", "127.0.0.1"].includes(url.hostname);
    if (url.protocol !== "https:" && !local) return say("Use an https:// address.");
    const ok = await chrome.permissions.request({ origins: [`${url.protocol}//${url.hostname}/*`] });
    if (!ok) return say("Permission is needed to reach your server.");
    await chrome.storage.local.set({ server: url.origin, token: $("token").value.trim() });
    say("Saved.");
  } catch { say("Enter a valid server address."); }
};

$("fill").onclick = async () => {
  const { server, token } = await chrome.storage.local.get(["server", "token"]);
  if (!server || !token) return say("Save your server and token first.");
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  try {
    const r = await fetch(`${server}/api/ext/autofill?url=${encodeURIComponent(tab.url)}`, { headers: { Authorization: `Bearer ${token}` } });
    if (!r.ok) return say(r.status === 401 ? "Token rejected. Create a new one." : "Server error.");
    const data = await r.json();
    const [res] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: fillForm, args: [data] });
    say(`Filled ${res.result} fields. Review everything, attach your CV, then submit yourself.`);
  } catch { say("Could not fill this page."); }
};

// Runs inside the job page. Never clicks submit and never overwrites existing input.
function fillForm(d) {
  const rules = [
    [/first.?name|given.?name/, d.first_name], [/last.?name|family.?name|surname/, d.last_name],
    [/e-?mail/, d.email], [/phone|mobile|\btel\b/, d.phone], [/linkedin/, d.linkedin],
    [/website|portfolio/, d.website], [/cover.?letter/, d.cover_letter],
    [/full.?name|your name|^name\b|_systemfield_name/, d.full_name], [/location|city/, d.location],
  ];
  let count = 0;
  document.querySelectorAll("input, textarea").forEach((el) => {
    if (["hidden", "file", "password", "checkbox", "radio", "submit"].includes(el.type) || el.value || el.disabled) return;
    const label = el.labels && el.labels[0] ? el.labels[0].innerText : "";
    const key = [label, el.name, el.id, el.placeholder, el.getAttribute("aria-label"), el.autocomplete].join(" ").toLowerCase().trim();
    const hit = rules.find(([re, v]) => v && (re.test(label.toLowerCase().trim()) || re.test(key)));
    if (!hit) return;
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value").set.call(el, hit[1]);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.style.outline = "2px solid #3b4ef0";
    count++;
  });
  return count;
}
