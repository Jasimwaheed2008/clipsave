const $ = id => document.getElementById(id);
let signup = false, current = "", me = null, pending = false, working = false;
const say = t => $("msg").textContent = t;
const status = (t, bad) => { $("status").textContent = t; $("status").classList.toggle("bad", !!bad); };
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function api(path, body, method) {
  let res;
  try {
    res = await fetch("/api/" + path, {
      method: method || (body ? "POST" : "GET"),
      headers: body ? {"Content-Type": "application/json"} : {},
      body: body && JSON.stringify(body)
    });
  } catch { throw new Error("No connection. Check your internet and try again."); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401 && !["login", "me"].includes(path)) { show(null); openAuth(); }
    const error = new Error(typeof data.detail === "string" ? data.detail : "Something went wrong. Please try again.");
    error.status = res.status;
    throw error;
  }
  return data;
}
function openAuth() { if (!$("auth").open) $("auth").showModal(); }
function show(user) {
  me = user;
  $("mine").hidden = !user;
  $("who").textContent = user ? user.name : "";
  $("account").textContent = user ? "Log out" : "Log in";
  if (user) loadHistory().catch(e => say(e.message));
}
async function loadHistory() {
  const rows = await api("history");
  $("history").replaceChildren(...rows.map(r => {
    const li = document.createElement("li"), a = document.createElement("a"), s = document.createElement("small");
    a.textContent = r.title; a.href = r.url; a.target = "_blank"; a.rel = "noopener noreferrer";
    s.textContent = (r.quality === "mp3" ? "MP3" : r.quality + "p") + ", " + new Date(r.at).toLocaleString();
    li.append(a, s); return li;
  }));
  if (!rows.length) $("history").textContent = "Your downloads will appear here.";
}
// Runs an action with the button disabled and reports any error where the person is looking.
async function busy(button, task, report = say) {
  button.disabled = true;
  try { await task(); } catch (e) { report(e.message, true); }
  button.disabled = false;
}

// Share menus often copy text around the link, or a link without https://
function cleanLink(text) {
  const m = text.match(/(https?:\/\/)?([\w-]+\.)*(youtube\.com|youtu\.be|tiktok\.com|facebook\.com|fb\.watch|fb\.com|instagram\.com)\/\S*/i);
  if (!m) return "";
  return m[1] ? m[0] : "https://" + m[0];
}
function lightChip() {
  const link = cleanLink($("url").value).toLowerCase();
  const site = /youtu/.test(link) ? "youtube" : /tiktok/.test(link) ? "tiktok"
    : /instagram/.test(link) ? "instagram" : link ? "facebook" : "";
  document.querySelectorAll(".chips li").forEach(li => li.classList.toggle("on", li.dataset.site === site));
}
$("url").oninput = lightChip;
if (navigator.clipboard?.readText) {
  $("paste").hidden = false;
  $("paste").onclick = async () => {
    try { $("url").value = await navigator.clipboard.readText(); lightChip(); }
    catch { say("Your browser blocked pasting. Long-press the box and choose Paste."); }
  };
}

$("swap").onclick = () => {
  signup = !signup;
  $("name").hidden = !signup; $("name").required = signup;
  $("password").autocomplete = signup ? "new-password" : "current-password";
  $("authTitle").textContent = $("authBtn").textContent = signup ? "Sign up" : "Log in";
  $("swap").textContent = signup ? "I already have an account" : "Create an account";
  $("authMsg").textContent = "";
};
$("authForm").onsubmit = e => {
  e.preventDefault();
  $("authMsg").textContent = "";
  busy($("authBtn"), async () => {
    const body = {email: $("email").value, password: $("password").value};
    if (signup) body.name = $("name").value;
    const user = await api(signup ? "signup" : "login", body);
    $("authForm").reset(); say(""); show(user);
    $("auth").close();
    if (pending) { pending = false; $("form").requestSubmit(); }
  }, t => $("authMsg").textContent = t);
};
$("close").onclick = () => $("auth").close();
$("auth").onclose = () => { if (!me) pending = false; };
$("account").onclick = () => busy($("account"), async () => {
  if (!me) return openAuth();
  await api("logout", null, "POST");
  $("result").hidden = true; $("url").value = ""; lightChip(); say(""); show(null);
});

$("form").onsubmit = e => {
  e.preventDefault();
  if ($("find").disabled || working) return;
  const url = cleanLink($("url").value);
  if (!url) return say("Paste a YouTube, TikTok, Facebook or Instagram link.");
  if (!me) { pending = true; return openAuth(); }
  busy($("find"), async () => {
    $("result").hidden = true; say("Finding video...");
    const v = await api("info", {url});
    current = url;
    $("thumb").hidden = !v.thumbnail;
    if (v.thumbnail) $("thumb").src = v.thumbnail;
    $("title").textContent = v.title || "Video";
    $("meta").textContent = [v.uploader, v.duration_string].filter(Boolean).join(", ");
    // Offer only sizes this video really has.
    const top = [360, 480, 720, 1080].find(q => q >= v.max) || 1080;
    for (const o of $("quality").options) o.disabled = v.max ? Number(o.value) > top : false;
    if ($("quality").selectedOptions[0]?.disabled !== false) $("quality").value = String(Math.min(top, 720));
    $("bar").hidden = true; $("again").hidden = true; status("");
    $("result").hidden = false; say("");
    $("result").scrollIntoView({block: "nearest"});
  });
};
// Some sites refuse to show their thumbnail elsewhere. Hide it instead of a broken picture.
$("thumb").onerror = () => $("thumb").hidden = true;

async function download() {
  const {id} = await api("download", {url: current, quality: $("quality").value});
  $("bar").hidden = false; $("bar").value = 0;
  let misses = 0;
  while (true) {
    let s;
    try { s = await api("progress/" + id); misses = 0; }
    catch (e) {
      // Retry network trouble, but not "logged out" or "download not found".
      if (e.status === 401 || e.status === 404 || ++misses > 15) throw e;
      await sleep(2000);
      continue;
    }
    if (s.status === "error") throw new Error(s.error);
    if (s.status === "done") break;
    if (s.status === "downloading") $("bar").value = s.percent; else $("bar").removeAttribute("value");
    status(s.status === "queued" ? "Waiting for your turn..."
      : s.status === "processing" ? "Preparing your file..."
      : "Downloading " + (s.part || "video") + " " + s.percent + "%");
    await sleep(700);
  }
  $("bar").value = 100;
  status("Done. Your file is saving.");
  const link = $("again");
  link.href = "/api/file/" + id;
  link.hidden = false;
  link.click();
  loadHistory().catch(() => {});
}
$("go").onclick = async () => {
  working = true; $("find").disabled = true; $("again").hidden = true; status("Starting...");
  await busy($("go"), download, (t, bad) => { $("bar").hidden = true; status(t, bad); });
  working = false; $("find").disabled = false;
};
$("clear").onclick = () => busy($("clear"), async () => {
  if ($("clear").textContent === "Clear") {
    $("clear").textContent = "Confirm clear";
    setTimeout(() => $("clear").textContent = "Clear", 3000);
    return;
  }
  await api("history", null, "DELETE"); $("clear").textContent = "Clear"; await loadHistory();
});
api("me").then(show).catch(() => show(null));
