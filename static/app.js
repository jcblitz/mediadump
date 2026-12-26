(() => {
  "use strict";

  const GAP = 6; // keep in sync with --tile-gap in style.css
  const OVERSCAN_ROWS = 3;
  const MIN_TILE = 84;
  const MAX_TILE = 420;
  const HEIC_EXTS = new Set([".heic", ".heif"]);
  const SORTS = new Set(["newest", "oldest", "name"]);
  const KINDS = new Set(["all", "image", "video"]);

  const $ = (id) => document.getElementById(id);
  const els = {
    search: $("search"), filter: $("filter"), sort: $("sort"), zoom: $("zoom"),
    rescan: $("rescan"), rebuild: $("rebuild"),
    count: $("count"), status: $("status"), barFill: $("bar-fill"), statusText: $("status-text"),
    grid: $("grid"), empty: $("empty"),
    lightbox: $("lightbox"), lbStage: $("lb-stage"), lbName: $("lb-name"), lbMeta: $("lb-meta"),
    lbPrev: $("lb-prev"), lbNext: $("lb-next"), lbClose: $("lb-close"),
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
  };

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

  function thumbUrl(item) {
    return `/api/thumb/${item.id}?v=${encodeURIComponent(item.thumb_key)}`;
  }

  function lightboxSrc(item) {
    if (item.kind === "image" && HEIC_EXTS.has(item.ext)) {
      return `/api/preview/${item.id}?v=${encodeURIComponent(item.thumb_key)}`;
    }
    return `/api/media/${item.id}`;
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
    const params = new URLSearchParams({ q: state.q, sort: state.sort, kind: state.kind });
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

    state.items = data.items;
    state.total = data.total;
    state.version += 1;
    if (state.lightbox >= 0) {
      const index = state.items.findIndex((item) => item.id === state.lightboxId);
      if (index >= 0) state.lightbox = index;
      else closeLightbox();
    }
    if (resetScroll) window.scrollTo(0, 0);
    updateCount();
    updateEmpty();
    relayout();
  }

  function updateCount() {
    els.count.textContent = state.q || state.kind !== "all"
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
    if (state.q) {
      els.empty.textContent = state.kind === "all"
        ? `No filenames match “${state.q}”.`
        : `No ${noun} match “${state.q}”.`;
    } else if (state.statusBusy && state.statusJob === "scan") {
      els.empty.textContent = "Scanning your library…";
    } else if (state.kind !== "all") {
      els.empty.textContent = `No ${noun} found in ${state.root || "this folder"}.`;
    } else {
      els.empty.textContent = `No photos or videos found in ${state.root || "this folder"}.`;
    }
  }

  // ---- lightbox --------------------------------------------------------

  let lastFocus = null;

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
    if (state.lightbox < 0) return;
    state.lightbox = -1;
    state.lightboxId = null;
    els.lightbox.hidden = true;
    document.body.classList.remove("no-scroll");
    els.lbStage.replaceChildren(); // stops video playback and streaming
    if (lastFocus && lastFocus.isConnected) lastFocus.focus({ preventScroll: true });
    lastFocus = null;
  }

  function stepLightbox(delta) {
    const n = state.items.length;
    if (state.lightbox < 0 || n === 0) return;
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

    els.lbName.textContent = item.name;
    const meta = [];
    if (item.taken_at) meta.push(formatDate(item.taken_at));
    const folder = folderOf(item.rel_path);
    if (folder) meta.push(folder);
    meta.push(`${state.lightbox + 1} / ${n}`);
    els.lbMeta.textContent = meta.join(" · ");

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

  // ---- init ------------------------------------------------------------

  let searchTimer = 0;
  let resizeRaf = 0;

  function init() {
    els.zoom.min = String(MIN_TILE);
    els.zoom.max = String(MAX_TILE);
    els.zoom.value = String(state.tile);
    els.sort.value = state.sort;
    els.filter.value = state.kind;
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

    els.grid.addEventListener("click", (event) => {
      const tile = event.target.closest(".tile");
      if (!tile) return;
      const index = Number(tile.dataset.index);
      if (Number.isInteger(index)) openLightbox(index);
    });

    els.lbClose.addEventListener("click", closeLightbox);
    els.lbPrev.addEventListener("click", () => stepLightbox(-1));
    els.lbNext.addEventListener("click", () => stepLightbox(1));
    els.lbStage.addEventListener("click", (event) => {
      if (event.target === els.lbStage) closeLightbox();
    });
    document.addEventListener("keydown", (event) => {
      if (state.lightbox < 0) return;
      if (event.key === "Escape") {
        event.preventDefault();
        closeLightbox();
      } else if (event.target instanceof HTMLVideoElement) {
        return; // leave arrow keys to the video controls (seeking)
      } else if (event.key === "ArrowLeft") {
        event.preventDefault();
        stepLightbox(-1);
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        stepLightbox(1);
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
