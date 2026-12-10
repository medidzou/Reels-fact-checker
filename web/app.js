"use strict";

const KEY_STORAGE = "transcript.accessKey";
const HISTORY_STORAGE = "transcript.history";
const HISTORY_MAX = 20;
const RECENT_COUNT = 3;
const POLL_MS = 1500;
// Longest URL-encoded transcript sent in a ?q= link; beyond that we copy and open the home page.
const URL_PREFILL_LIMIT = 7000;

const PLATFORMS = {
  instagram: "Instagram", youtube: "YouTube", tiktok: "TikTok", facebook: "Facebook", x: "X",
  threads: "Threads", reddit: "Reddit", linkedin: "LinkedIn", vimeo: "Vimeo", snapchat: "Snapchat",
  twitch: "Twitch", dailymotion: "Dailymotion", generic: "Page web", upload: "Fichier envoyé",
  telegram: "Telegram",
};
// Host → platform, only to label the link while it is being fetched (the server decides for real).
const HOSTS = [
  [/(^|\.)instagram\.com$/, "instagram"], [/(^|\.)(youtube\.com|youtu\.be)$/, "youtube"],
  [/(^|\.)tiktok\.com$/, "tiktok"], [/(^|\.)(x\.com|twitter\.com)$/, "x"],
  [/(^|\.)(facebook\.com|fb\.watch|fb\.com)$/, "facebook"], [/(^|\.)threads\.(net|com)$/, "threads"],
  [/(^|\.)reddit\.com$/, "reddit"], [/(^|\.)linkedin\.com$/, "linkedin"], [/(^|\.)vimeo\.com$/, "vimeo"],
  [/(^|\.)snapchat\.com$/, "snapchat"], [/(^|\.)twitch\.tv$/, "twitch"],
  [/(^|\.)(dailymotion\.com|dai\.ly)$/, "dailymotion"],
];
const METHODS = {
  subtitles: "sous-titres publiés avec la vidéo",
  whisper: "transcrit par Whisper",
  gemini: "transcrit par Gemini",
  post_text: "texte du post (pas de vidéo)",
};
const LANGUAGES = {
  fr: "français", en: "anglais", es: "espagnol", de: "allemand", it: "italien", pt: "portugais",
  ar: "arabe", nl: "néerlandais", ru: "russe", tr: "turc", ja: "japonais", zh: "chinois", ko: "coréen",
};
const STAGES = {
  queued: "En attente d'une place…",
  fetching: "Récupération du contenu…",
  transcribing: "Transcription en cours…",
};
const ASSISTANTS = {
  chatgpt: { label: "ChatGPT", home: "https://chatgpt.com/", prefill: (q) => `https://chatgpt.com/?q=${q}` },
  claude: { label: "Claude", home: "https://claude.ai/new", prefill: (q) => `https://claude.ai/new?q=${q}` },
  gemini: { label: "Gemini", home: "https://gemini.google.com/app", prefill: null },
};
const CHEVRON = '<svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>';

const $ = (selector) => document.querySelector(selector);
const state = {
  current: null, busy: false, runId: 0, timer: null,
  config: { auth_required: false, max_upload_mb: 25 },
};

/* ---------------------------------------------------------------- helpers */

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const isWide = () => matchMedia("(min-width: 960px)").matches;

function findUrl(text) {
  const match = (text || "").match(/https?:\/\/[^\s<>"'«»]+/i);
  return match ? match[0].replace(/[.,;:!?)\]}]+$/, "") : null;
}

function platformOf(url) {
  try {
    const host = new URL(url).hostname.toLowerCase();
    const found = HOSTS.find(([pattern]) => pattern.test(host));
    return found ? found[1] : "generic";
  } catch {
    return "generic";
  }
}

function toast(text) {
  const el = $("#toast");
  el.textContent = text;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 3600);
}

function showMessage(text) {
  const el = $("#message");
  el.textContent = text || "";
  el.hidden = !text;
}

function legacyCopy(text) {
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.className = "offscreen";
  document.body.append(area);
  area.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { ok = false; }
  area.remove();
  return ok;
}

function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text).then(() => true, () => legacyCopy(text));
  }
  return Promise.resolve(legacyCopy(text));
}

function formatDuration(seconds) {
  if (!seconds) return null;
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.round(seconds / 60);
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, "0")}`;
}

function timeAgo(timestamp) {
  const minutes = Math.round((Date.now() - timestamp) / 60000);
  if (minutes < 1) return "à l'instant";
  if (minutes < 60) return `il y a ${minutes} min`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `il y a ${hours} h`;
  const days = Math.round(hours / 24);
  if (days === 1) return "hier";
  if (days < 7) return `il y a ${days} jours`;
  return new Date(timestamp).toLocaleDateString("fr-FR", { day: "numeric", month: "short" });
}

function slug(text) {
  return (text || "transcript")
    .normalize("NFD").replace(/[̀-ͯ]/g, "")
    .toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 60) || "transcript";
}

/* ---------------------------------------------------------------- views */

// One screen at a time on a phone (form → progress → transcript), side by side on a wide screen.
function updateView() {
  const hasResult = !$("#result").hidden;
  document.body.classList.toggle("is-busy", state.busy);
  document.body.classList.toggle("has-result", hasResult && !state.busy);
  const back = $("#back-button");
  back.hidden = !(state.busy || hasResult);
  $("#back-label").textContent = state.busy ? "Annuler" : "Nouveau lien";
}

function showHome() {
  $("#result").hidden = true;
  $("#actions").hidden = true;
  state.current = null;
  updateView();
  window.scrollTo(0, 0);
  if (isWide()) $("#link-input").focus();
}

/* ---------------------------------------------------------------- API */

function askKey() {
  const dialog = $("#key-dialog");
  const input = $("#key-input");
  input.value = "";
  return new Promise((resolve, reject) => {
    dialog.addEventListener("close", () => {
      if (dialog.returnValue === "ok" && input.value.trim()) {
        localStorage.setItem(KEY_STORAGE, input.value.trim());
        resolve();
      } else {
        reject(new Error("Clé d'accès requise pour utiliser l'app."));
      }
    }, { once: true });
    dialog.showModal();
    input.focus();
  });
}

async function api(path, options = {}, retried = false) {
  const headers = new Headers(options.headers || {});
  const key = localStorage.getItem(KEY_STORAGE);
  if (key) headers.set("X-Access-Key", key);
  let response;
  try {
    response = await fetch(path, { ...options, headers });
  } catch {
    throw new Error("Pas de connexion au serveur. Vérifie ta connexion et réessaie.");
  }
  let data = null;
  try { data = await response.json(); } catch { data = null; }
  if (response.status === 401 && !retried) {
    localStorage.removeItem(KEY_STORAGE);
    await askKey();
    return api(path, options, true);
  }
  if (!response.ok) throw new Error((data && data.error) || `Erreur ${response.status}.`);
  return data;
}

/* ---------------------------------------------------------------- progress */

function setBusy(busy) {
  state.busy = busy;
  $("#submit-button").disabled = busy;
  $("#paste-button").disabled = busy;
  $("#file-input").disabled = busy;
  updateView();
}

function showSource(platform, text) {
  $("#progress-platform").textContent = PLATFORMS[platform] || "Lien";
  $("#progress-url").textContent = (text || "").replace(/^https?:\/\/(www\.)?/i, "");
}

function showProgress(stage) {
  const panel = $("#progress");
  panel.hidden = false;
  $("#progress-label").textContent = STAGES[stage] || STAGES.queued;
  const order = ["fetching", "transcribing", "done"];
  const index = Math.max(order.indexOf(stage), 0);
  for (const item of panel.querySelectorAll("[data-step]")) {
    const position = order.indexOf(item.dataset.step);
    item.classList.toggle("is-active", position === index);
    item.classList.toggle("is-done", position < index);
    if (position === index) item.append($("#progress-live"));
  }
  if (!state.timer) {
    const started = Date.now();
    $("#progress-time").textContent = "";
    state.timer = setInterval(() => {
      $("#progress-time").textContent = `${Math.round((Date.now() - started) / 1000)} s écoulées`;
    }, 1000);
  }
}

function hideProgress() {
  $("#progress").hidden = true;
  clearInterval(state.timer);
  state.timer = null;
  $("#progress-time").textContent = "";
}

/* ---------------------------------------------------------------- result */

function detailsLine(result) {
  const source = result.source || {};
  const parts = [];
  // The platform leads the line ("Sur YouTube"); a file or a plain web page has no "Sur".
  const platform = PLATFORMS[source.platform];
  if (platform) parts.push(["upload", "generic"].includes(source.platform) ? platform : `Sur ${platform}`);
  if (source.author) parts.push(`par ${source.author}`);
  const duration = formatDuration(source.duration);
  if (duration) parts.push(duration);
  if (METHODS[result.method]) parts.push(METHODS[result.method]);
  if (result.language) parts.push(`en ${LANGUAGES[result.language] || result.language}`);
  if (!parts.length) return "";
  const line = parts.join(", ");
  return `${line.charAt(0).toUpperCase()}${line.slice(1)}.`;
}

function render(result) {
  state.current = result;
  const source = result.source || {};
  $("#sheet-title").textContent = source.title || "";
  $("#sheet-details").textContent = detailsLine(result);

  const link = $("#sheet-source");
  link.hidden = !source.url;
  if (source.url) link.href = source.url;

  const transcript = result.transcript || "";
  $("#sheet-notice").hidden = Boolean(transcript);
  $("#sheet-notice").textContent = result.notice || "";
  $("#sheet-text").textContent = transcript;

  const caption = $("#sheet-caption");
  caption.hidden = !result.caption;
  caption.open = !transcript;
  $("#sheet-caption-text").textContent = result.caption || "";

  $("#result").hidden = false;
  $("#actions").hidden = !transcript;
  updateView();
  window.scrollTo(0, 0);
}

/* ---------------------------------------------------------------- jobs */

async function follow(jobId, alive) {
  while (alive()) {
    const job = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
    if (job.status === "done") return job.result;
    if (job.status === "error") throw new Error(job.error || "La transcription a échoué.");
    if (alive()) showProgress(job.stage);
    await sleep(POLL_MS);
  }
  return null;
}

async function run(createJob, platform, label) {
  if (state.busy) return;
  const runId = ++state.runId;
  const alive = () => runId === state.runId;
  showMessage("");
  $("#result").hidden = true;
  $("#actions").hidden = true;
  showSource(platform, label);
  setBusy(true);
  showProgress("queued");
  window.scrollTo(0, 0);
  try {
    const jobId = await createJob();
    if (!alive()) return;
    const result = await follow(jobId, alive);
    if (!alive() || !result) return;
    hideProgress();
    setBusy(false);
    render(result);
    saveHistory(result);
    renderRecent();
  } catch (error) {
    if (!alive()) return;
    hideProgress();
    setBusy(false);
    showMessage(error.message);
  }
}

// The server keeps working, but the page stops waiting and goes back to the form.
function cancel() {
  state.runId += 1;
  hideProgress();
  setBusy(false);
  showHome();
}

function transcribeLink(text) {
  const url = findUrl(text);
  if (!url) {
    showMessage("Colle un lien qui commence par http:// ou https://.");
    $("#link-input").focus();
    return;
  }
  $("#link-input").value = url;
  run(async () => {
    const job = await api("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
    return job.id;
  }, platformOf(url), url);
}

function transcribeFile(file) {
  if (!file) return;
  const max = state.config.max_upload_mb * 1024 * 1024;
  if (file.size > max) {
    showMessage(`Fichier trop volumineux (${state.config.max_upload_mb} Mo maximum).`);
    return;
  }
  run(async () => {
    const body = new FormData();
    body.append("file", file, file.name);
    const job = await api("/api/jobs", { method: "POST", body });
    return job.id;
  }, "upload", file.name);
}

/* ---------------------------------------------------------------- actions */

function openAssistant(name) {
  const assistant = ASSISTANTS[name];
  const text = (state.current && state.current.transcript) || "";
  if (!assistant || !text) return;
  const encoded = encodeURIComponent(text);
  const prefilled = assistant.prefill && encoded.length <= URL_PREFILL_LIMIT;
  // Copy first, while this page still has focus, then open the assistant.
  const copied = copyText(text);
  window.open(prefilled ? assistant.prefill(encoded) : assistant.home, "_blank", "noopener");
  copied.then((ok) => {
    if (prefilled) toast(`${assistant.label} s'ouvre avec le transcript.`);
    else if (ok) toast(`Copié. ${assistant.label} s'ouvre : colle le texte dans la zone de message.`);
    else toast("Copie impossible : sélectionne le texte à la main.");
  });
}

async function handleAction(action) {
  const result = state.current;
  if (!result || !result.transcript) return;
  if (action === "copy") {
    toast((await copyText(result.transcript)) ? "Transcript copié." : "Copie impossible : sélectionne le texte à la main.");
  } else if (action === "share") {
    try {
      await navigator.share({ text: result.transcript });
    } catch (error) {
      if (error && error.name !== "AbortError") toast("Partage impossible sur cet appareil.");
    }
  } else if (action === "download") {
    const blob = new Blob([result.transcript + "\n"], { type: "text/plain;charset=utf-8" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `${slug(result.source && result.source.title)}.txt`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  } else {
    openAssistant(action);
  }
}

/* ---------------------------------------------------------------- history */

function readHistory() {
  try {
    const items = JSON.parse(localStorage.getItem(HISTORY_STORAGE) || "[]");
    return Array.isArray(items) ? items : [];
  } catch {
    return [];
  }
}

function saveHistory(result) {
  if (!result.transcript && !result.caption) return;
  const entry = { ...result, saved_at: Date.now() };
  const url = result.source && result.source.url;
  let items = readHistory().filter((item) => !url || (item.source && item.source.url) !== url);
  items.unshift(entry);
  items = items.slice(0, HISTORY_MAX);
  while (items.length) {
    try {
      localStorage.setItem(HISTORY_STORAGE, JSON.stringify(items));
      return;
    } catch {
      items.pop(); // storage full: drop the oldest
    }
  }
}

function historyEntry(item, index) {
  const source = item.source || {};
  const li = document.createElement("li");
  const button = document.createElement("button");
  button.type = "button";
  button.className = "recent-item";
  button.dataset.index = String(index);
  const text = document.createElement("span");
  text.className = "recent-text";
  const title = document.createElement("span");
  title.className = "recent-title";
  title.textContent = source.title || (item.transcript || item.caption || "").slice(0, 80) || "Sans titre";
  const meta = document.createElement("span");
  meta.className = "recent-meta";
  const how = item.method === "post_text" ? ", texte du post" : item.method === "subtitles" ? ", sous-titres" : "";
  meta.textContent = `${PLATFORMS[source.platform] || "Média"}${how}, ${timeAgo(item.saved_at)}`;
  text.append(title, meta);
  button.append(text);
  button.insertAdjacentHTML("beforeend", CHEVRON);
  li.append(button);
  return li;
}

function renderHistory() {
  const items = readHistory();
  $("#history-list").replaceChildren(...items.map(historyEntry));
  $("#history-empty").hidden = items.length > 0;
  $("#history-clear").hidden = items.length === 0;
}

function renderRecent() {
  const items = readHistory().slice(0, RECENT_COUNT);
  $("#recent-list").replaceChildren(...items.map(historyEntry));
  $("#recent").hidden = items.length === 0;
}

function openFromHistory(index) {
  const item = readHistory()[index];
  if (!item) return;
  if (state.busy) cancel();
  hideProgress();
  showMessage("");
  render(item);
}

/* ---------------------------------------------------------------- start */

function wire() {
  $("#link-form").addEventListener("submit", (event) => {
    event.preventDefault();
    transcribeLink($("#link-input").value);
  });

  const paste = $("#paste-button");
  if (navigator.clipboard && navigator.clipboard.readText) {
    paste.hidden = false;
    $("#link-form").classList.add("has-paste");
    paste.addEventListener("click", async () => {
      try {
        const text = await navigator.clipboard.readText();
        if (findUrl(text)) transcribeLink(text);
        else showMessage("Le presse-papiers ne contient pas de lien. Copie d'abord le lien de la vidéo.");
      } catch {
        showMessage("Accès au presse-papiers refusé : colle le lien dans le champ.");
      }
    });
  }

  $("#file-input").addEventListener("change", (event) => {
    transcribeFile(event.target.files[0]);
    event.target.value = "";
  });

  document.addEventListener("dragover", (event) => event.preventDefault());
  document.addEventListener("drop", (event) => {
    event.preventDefault();
    const file = event.dataTransfer && event.dataTransfer.files[0];
    if (file) transcribeFile(file);
    else transcribeLink(event.dataTransfer.getData("text"));
  });

  $("#back-button").addEventListener("click", () => (state.busy ? cancel() : showHome()));

  if (navigator.share) document.querySelector('[data-action="share"]').hidden = false;
  $("#actions").addEventListener("click", (event) => {
    const button = event.target.closest("[data-action]");
    if (button) handleAction(button.dataset.action);
  });

  const history = $("#history-dialog");
  const openHistory = () => { renderHistory(); history.showModal(); };
  $("#history-open").addEventListener("click", openHistory);
  $("#recent-all").addEventListener("click", openHistory);
  $("#history-close").addEventListener("click", () => history.close());
  $("#history-clear").addEventListener("click", () => {
    localStorage.removeItem(HISTORY_STORAGE);
    renderHistory();
    renderRecent();
  });
  $("#history-list").addEventListener("click", (event) => {
    const button = event.target.closest(".recent-item");
    if (!button) return;
    history.close();
    openFromHistory(Number(button.dataset.index));
  });
  $("#recent-list").addEventListener("click", (event) => {
    const button = event.target.closest(".recent-item");
    if (button) openFromHistory(Number(button.dataset.index));
  });
}

async function boot() {
  wire();
  renderRecent();
  updateView();
  try {
    state.config = await api("/api/config");
  } catch {
    /* keep defaults; errors show up on the first request */
  }

  // Share target (?url=&text=&title=) and links from the Telegram bot (?job=)
  const params = new URLSearchParams(location.search);
  const jobId = params.get("job");
  const shared = findUrl([params.get("url"), params.get("text"), params.get("title")].filter(Boolean).join(" "));
  if (jobId || shared) history.replaceState(null, "", "/");
  if (jobId) {
    run(async () => jobId, "telegram", "Transcript demandé depuis le bot");
  } else if (shared) {
    transcribeLink(shared);
  }

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
}

document.addEventListener("DOMContentLoaded", boot);
