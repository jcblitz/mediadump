(() => {
  "use strict";

  const GAP = 6; // keep in sync with --tile-gap in style.css
  const OVERSCAN_ROWS = 3;
  const MIN_TILE = 84;
  const MAX_TILE = 420;
  const HEIC_EXTS = new Set([".heic", ".heif"]);
  const SORTS = new Set(["newest", "oldest", "name"]);
  const KINDS = new Set(["all", "image", "video"]);
  const MAX_PLAN_ROWS = 200;

  const $ = (id) => document.getElementById(id);
  const els = {
    search: $("search"), filter: $("filter"), folder: $("folder"), sort: $("sort"), zoom: $("zoom"),
    select: $("select"), undo: $("undo"), rescan: $("rescan"), rebuild: $("rebuild"),
    count: $("count"), status: $("status"), barFill: $("bar-fill"), statusText: $("status-text"),
    selbar: $("selbar"), selCount: $("sel-count"), selAll: $("sel-all"), selNone: $("sel-none"),
    selName: $("sel-name"), selMove: $("sel-move"), selDone: $("sel-done"),
    grid: $("grid"), empty: $("empty"),
    lightbox: $("lightbox"), lbStage: $("lb-stage"), lbTitle: $("lb-title"),
    lbName: $("lb-name"), lbMeta: $("lb-meta"),
    lbPrev: $("lb-prev"), lbNext: $("lb-next"), lbClose: $("lb-close"),
    lbRename: $("lb-rename"), lbMove: $("lb-move"),
    renameForm: $("rename-form"), renameInput: $("rename-input"), renameExt: $("rename-ext"),
    renameSave: $("rename-save"), renameCancel: $("rename-cancel"),
    renamePreview: $("rename-preview"), renameCompanionsRow: $("rename-companions-row"),
    renameCompanions: $("rename-companions"), renameCompanionsText: $("rename-companions-text"),
    renameError: $("rename-error"),
    nameDialog: $("name-dialog"), nameForm: $("name-form"), nameTitle: $("name-title"),
    nameBase: $("name-base"), nameSample: $("name-sample"), nameCompanions: $("name-companions"),
    namePlan: $("name-plan"), nameError: $("name-error"), nameApply: $("name-apply"),
    moveDialog: $("move-dialog"), moveForm: $("move-form"), moveTitle: $("move-title"),
    moveFolder: $("move-folder"), folderList: $("folder-list"),
    moveCompanionsRow: $("move-companions-row"), moveCompanions: $("move-companions"),
    moveCompanionsText: $("move-companions-text"), moveError: $("move-error"),
    moveApply: $("move-apply"),
    toast: $("toast"),
  };

  const store = {
    get(key, fallback) {
      try {
        const value = localStorage.getItem(key);
        return value === null ? fallback : value;
      } catch {
        return fallback;
      }
    },
    set(key, value) {
      try { localStorage.setItem(key, value); } catch { /* storage unavailable */ }
    },
  };

  const clamp = (n, lo, hi) => Math.min(hi, Math.max(lo, n));
  const text = (n) => Number(n).toLocaleString();

  const savedSort = store.get("qiv.sort", "newest");
  const savedKind = store.get("qiv.kind", "all");
  const state = {
    items: [],
    total: 0,
    q: "",
    sort: SORTS.has(savedSort) ? savedSort : "newest",
    kind: KINDS.has(savedKind) ? savedKind : "all",
    folder: store.get("qiv.folder", ""),
    folders: [],
    tile: clamp(Number(store.get("qiv.tile", "180")) || 180, MIN_TILE, MAX_TILE),
    cols: 1,
    tileSize: 180,
    rowHeight: 180,
    version: 0,
    renderedKey: "",
    lightbox: -1,
    lightboxId: null,
    statusBusy: false,
    statusJob: null,
    lastJobName: null,
    root: "",
    lastScanDone: -1,
    lastScanRefresh: 0,
    pendingScanReload: false,
    undoCount: 0,
    selectMode: false,
    selected: new Set(),
    renaming: false,
    renameReady: false,
    nameDraft: { ids: [], timer: 0, seq: 0, plan: null },
  };
  let moveTarget = null; // { kind: "single" | "bulk", ids: [...] }

  const windowEl = document.createElement("div");
  windowEl.className = "grid-window";

  // ---- formatting ------------------------------------------------------

  function formatDuration(seconds) {
    if (seconds == null || !Number.isFinite(seconds)) return "";
    const s = Math.max(0, Math.round(seconds));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    const pad = (v) => String(v).padStart(2, "0");
    return h > 0 ? `${h}:${pad(m)}:${pad(r)}` : `${m}:${pad(r)}`;
  }

  function formatDate(epoch) {
    const date = new Date(epoch * 1000);
    if (Number.isNaN(date.getTime())) return "";
    return date.toLocaleString(undefined, {
      year: "numeric", month: "short", day: "numeric",
      hour: "numeric", minute: "2-digit",
    });
  }

  function folderOf(relPath) {
    const slash = relPath.lastIndexOf("/");
    return slash === -1 ? "" : relPath.slice(0, slash);
  }

  function basenameOf(relPath) {
    const slash = relPath.lastIndexOf("/");
    return slash === -1 ? relPath : relPath.slice(slash + 1);
  }

  function dotOf(name) {
    const dot = name.lastIndexOf(".");
    return dot > 0 ? dot : name.length;
  }

  function extOf(name) {
    return name.slice(dotOf(name));
  }

  function stemOf(name) {
    return name.slice(0, dotOf(name));
  }

  // Mirrors normalize_name() in library.py (the server is authoritative).
  function normalizeName(raw) {
    return String(raw || "").normalize("NFC").toLowerCase()
      .replace(/[^\p{L}\p{N}]+/gu, "-").replace(/^-+|-+$/g, "");
  }

  function stripOwnExt(raw, ext) {
    const value = String(raw || "").trim();
    if (ext && value.toLowerCase().endsWith(ext.toLowerCase()) && value.length > ext.length) {
      return value.slice(0, -ext.length);
    }
    return value;
  }

  function previewStem(raw, ext) {
    return normalizeName(stripOwnExt(raw, ext));
  }

  function thumbUrl(item) {
    return `/api/thumb/${item.id}?v=${encodeURIComponent(item.thumb_key)}`;
  }

  function lightboxSrc(item) {
    if (item.kind === "image" && HEIC_EXTS.has(item.ext)) {
      return `/api/preview/${item.id}?v=${encodeURIComponent(item.thumb_key)}`;
    }
    return `/api/media/${item.id}`;
  }

  // ---- network helpers -------------------------------------------------

  async function postJson(path, body) {
    let res;
    try {
      res = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
      });
    } catch {
      return { ok: false, status: 0, data: { error: "Could not reach the server" } };
    }
    let data = {};
    try { data = await res.json(); } catch { /* empty body */ }
    return { ok: res.ok, status: res.status, data: data || {} };
  }

  function errorText(res) {
    const msg = res && res.data && res.data.error;
    if (!msg) return "Something went wrong";
    if (msg === "busy") return "Another operation is in progress. Try again in a moment.";
    return msg;
  }

  let toastTimer = 0;
  function showToast(message) {
    els.toast.textContent = message;
    els.toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { els.toast.hidden = true; }, 4000);
  }

  // ---- virtualized grid ------------------------------------------------

  function computeLayout() {
    const width = els.grid.clientWidth || 1;
    const n = state.items.length;
    state.cols = Math.max(1, Math.floor((width + GAP) / (state.tile + GAP)));
    state.tileSize = (width - GAP * (state.cols - 1)) / state.cols;
    state.rowHeight = state.tileSize + GAP;
    const rows = Math.ceil(n / state.cols);
    els.grid.style.height = rows > 0 ? `${rows * state.rowHeight - GAP}px` : "0px";
  }

  function makeTile(item, index) {
    const tile = document.createElement("button");
    tile.type = "button";
    tile.className = "tile";
    if (state.selectMode) {
      const picked = state.selected.has(item.id);
      tile.classList.add("selectable");
      if (picked) tile.classList.add("selected");
      tile.setAttribute("aria-pressed", picked ? "true" : "false");
    }
    tile.dataset.index = String(index);
    tile.title = item.name;
    tile.setAttribute("aria-label",
      `${item.kind === "video" ? "Video" : "Photo"}: ${item.name}`);

    const img = document.createElement("img");
    img.loading = "lazy";
    img.decoding = "async";
    img.alt = "";
    img.draggable = false;
    img.src = thumbUrl(item);
    img.addEventListener("error", () => {
      tile.classList.add("broken");
      img.remove();
      const label = document.createElement("span");
      label.className = "broken-label";
      label.textContent = item.name;
      tile.appendChild(label);
    });
    tile.appendChild(img);

    if (item.kind === "video") {
      const badge = document.createElement("span");
      badge.className = "badge";
      const duration = formatDuration(item.duration);
      badge.textContent = duration ? `▶ ${duration}` : "▶";
      tile.appendChild(badge);
    }
    return tile;
  }

  function renderWindow(force = false) {
    const n = state.items.length;
    if (n === 0) {
      if (state.renderedKey !== "") {
        windowEl.replaceChildren();
        state.renderedKey = "";
      }
      return;
    }
    const cols = state.cols;
    const rows = Math.ceil(n / cols);
    const rect = els.grid.getBoundingClientRect();
    const viewTop = -rect.top;
    const viewBottom = viewTop + window.innerHeight;
    const startRow = clamp(Math.floor(viewTop / state.rowHeight) - OVERSCAN_ROWS, 0, rows - 1);
    const endRow = clamp(Math.ceil(viewBottom / state.rowHeight) + OVERSCAN_ROWS, 1, rows);

    windowEl.style.top = `${startRow * state.rowHeight}px`;
    windowEl.style.gridTemplateColumns = `repeat(${cols}, minmax(0, 1fr))`;

    const start = startRow * cols;
    const end = Math.min(n, endRow * cols);
    const key = `${start}:${end}:${cols}:${state.version}`;
    if (!force && key === state.renderedKey) return;

    const frag = document.createDocumentFragment();
    for (let i = start; i < end; i++) frag.appendChild(makeTile(state.items[i], i));
    windowEl.replaceChildren(frag);
    state.renderedKey = key;
  }

  function relayout() {
    computeLayout();
    renderWindow(true);
  }

  let rafPending = false;
  function scheduleRender() {
    if (rafPending) return;
    rafPending = true;
    requestAnimationFrame(() => {
      rafPending = false;
      renderWindow();
    });
  }

  // ---- data loading ----------------------------------------------------

  let loadSeq = 0;
  let loadAbort = null;

  async function loadItems({ resetScroll = false } = {}) {
    const seq = ++loadSeq;
    if (loadAbort) loadAbort.abort();
    const controller = new AbortController();
    loadAbort = controller;
    const params = new URLSearchParams({
      q: state.q, sort: state.sort, kind: state.kind, folder: state.folder,
    });
    let data;
    try {
      const res = await fetch(`/api/items?${params}`, { signal: controller.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      data = await res.json();
    } catch (err) {
      if (err.name !== "AbortError") schedulePoll(1500);
      return;
    }
    if (seq !== loadSeq) return;

    state.folders = Array.isArray(data.folders) ? data.folders : [];
    if (state.folder && !state.folders.includes(state.folder)) {
      state.folder = "";
      store.set("qiv.folder", "");
      renderFolders();
      loadItems({ resetScroll });
      return;
    }
    renderFolders();
    state.items = data.items;
    state.total = data.total;
    state.version += 1;
    const visible = new Set(state.items.map((item) => item.id));
    for (const id of [...state.selected]) {
      if (!visible.has(id)) state.selected.delete(id);
    }
    updateSelbar();
    if (state.lightbox >= 0) {
      const index = state.items.findIndex((item) => item.id === state.lightboxId);
      if (index >= 0) {
        state.lightbox = index;
        updateLightboxFooter();
      } else {
        closeLightbox();
      }
    }
    if (resetScroll) window.scrollTo(0, 0);
    updateCount();
    updateEmpty();
    relayout();
  }

  function renderFolders() {
    const current = state.folder;
    const frag = document.createDocumentFragment();
    const all = document.createElement("option");
    all.value = "";
    all.textContent = "All folders";
    frag.appendChild(all);
    for (const folder of state.folders) {
      const opt = document.createElement("option");
      opt.value = folder;
      opt.textContent = folder;
      frag.appendChild(opt);
    }
    els.folder.replaceChildren(frag);
    els.folder.value = state.folders.includes(current) ? current : "";

    const list = document.createDocumentFragment();
    for (const folder of state.folders) {
      const opt = document.createElement("option");
      opt.value = folder;
      list.appendChild(opt);
    }
    els.folderList.replaceChildren(list);
  }

  function updateCount() {
    els.count.textContent = state.q || state.kind !== "all" || state.folder
      ? `${text(state.items.length)} of ${text(state.total)}`
      : `${text(state.total)} items`;
  }

  function updateEmpty() {
    if (state.items.length > 0) {
      els.empty.hidden = true;
      return;
    }
    els.empty.hidden = false;
    const noun = state.kind === "video" ? "videos" : "images";
    const place = state.folder || state.root || "this folder";
    if (state.q) {
      els.empty.textContent = state.kind === "all"
        ? `No filenames match “${state.q}”.`
        : `No ${noun} match “${state.q}”.`;
    } else if (state.statusBusy && state.statusJob === "scan") {
      els.empty.textContent = "Scanning your library…";
    } else if (state.kind !== "all") {
      els.empty.textContent = `No ${noun} found in ${place}.`;
    } else if (state.folder) {
      els.empty.textContent = `No photos or videos in ${place}.`;
    } else {
      els.empty.textContent = `No photos or videos found in ${place}.`;
    }
  }

  // ---- selection -------------------------------------------------------

  function bumpSelection() {
    state.version += 1;
    renderWindow(true);
    updateSelbar();
  }

  function updateSelbar() {
    els.selbar.hidden = !state.selectMode;
    els.select.classList.toggle("active", state.selectMode);
    els.select.setAttribute("aria-pressed", state.selectMode ? "true" : "false");
    const n = state.selected.size;
    els.selCount.textContent = `${text(n)} selected`;
    els.selName.disabled = n === 0;
    els.selMove.disabled = n === 0;
  }

  function setSelectMode(on) {
    state.selectMode = on;
    if (!on) state.selected.clear();
    bumpSelection();
  }

  function selectedIds() {
    return state.items.filter((item) => state.selected.has(item.id)).map((item) => item.id);
  }

  // ---- modals ----------------------------------------------------------

  function anyModalOpen() {
    return !els.nameDialog.hidden || !els.moveDialog.hidden;
  }

  function openModal(el) {
    el.hidden = false;
    document.body.classList.add("no-scroll");
  }

  function closeModal(el) {
    el.hidden = true;
    if (el === els.nameDialog) cancelNamePlan();
    if (el === els.moveDialog) moveTarget = null;
    if (!anyModalOpen() && state.lightbox < 0) document.body.classList.remove("no-scroll");
  }

  // ---- lightbox --------------------------------------------------------

  let lastFocus = null;

  function currentLightboxItem() {
    return state.items[state.lightbox];
  }

  function updateLightboxFooter() {
    const item = currentLightboxItem();
    if (!item) return;
    els.lbName.textContent = item.name;
    const meta = [];
    if (item.taken_at) meta.push(formatDate(item.taken_at));
    const folder = folderOf(item.rel_path);
    if (folder) meta.push(folder);
    meta.push(`${state.lightbox + 1} / ${state.items.length}`);
    els.lbMeta.textContent = meta.join(" · ");
  }

  function openLightbox(index) {
    const item = state.items[index];
    if (!item) return;
    lastFocus = document.activeElement;
    state.lightbox = index;
    state.lightboxId = item.id;
    els.lightbox.hidden = false;
    document.body.classList.add("no-scroll");
    renderLightbox();
    els.lbClose.focus({ preventScroll: true });
  }

  function closeLightbox() {
    closeRename();
    if (state.lightbox < 0) return;
    state.lightbox = -1;
    state.lightboxId = null;
    els.lightbox.hidden = true;
    if (!anyModalOpen()) document.body.classList.remove("no-scroll");
    els.lbStage.replaceChildren(); // stops video playback and streaming
    if (lastFocus && lastFocus.isConnected) lastFocus.focus({ preventScroll: true });
    lastFocus = null;
  }

  function stepLightbox(delta) {
    const n = state.items.length;
    if (state.lightbox < 0 || n === 0) return;
    closeRename();
    state.lightbox = (state.lightbox + delta + n) % n;
    state.lightboxId = state.items[state.lightbox].id;
    renderLightbox();
  }

  function showLightboxError(message) {
    const div = document.createElement("div");
    div.className = "lb-message";
    div.textContent = message;
    els.lbStage.replaceChildren(div);
  }

  function preloadNeighbors() {
    const n = state.items.length;
    if (n < 2) return;
    for (const delta of [-1, 1]) {
      const item = state.items[(state.lightbox + delta + n) % n];
      if (item && item.kind === "image") new Image().src = lightboxSrc(item);
    }
  }

  function renderLightbox() {
    const item = state.items[state.lightbox];
    if (!item) return closeLightbox();
    const n = state.items.length;
    els.lbPrev.hidden = n < 2;
    els.lbNext.hidden = n < 2;

    updateLightboxFooter();

    els.lbStage.replaceChildren();
    let media;
    if (item.kind === "video") {
      media = document.createElement("video");
      media.controls = true;
      media.autoplay = true;
      media.playsInline = true;
      media.preload = "metadata";
      media.src = `/api/media/${item.id}`;
    } else {
      media = document.createElement("img");
      media.alt = item.name;
      media.decoding = "async";
      media.src = lightboxSrc(item);
    }
    media.addEventListener("error", () => {
      if (media.isConnected) showLightboxError("Couldn't load this item.");
    });
    els.lbStage.appendChild(media);
    preloadNeighbors();
  }

  // ---- rename (single item, inside the lightbox) -----------------------

  let renameSeq = 0;

  function setRenameError(message, suggested) {
    els.renameError.replaceChildren();
    if (!message) {
      els.renameError.hidden = true;
      return;
    }
    els.renameError.hidden = false;
    els.renameError.appendChild(document.createTextNode(message));
    if (suggested) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "link-btn";
      btn.textContent = `Use ${suggested}`;
      btn.addEventListener("click", () => {
        els.renameInput.value = suggested;
        updateRenamePreview();
        setRenameError("");
        els.renameInput.focus();
      });
      els.renameError.appendChild(document.createTextNode(" "));
      els.renameError.appendChild(btn);
    }
  }

  function updateRenamePreview() {
    const item = currentLightboxItem();
    if (!item) return;
    const ext = els.renameExt.textContent;
    const stem = previewStem(els.renameInput.value, item.ext);
    els.renamePreview.textContent = stem ? stem + ext : "—";
    els.renameSave.disabled = !stem || !state.renameReady;
  }

  function openRename() {
    const item = currentLightboxItem();
    if (!item || state.renaming) return;
    state.renaming = true;
    state.renameReady = false;
    const seq = ++renameSeq;
    els.lbTitle.hidden = true;
    els.renameForm.hidden = false;
    els.renameExt.textContent = extOf(item.name);
    els.renameInput.value = stemOf(item.name);
    els.renameCompanionsRow.hidden = true;
    els.renameCompanions.checked = true;
    setRenameError("");
    updateRenamePreview();
    els.renameInput.focus();
    els.renameInput.select();
    fetch(`/api/items/${item.id}/companions`)
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error("companions"))))
      .then((data) => {
        if (seq !== renameSeq || !state.renaming) return;
        const files = Array.isArray(data.files) ? data.files : [];
        if (files.length) {
          els.renameCompanionsText.textContent =
            `Also rename companion files (${files.join(", ")})`;
          els.renameCompanionsRow.hidden = false;
        }
        state.renameReady = true;
        updateRenamePreview();
      })
      .catch(() => {
        if (seq !== renameSeq || !state.renaming) return;
        // Unknown companions are left alone rather than renamed unseen.
        state.renameReady = true;
        updateRenamePreview();
      });
  }

  function closeRename() {
    if (!state.renaming) return;
    state.renaming = false;
    state.renameReady = false;
    renameSeq += 1;
    els.renameForm.hidden = true;
    els.lbTitle.hidden = false;
    setRenameError("");
    if (state.lightbox >= 0) els.lbRename.focus({ preventScroll: true });
  }

  async function submitRename(event) {
    event.preventDefault();
    const item = currentLightboxItem();
    if (!item || !state.renameReady) return;
    const companions = !els.renameCompanionsRow.hidden && els.renameCompanions.checked;
    els.renameSave.disabled = true;
    const res = await postJson(`/api/items/${item.id}/rename`, {
      name: els.renameInput.value,
      companions,
    });
    if (!res.ok) {
      els.renameSave.disabled = false;
      setRenameError(errorText(res), res.data && res.data.suggested);
      return;
    }
    closeRename();
    await loadItems();
    pollStatus();
  }

  // ---- move dialog (single from lightbox, bulk from the selection bar) --

  function setMoveError(message) {
    els.moveError.hidden = !message;
    els.moveError.textContent = message || "";
  }

  async function openMoveForCurrent() {
    const item = currentLightboxItem();
    if (!item) return;
    let files = [];
    try {
      const res = await fetch(`/api/items/${item.id}/companions`);
      if (res.ok) files = (await res.json()).files || [];
    } catch { /* treat as no companions */ }
    if (currentLightboxItem() !== item) return; // moved on while loading
    moveTarget = { kind: "single", ids: [item.id] };
    els.moveTitle.textContent = `Move “${item.name}” to folder`;
    els.moveFolder.value = "";
    els.moveCompanions.checked = true;
    if (files.length) {
      els.moveCompanionsText.textContent =
        `Also move companion files (${files.join(", ")})`;
      els.moveCompanionsRow.hidden = false;
    } else {
      els.moveCompanionsRow.hidden = true;
    }
    setMoveError("");
    openModal(els.moveDialog);
    els.moveFolder.focus();
  }

  function openMoveForSelection() {
    const ids = selectedIds();
    if (!ids.length) return;
    moveTarget = { kind: "bulk", ids };
    els.moveTitle.textContent =
      `Move ${ids.length} selected item${ids.length === 1 ? "" : "s"} to folder`;
    els.moveFolder.value = "";
    els.moveCompanions.checked = true;
    els.moveCompanionsText.textContent = "Also move companion files with the same base name";
    els.moveCompanionsRow.hidden = false;
    setMoveError("");
    openModal(els.moveDialog);
    els.moveFolder.focus();
  }

  async function submitMove(event) {
    event.preventDefault();
    if (!moveTarget) return;
    const target = moveTarget;
    const companions = !els.moveCompanionsRow.hidden && els.moveCompanions.checked;
    const folder = els.moveFolder.value;
    els.moveApply.disabled = true;
    const res = target.kind === "single"
      ? await postJson(`/api/items/${target.ids[0]}/move`, { folder, companions })
      : await postJson("/api/organize/move", { ids: target.ids, folder, companions });
    els.moveApply.disabled = false;
    if (!res.ok) {
      const conflicts = res.data && Array.isArray(res.data.conflicts) && res.data.conflicts.length
        ? `: ${res.data.conflicts.join(", ")}` : "";
      setMoveError(errorText(res) + conflicts);
      return;
    }
    closeModal(els.moveDialog);
    if (target.kind === "bulk") setSelectMode(false);
    await loadItems();
    pollStatus();
  }

  // ---- name dialog (bulk rename) ---------------------------------------

  function setNameError(message) {
    els.nameError.hidden = !message;
    els.nameError.textContent = message || "";
  }

  function cancelNamePlan() {
    clearTimeout(state.nameDraft.timer);
    state.nameDraft.seq += 1;
    state.nameDraft.plan = null;
  }

  function renderNamePlan(files) {
    els.namePlan.replaceChildren();
    if (!files || !files.length) {
      els.namePlan.hidden = true;
      return;
    }
    els.namePlan.hidden = false;
    const frag = document.createDocumentFragment();
    for (const file of files.slice(0, MAX_PLAN_ROWS)) {
      const row = document.createElement("div");
      row.className = "plan-row";
      const from = document.createElement("span");
      from.className = "plan-from";
      from.textContent = basenameOf(file.from);
      const arrow = document.createElement("span");
      arrow.className = "plan-arrow";
      arrow.textContent = "→";
      const to = document.createElement("span");
      to.className = "plan-to";
      to.textContent = basenameOf(file.to);
      row.append(from, arrow, to);
      frag.appendChild(row);
    }
    if (files.length > MAX_PLAN_ROWS) {
      const more = document.createElement("div");
      more.className = "plan-row";
      more.textContent = `…and ${files.length - MAX_PLAN_ROWS} more`;
      frag.appendChild(more);
    }
    els.namePlan.appendChild(frag);
  }

  function openNameDialog() {
    const ids = selectedIds();
    if (!ids.length) return;
    cancelNamePlan();
    state.nameDraft.ids = ids;
    els.nameTitle.textContent = `Name ${ids.length} selected item${ids.length === 1 ? "" : "s"}`;
    els.nameBase.value = "";
    els.nameSample.textContent = "";
    els.nameCompanions.checked = true;
    renderNamePlan([]);
    setNameError("");
    els.nameApply.disabled = true;
    openModal(els.nameDialog);
    els.nameBase.focus();
  }

  function namePayload(dryRun) {
    return {
      ids: state.nameDraft.ids,
      base: els.nameBase.value,
      companions: els.nameCompanions.checked,
      dry_run: dryRun,
    };
  }

  function scheduleNamePlan() {
    clearTimeout(state.nameDraft.timer);
    state.nameDraft.timer = setTimeout(refreshNamePlan, 200);
  }

  async function refreshNamePlan() {
    const draft = state.nameDraft;
    const seq = ++draft.seq;
    draft.plan = null;
    els.nameApply.disabled = true;
    const stem = normalizeName(els.nameBase.value);
    if (!stem) {
      els.nameSample.textContent = "";
      renderNamePlan([]);
      setNameError("");
      return;
    }
    const width = Math.max(2, String(draft.ids.length).length);
    const first = state.items.find((item) => item.id === draft.ids[0]);
    const ext = first ? extOf(first.name) : "";
    els.nameSample.textContent = `${stem}-${"1".padStart(width, "0")}${ext}`;
    const res = await postJson("/api/organize/rename", namePayload(true));
    if (seq !== draft.seq) return;
    if (!res.ok) {
      renderNamePlan([]);
      setNameError(errorText(res));
      return;
    }
    const files = Array.isArray(res.data.files) ? res.data.files : [];
    draft.plan = files;
    setNameError("");
    renderNamePlan(files);
    els.nameApply.disabled = files.length === 0;
  }

  async function submitName(event) {
    event.preventDefault();
    const draft = state.nameDraft;
    if (!draft.plan || !draft.plan.length) return;
    els.nameApply.disabled = true;
    const res = await postJson("/api/organize/rename", namePayload(false));
    if (!res.ok) {
      els.nameApply.disabled = false;
      setNameError(errorText(res));
      return;
    }
    closeModal(els.nameDialog);
    setSelectMode(false);
    await loadItems();
    pollStatus();
  }

  // ---- jobs & status ---------------------------------------------------

  let pollTimer = 0;

  function schedulePoll(ms) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(pollStatus, ms);
  }

  function renderStatus(s) {
    const busy = Boolean(s.busy);
    els.rescan.disabled = busy;
    els.rebuild.disabled = busy;
    els.select.disabled = busy;
    state.undoCount = Number(s.undo_count) || 0;
    els.undo.hidden = state.undoCount === 0;
    els.undo.disabled = busy;
    els.undo.textContent = state.undoCount > 1 ? `Undo (${state.undoCount})` : "Undo";
    if (busy) {
      els.status.hidden = false;
      let pct = 0;
      let label = "";
      if (s.job === "scan") {
        pct = s.scan_total ? (s.scan_done / s.scan_total) * 100 : 0;
        label = s.scan_total && s.scan_done < s.scan_total
          ? `Scanning library… ${text(s.scan_done)} / ${text(s.scan_total)}`
          : "Scanning library…";
      } else {
        pct = s.thumbs_total ? (s.thumbs_done / s.thumbs_total) * 100 : 0;
        label = `Rebuilding thumbnails… ${text(s.thumbs_done)} / ${text(s.thumbs_total)}`;
      }
      els.barFill.style.width = `${clamp(pct, 0, 100)}%`;
      els.statusText.textContent = label;
    } else if (s.error) {
      els.status.hidden = false;
      els.barFill.style.width = "0%";
      els.statusText.textContent = `Last job failed: ${s.error}`;
    } else {
      els.status.hidden = true;
      els.barFill.style.width = "0%";
    }
  }

  async function pollStatus() {
    const pendingAtStart = state.pendingScanReload;
    let s;
    try {
      const res = await fetch("/api/status", { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      s = await res.json();
    } catch {
      schedulePoll(2000);
      return;
    }

    const wasBusy = state.statusBusy;
    const previousJob = state.lastJobName;
    state.statusBusy = Boolean(s.busy);
    state.statusJob = s.job;
    state.lastJobName = s.job;
    state.root = s.root;
    renderStatus(s);
    updateEmpty();

    if (s.busy && s.job === "scan") {
      const now = Date.now();
      if (s.scan_done !== state.lastScanDone && now - state.lastScanRefresh > 1500) {
        state.lastScanDone = s.scan_done;
        state.lastScanRefresh = now;
        loadItems();
      }
    }
    if (!s.busy && pendingAtStart && state.pendingScanReload) {
      // A rescan requested from this page has finished (possibly before we ever saw it busy).
      state.pendingScanReload = false;
      state.lastScanDone = -1;
      loadItems();
    } else if (wasBusy && !s.busy && previousJob === "scan") {
      state.lastScanDone = -1;
      loadItems();
    }
    schedulePoll(s.busy ? 700 : 2000);
  }

  async function postJob(path, { reload = false } = {}) {
    if (reload) state.pendingScanReload = true;
    try {
      await fetch(path, { method: "POST" });
    } catch {
      /* the next status poll reflects reality */
    }
    schedulePoll(0);
  }

  async function undoLast() {
    els.undo.disabled = true;
    const res = await postJson("/api/organize/undo", {});
    if (!res.ok) {
      showToast(errorText(res));
      pollStatus();
      return;
    }
    await loadItems();
    pollStatus();
  }

  // ---- init ------------------------------------------------------------

  let searchTimer = 0;
  let resizeRaf = 0;

  function init() {
    els.zoom.min = String(MIN_TILE);
    els.zoom.max = String(MAX_TILE);
    els.zoom.value = String(state.tile);
    els.sort.value = state.sort;
    els.filter.value = state.kind;
    renderFolders();
    updateSelbar();
    els.grid.appendChild(windowEl);

    els.search.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        const q = els.search.value.trim();
        if (q === state.q) return;
        state.q = q;
        loadItems({ resetScroll: true });
      }, 180);
    });

    els.filter.addEventListener("change", () => {
      state.kind = KINDS.has(els.filter.value) ? els.filter.value : "all";
      store.set("qiv.kind", state.kind);
      loadItems({ resetScroll: true });
    });

    els.folder.addEventListener("change", () => {
      state.folder = els.folder.value;
      store.set("qiv.folder", state.folder);
      loadItems({ resetScroll: true });
    });

    els.sort.addEventListener("change", () => {
      state.sort = SORTS.has(els.sort.value) ? els.sort.value : "newest";
      store.set("qiv.sort", state.sort);
      loadItems({ resetScroll: true });
    });

    els.zoom.addEventListener("input", () => {
      state.tile = clamp(Number(els.zoom.value) || 180, MIN_TILE, MAX_TILE);
      store.set("qiv.tile", String(state.tile));
      relayout();
    });

    els.rescan.addEventListener("click", () => postJob("/api/rescan", { reload: true }));
    els.rebuild.addEventListener("click", () => {
      const ok = window.confirm(
        "Rebuild all thumbnails? This clears the cached thumbnails and regenerates them for every item.");
      if (ok) postJob("/api/thumbs/rebuild");
    });
    els.undo.addEventListener("click", undoLast);

    els.select.addEventListener("click", () => setSelectMode(!state.selectMode));
    els.selAll.addEventListener("click", () => {
      state.selected = new Set(state.items.map((item) => item.id));
      bumpSelection();
    });
    els.selNone.addEventListener("click", () => {
      state.selected.clear();
      bumpSelection();
    });
    els.selDone.addEventListener("click", () => setSelectMode(false));
    els.selName.addEventListener("click", openNameDialog);
    els.selMove.addEventListener("click", openMoveForSelection);

    els.grid.addEventListener("click", (event) => {
      const tile = event.target.closest(".tile");
      if (!tile) return;
      const index = Number(tile.dataset.index);
      if (!Number.isInteger(index)) return;
      if (state.selectMode) {
        const item = state.items[index];
        if (!item) return;
        if (state.selected.has(item.id)) state.selected.delete(item.id);
        else state.selected.add(item.id);
        bumpSelection();
        return;
      }
      openLightbox(index);
    });

    els.lbClose.addEventListener("click", closeLightbox);
    els.lbPrev.addEventListener("click", () => stepLightbox(-1));
    els.lbNext.addEventListener("click", () => stepLightbox(1));
    els.lbStage.addEventListener("click", (event) => {
      if (event.target === els.lbStage) closeLightbox();
    });
    els.lbRename.addEventListener("click", openRename);
    els.lbMove.addEventListener("click", openMoveForCurrent);
    els.renameForm.addEventListener("submit", submitRename);
    els.renameInput.addEventListener("input", () => {
      setRenameError("");
      updateRenamePreview();
    });
    els.renameCancel.addEventListener("click", closeRename);

    els.nameForm.addEventListener("submit", submitName);
    els.nameBase.addEventListener("input", scheduleNamePlan);
    els.nameCompanions.addEventListener("change", refreshNamePlan);
    els.moveForm.addEventListener("submit", submitMove);
    els.moveFolder.addEventListener("input", () => setMoveError(""));
    els.moveCompanions.addEventListener("change", () => setMoveError(""));
    [els.nameDialog, els.moveDialog].forEach((dialog) => {
      dialog.addEventListener("click", (event) => {
        if (event.target === dialog) closeModal(dialog);
      });
    });
    document.querySelectorAll("[data-close]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const dialog = btn.closest(".modal");
        if (dialog) closeModal(dialog);
      });
    });

    document.addEventListener("keydown", (event) => {
      if (anyModalOpen()) {
        if (event.key === "Escape") {
          event.preventDefault();
          if (!els.nameDialog.hidden) closeModal(els.nameDialog);
          if (!els.moveDialog.hidden) closeModal(els.moveDialog);
        }
        return;
      }
      if (state.lightbox < 0) {
        if (event.key === "Escape" && state.selectMode) setSelectMode(false);
        return;
      }
      if (state.renaming) {
        if (event.key === "Escape") {
          event.preventDefault();
          closeRename();
        }
        return;
      }
      const target = event.target;
      if (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement
          || target instanceof HTMLSelectElement) {
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        closeLightbox();
      } else if (target instanceof HTMLVideoElement) {
        return; // leave arrow keys to the video controls (seeking)
      } else if (event.key === "ArrowLeft") {
        event.preventDefault();
        stepLightbox(-1);
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        stepLightbox(1);
      } else if (event.key === "r" || event.key === "R") {
        event.preventDefault();
        openRename();
      }
    });

    window.addEventListener("scroll", scheduleRender, { passive: true });
    window.addEventListener("resize", () => {
      cancelAnimationFrame(resizeRaf);
      resizeRaf = requestAnimationFrame(relayout);
    });

    loadItems();
    pollStatus();
  }

  init();
})();
