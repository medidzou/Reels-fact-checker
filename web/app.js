"use strict";

const KEY_STORAGE = "transcript.accessKey";
const HISTORY_STORAGE = "transcript.history";
const HISTORY_MAX = 20;
const POLL_MS = 1500;
// Longest URL-encoded transcript sent in a ?q= link; beyond that we copy and open the home page.
const URL_PREFILL_LIMIT = 7000;

const PLATFORMS = {
  instagram: "Instagram", youtube: "YouTube", tiktok: "TikTok", facebook: "Facebook", x: "X",
  threads: "Threads", reddit: "Reddit", linkedin: "LinkedIn", vimeo: "Vimeo", snapchat: "Snapchat",
  twitch: "Twitch", dailymotion: "Dailymotion", generic: "Page web", upload: "Fichier envoyé",
};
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
  transcribing: "Transcription de l'audio…",
};
const ASSISTANTS = {
  chatgpt: { label: "ChatGPT", home: "https://chatgpt.com/", prefill: (q) => `https://chatgpt.com/?q=${q}` },
  claude: { label: "Claude", home: "https://claude.ai/new", prefill: (q) => `https://claude.ai/new?q=${q}` },
  gemini: { label: "Gemini", home: "https://gemini.google.com/app", prefill: null },
};

const $ = (selector) => document.querySelector(selector);
const state = { current: null, busy: false, timer: null, config: { auth_required: false, max_upload_mb: 25 } };

/* ---------------------------------------------------------------- helpers */

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function findUrl(text) {
  const match = (text || "").match(/https?:\/\/[^\s<>"'«»]+/i);
  return match ? match[0].replace(/[.,;:!?)\]}]+$/, "") : null;
}

function toast(text) {
  const el = $("#toast");
  el.textContent = text;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 3200);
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

function slug(text) {
  return (text || "transcript")
    .normalize("NFD").replace(/[̀-ͯ]/g, "")
    .toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 60) || "transcript";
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
}

function showProgress(stage) {
  const panel = $("#progress");
  panel.hidden = false;
  $("#progress-label").textContent = STAGES[stage] || STAGES.queued;
  const order = ["fetching", "transcribing", "done"];
  const index = order.indexOf(stage);
  for (const item of panel.querySelectorAll("[data-step]")) {
    const position = order.indexOf(item.dataset.step);
    item.classList.toggle("is-active", position === index);
    item.classList.toggle("is-done", index > -1 && position < index);
  }
  if (!state.timer) {
    const started = Date.now();
    state.timer = setInterval(() => {
      $("#progress-time").textContent = `${Math.round((Date.now() - started) / 1000)} s`;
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

function render(result) {
  state.current = result;
  const source = result.source || {};
  $("#sheet-platform").textContent = PLATFORMS[source.platform] || "Média";
  $("#sheet-title").textContent = source.title || "";

  const details = [];
  const duration = formatDuration(source.duration);
  if (duration) details.push(duration);
  if (result.language) details.push(LANGUAGES[result.language] || result.language);
  if (METHODS[result.method]) details.push(METHODS[result.method]);
  if (source.author) details.unshift(source.author);
  $("#sheet-details").textContent = details.join(", ");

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
  document.body.classList.toggle("has-result", Boolean(transcript));
  $("#result").scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
}

/* ---------------------------------------------------------------- jobs */

async function follow(jobId) {
  for (;;) {
    const job = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
    if (job.status === "done") return job.result;
    if (job.status === "error") throw new Error(job.error || "La transcription a échoué.");
    showProgress(job.stage);
    await sleep(POLL_MS);
  }
}

async function run(createJob) {
  if (state.busy) return;
  setBusy(true);
  showMessage("");
  $("#result").hidden = true;
  $("#actions").hidden = true;
  showProgress("queued");
  try {
    const jobId = await createJob();
    const result = await follow(jobId);
    hideProgress();
    render(result);
    saveHistory(result);
  } catch (error) {
    hideProgress();
    showMessage(error.message);
  } finally {
    setBusy(false);
  }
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
  });
}

function transcribeFile(file) {
  if (!file) return;
  const max = state.config.max_upload_mb * 1024 * 1024;
  if (file.size > max) {
    showMessage(`Fichier trop volumineux (max ${state.config.max_upload_mb} Mo).`);
    return;
  }
  run(async () => {
    const body = new FormData();
    body.append("file", file, file.name);
    const job = await api("/api/jobs", { method: "POST", body });
    return job.id;
  });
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
    if (prefilled) toast(`Transcript envoyé à ${assistant.label}.`);
    else toast(ok ? `Transcript copié : colle-le dans ${assistant.label}.` : `Copie impossible : sélectionne le texte à la main.`);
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

function renderHistory() {
  const list = $("#history-list");
  const items = readHistory();
  list.replaceChildren();
  for (const [index, item] of items.entries()) {
    const li = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "history-item";
    button.dataset.index = String(index);
    const title = document.createElement("strong");
    const source = item.source || {};
    title.textContent = source.title || (item.transcript || "").slice(0, 70) || "Sans titre";
    const meta = document.createElement("span");
    const when = new Date(item.saved_at).toLocaleString("fr-FR", { dateStyle: "medium", timeStyle: "short" });
    meta.textContent = `${PLATFORMS[source.platform] || "Média"}, ${when}`;
    button.append(title, meta);
    li.append(button);
    list.append(li);
  }
  $("#history-empty").hidden = items.length > 0;
  $("#history-clear").hidden = items.length === 0;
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
    paste.addEventListener("click", async () => {
      try {
        const text = await navigator.clipboard.readText();
        if (findUrl(text)) transcribeLink(text);
        else showMessage("Le presse-papiers ne contient pas de lien.");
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

  if (navigator.share) document.querySelector('[data-action="share"]').hidden = false;
  $("#actions").addEventListener("click", (event) => {
    const button = event.target.closest("[data-action]");
    if (button) handleAction(button.dataset.action);
  });

  const history = $("#history-dialog");
  $("#history-open").addEventListener("click", () => { renderHistory(); history.showModal(); });
  $("#history-close").addEventListener("click", () => history.close());
  $("#history-clear").addEventListener("click", () => {
    localStorage.removeItem(HISTORY_STORAGE);
    renderHistory();
  });
  $("#history-list").addEventListener("click", (event) => {
    const button = event.target.closest(".history-item");
    if (!button) return;
    const item = readHistory()[Number(button.dataset.index)];
    if (item) {
      history.close();
      hideProgress();
      showMessage("");
      render(item);
    }
  });
}

async function boot() {
  wire();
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
    run(async () => jobId);
  } else if (shared) {
    transcribeLink(shared);
  }

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
}

document.addEventListener("DOMContentLoaded", boot);
