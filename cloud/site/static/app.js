const $ = (id) => document.getElementById(id);

let currentCameras = [];
let viewInitialized = false;
let selectedCameraIndex = 0;
let pendingRenameHost = null;
let pendingDeleteHost = null;
let toastTimer = null;
const activityLog = [];
let refreshBusy = false;
let currentVideos = [];
let remoteCameras = [];
let cameraRefreshPending = false;
let cameraInventoryReady = false;
let primedCameraAccount = null;
const cameraIdPattern = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
let selectedSourceHost = null;
let pendingSourceSelection = null;
let videoUploadBusy = false;
let videoRefreshBusy = false;
let lastPlaybackHost = null;
let pendingRenameVideoId = null;
let pendingDeleteVideoId = null;
try { selectedSourceHost = localStorage.getItem("fallguard_selected_source"); } catch (_) {}
let currentIncidents = [];
let seenIncidents = new Set();
let incidentsPrimed = false;
let audioCtx = null;

function logActivity(message) {
  const stamp = new Date().toTimeString().slice(0, 8);
  activityLog.unshift({ stamp, message });
  if (activityLog.length > 60) activityLog.pop();
  renderActivityLog();
}

function cameraLabel(host) {
  return currentCameras.find(camera => camera.host === host)?.name?.trim() || host || "Camera";
}

function incidentTime(value) {
  if (!value) return "";
  const date = new Date(/(?:Z|[+-]\d\d:\d\d)$/.test(value) ? value : value + "Z");
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleTimeString("vi-VN", {hour12:false});
}

function renderActivityLog() {
  const box = document.getElementById("activity-log");
  if (!box) return;
  box.innerHTML = activityLog.length
    ? activityLog.map((r) => `<div class="log-row"><span class="log-time">${r.stamp}</span>${escapeHtml(r.message)}</div>`).join("")
    : '<div class="empty-state">Chưa có hoạt động nào</div>';
}

async function json(url, options = {}) {
  const res = await fetch(url, { ...options, headers: { "X-FallGuard-Client":"web", "X-FG-CSRF":fgCsrf, ...options.headers } });
  if(res.status===401) { fgLock(); throw new Error("Session expired"); }
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || `Yêu cầu thất bại (${res.status})`);
  return res.json();
}

function updateClock() {
  const el = $("clock");
  if (!el) return;
  const now = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  el.textContent = `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
  el.dateTime = now.toISOString();
}

function showToast(message) {
  const el = $("toast");
  if (!el || !uiPreferences.notifications.notices) return;
  el.textContent = message;
  el.hidden = false;
  el.style.opacity = "1";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.style.opacity = "0";
    el.hidden = true;
  }, 5000);
}

["pointerdown", "keydown"].forEach((evt) => {
  window.addEventListener(evt, () => {
    if (!audioCtx) {
      try {
        audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      } catch (_) {
        return;
      }
    }
    if (audioCtx.state === "suspended") audioCtx.resume().catch(() => {});
  }, { passive: true });
});

function playAlertSound() {
  if (!uiPreferences.notifications.sound || !audioCtx || audioCtx.state !== "running") return;
  const t0 = audioCtx.currentTime;
  [[880, 0], [660, 0.32], [880, 0.64]].forEach(([freq, off]) => {
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.type = "sine";
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0.0001, t0 + off);
    gain.gain.exponentialRampToValueAtTime(0.28, t0 + off + 0.04);
    gain.gain.exponentialRampToValueAtTime(0.0001, t0 + off + 0.3);
    osc.connect(gain);
    gain.connect(audioCtx.destination);
    osc.start(t0 + off);
    osc.stop(t0 + off + 0.32);
  });
}

function selectCamera(idx) {
  selectedCameraIndex = idx;
  selectedSourceHost = currentCameras[idx]?.host || null;
  try { localStorage.setItem("fallguard_selected_source", selectedSourceHost || ""); } catch (_) {}
  if (videoAccount && cameraInventoryReady) saveCameraListForReload();
  document.querySelectorAll(".camera-tile").forEach((t, i) => {
    t.classList.toggle("selected", i === selectedCameraIndex);
  });
  document.querySelectorAll(".cam-row").forEach((r, i) => {
    const isSel = i === selectedCameraIndex;
    r.classList.toggle("selected", isSel);
    r.classList.toggle("active", isSel);
  });
  syncVideoPlayback();
  syncRemoteViews();
}

function renderVideos() {
  const hadSources = currentCameras.length > 0;
  currentCameras = [...remoteCameras.map(camera => ({...camera,host:camera.id,role:"camera"})), ...currentVideos.map(video => ({
    ...video, host: `video-${video.id}`, videoId: video.id, name: video.title, role: "video",
  }))];
  const grid = $("camera-grid");
  if (!grid) return;
  if (!currentCameras.length && (!viewInitialized || hadSources)) setView("single", false);
  viewInitialized = true;
  const preferred = pendingSourceSelection || selectedSourceHost;
  const preferredIndex = currentCameras.findIndex(source => source.host === preferred);
  if (preferredIndex >= 0) selectedCameraIndex = preferredIndex;
  else selectedCameraIndex = Math.min(selectedCameraIndex, Math.max(0, currentCameras.length - 1));
  if (pendingSourceSelection && preferredIndex >= 0) {
    selectedSourceHost = pendingSourceSelection;
    pendingSourceSelection = null;
    setView("single", false);
    try { localStorage.setItem("fallguard_selected_source", selectedSourceHost); } catch (_) {}
  }
  const existing = new Map([...grid.querySelectorAll(".camera-tile")].map(tile => [tile.dataset.host,tile]));
  if (currentCameras.length) grid.querySelectorAll(":scope > .empty-state").forEach(element => element.remove());
  grid.classList.toggle("dense", currentCameras.length > 4);
  currentCameras.forEach((source,index) => {
    let tile = existing.get(source.host);
    const isNew = !tile;
    if (!tile) {
      tile = document.createElement("div");
      tile.className = "camera-tile";
      tile.dataset.host = source.host;
      tile.dataset.role = source.role || "main";
    }
    if (isNew) tile.innerHTML = sourceTileMarkup(source);
    tile.dataset.index = String(index);
    tile.dataset.provider = source.provider || "";
    if (isNew || source.role !== "camera") tile.dataset.status = source.status || "";
    tile.classList.toggle("selected", index === selectedCameraIndex);
    const label = tile.querySelector(".tile-name");
    if (label) label.textContent = source.name;
    if (source.role === "video") bindVideoControls(tile, source);
    if (!tile.isConnected || grid.children[index] !== tile) grid.insertBefore(tile,grid.children[index] || null);
    existing.delete(source.host);
  });
  existing.forEach(tile => {
    stopRemoteView(tile);
    const video = tile.querySelector("video");
    if (video) { video.pause(); video.removeAttribute("src"); video.load(); }
    tile.remove();
  });
  if (!currentCameras.length) grid.innerHTML = '<div class="empty-state connect-state"><button class="connect-btn" data-web-click="openScanModal">Kết nối camera</button></div>';
  const pencil = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75"><path d="M17 3a2.85 2.85 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/><path d="m15 5 4 4"/></svg>';
  const trash = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75"><path d="M3 6h18M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/></svg>';
  const rows = role => currentCameras.map((source,index) => {
    if (source.role !== role) return "";
    const kind = role === "video" ? "video" : "camera";
    return `<div class="cam-row ${index === selectedCameraIndex ? "selected active" : ""}" data-index="${index}">
      <button type="button" class="cam-info" aria-label="Chọn ${escapeHtml(source.name)}"><span class="cam-name">${escapeHtml(source.name)}</span><span class="cam-host">${role === "video" ? "Video test" : "Từ xa"}</span></button>
      <div class="cam-actions"><button class="cam-action-btn edit-btn" title="Đổi tên ${kind}" aria-label="Đổi tên ${kind}" data-edit-source="${index}">${pencil}</button><button class="cam-action-btn del-btn" title="Xóa ${kind}" aria-label="Xóa ${kind}" data-delete-source="${index}">${trash}</button></div></div>`;
  }).join("");
  for (const [id,role,empty] of [["video-list","video","Chưa có video test"],["camera-list","camera","Chưa có camera nào"]]) {
    const list = $(id);
    const markup = rows(role) || `<div class="empty-state">${empty}</div>`;
    if (list._fg_markup !== markup) { list.innerHTML = markup; list._fg_markup = markup; }
  }
  syncVideoPlayback();
  syncRemoteViews();
  fitSingleTile();
}

async function refreshCameras() {
  if (cameraRefreshPending || document.hidden) return;
  cameraRefreshPending = true;
  try {
    const {cameras} = await json("/api/web-cameras", {signal:AbortSignal.timeout(14000)});
    cameraInventoryReady = true;
    if (JSON.stringify(cameras) !== JSON.stringify(remoteCameras)) {
      const shouldReconcile = webAiEnabled && webMonitor?.enabled && !webAiChanging;
      remoteCameras = cameras;
      renderVideos();
      if (shouldReconcile) void setWebMonitoring(true).then(refreshWebMonitor).catch(() => {});
      else void refreshWebMonitor();
    } else if (!cameras.length && !$("camera-list").querySelector(".empty-state")) {
      $("camera-list")._fg_markup = "";
      renderVideos();
    }
    if (videoAccount) saveCameraListForReload();
  } catch (error) {
    if (!remoteCameras.length) $("camera-list").textContent = error.message;
  } finally { cameraRefreshPending = false; }
}

function saveCameraListForReload() {
  try {
    sessionStorage.setItem("fallguard-cameras:" + videoAccount, JSON.stringify(remoteCameras.map(
      ({id,name}) => ({id,name})
    )));
    const last = remoteCameras.find(({id}) => id === selectedSourceHost) ?? remoteCameras[0];
    if (last) sessionStorage.setItem("fallguard-recent-camera", JSON.stringify({id:last.id,account:videoAccount}));
    else sessionStorage.removeItem("fallguard-recent-camera");
  } catch {    }
}

function primeRecentCamera() {
  try {
    const last = JSON.parse(sessionStorage.getItem("fallguard-recent-camera"));
    if (!last || !cameraIdPattern.test(last.id) || typeof last.account !== "string") return;
    primedCameraAccount = last.account;
    remoteCameras = [{id:last.id,name:"Camera"}];
    renderVideos();
  } catch {    }
}

function restoreCameraListForReload() {
  if (cameraInventoryReady) { saveCameraListForReload(); return; }
  if (primedCameraAccount && primedCameraAccount !== videoAccount) {
    remoteCameras = [];
    renderVideos();
  }
  try {
    const cached = JSON.parse(sessionStorage.getItem("fallguard-cameras:" + videoAccount) || "[]");
    if (!Array.isArray(cached) || !cached.length) return;
    remoteCameras = cached.filter(camera => typeof camera?.name === "string" &&
      cameraIdPattern.test(camera.id)).slice(0,16);
    if (remoteCameras.length) renderVideos();
  } catch {    }
}

async function refreshVideos(render = true) {
  if (videoRefreshBusy) return;
  videoRefreshBusy = true;
  try {
    currentVideos = await listBrowserVideos();
    if (render) renderVideos();
  } catch (error) { showToast(error.message); } finally { videoRefreshBusy = false; }
}

async function uploadTestVideos(input) {
  if (videoUploadBusy) return;
  const files = [...input.files];
  if (!files.length) return;
  videoUploadBusy = true;
  const button = $("upload-video-btn");
  button.disabled = true;
  try {
    for (const file of files) {
      button.textContent = "Đang lưu…";
      try {
        const item = await saveBrowserVideo(file);
        pendingSourceSelection = `video-${item.id}`;
        await refreshVideos();
        showToast(item.reused ? "Đã mở video có sẵn" : "Đã lưu video test");
      } catch (error) { showToast(error.message); }
    }
  } finally {
    input.value = "";
    videoUploadBusy = false;
    button.disabled = false;
    button.textContent = "+ Thêm";
  }
}



function openRenameModal(idx, event) {
  if (event) event.stopPropagation();
  const cam = currentCameras[idx];
  if (!cam) return;
  pendingRenameHost = cam.host;
  pendingRenameVideoId = cam.role === "video" ? cam.videoId : null;
  $("rename-modal-title").textContent = pendingRenameVideoId ? "Đổi tên video" : "Đổi tên camera";
  const input = document.getElementById("rename-cam-input");
  if (input) input.value = cam.name;
  const modal = document.getElementById("rename-modal");
  if (modal) modal.hidden = false;
  setTimeout(() => {
    input?.focus();
    input?.select();
  }, 50);
}

function closeRenameModal() {
  const modal = document.getElementById("rename-modal");
  if (modal) modal.hidden = true;
  pendingRenameHost = null;
  pendingRenameVideoId = null;
}

async function submitRenameModal() {
  if (!pendingRenameHost) return;
  const input = document.getElementById("rename-cam-input");
  const newName = input ? input.value.trim() : "";
  if (!newName) {
    showToast("Vui lòng nhập tên");
    return;
  }
  try {
    const isVideo = Boolean(pendingRenameVideoId);
    if (isVideo) await renameBrowserVideo(pendingRenameVideoId, newName);
    else await json("/api/web-cameras/" + encodeURIComponent(pendingRenameHost), {
      method:"PATCH", headers:{"Content-Type":"application/json"}, body:JSON.stringify({name:newName}),
    });
    closeRenameModal();
    showToast(isVideo ? "Đã đổi tên video" : "Đã đổi tên camera");
    await (isVideo ? refreshVideos() : refreshCameras());
  } catch (error) { showToast(error.message); }
}

function openDeleteModal(idx, event) {
  if (event) event.stopPropagation();
  const cam = currentCameras[idx];
  if (!cam) return;
  pendingDeleteHost = cam.host;
  pendingDeleteVideoId = cam.role === "video" ? cam.videoId : null;
  $("delete-modal-title").textContent = pendingDeleteVideoId ? "Xác nhận xóa video" : "Xác nhận xóa camera";
  $("delete-confirm-btn").textContent = pendingDeleteVideoId ? "Xóa video" : "Xóa camera";
  const nameEl = document.getElementById("del-cam-name");
  if (nameEl) nameEl.textContent = cam.name;
  const modal = document.getElementById("delete-modal");
  if (modal) modal.hidden = false;
}

function closeDeleteModal() {
  const modal = document.getElementById("delete-modal");
  if (modal) modal.hidden = true;
  pendingDeleteHost = null;
  pendingDeleteVideoId = null;
}

async function submitDeleteModal() {
  if (!pendingDeleteHost) return;
  if (!pendingDeleteHost) return;
  const name = $("del-cam-name").textContent;
  try {
    const isVideo = Boolean(pendingDeleteVideoId);
    if (isVideo) await deleteBrowserVideo(pendingDeleteVideoId);
    else await json("/api/web-cameras/" + encodeURIComponent(pendingDeleteHost), {method:"DELETE"});
    closeDeleteModal();
    showToast(`Đã xóa ${name}`);
    logActivity(`Đã xóa video ${name}`);
    await (isVideo ? refreshVideos() : refreshCameras());
  } catch (error) { showToast(error.message); }
}

function renderIncidents(incidents) {
  currentIncidents = (incidents || []).filter(row => !row.resolved_at);
  const unresolved = currentIncidents.length + testVideoNotices.length;
  for (const id of ["incident-count","nav-incident-count"]) if ($(id)) $(id).textContent = unresolved;
  const fresh = currentIncidents.filter(row => !seenIncidents.has(row.id));
  seenIncidents = new Set(currentIncidents.map(row => row.id));
  if (incidentsPrimed) {
    const alerts = fresh.filter(row => !row.acknowledged_at && !row.resolved_at);
    if (alerts.length) playAlertSound();
    for (const row of alerts) logActivity("Phát hiện ngã · " + (row.host ? cameraLabel(row.host) : cameraLabel(row.camera)));
  }
  incidentsPrimed = true;
  const feed = $("incident-feed"); if (!feed) return;
  const liveMarkup = currentIncidents.map(row => `<article class="incident state-fall" data-incident-id="${escapeHtml(row.id)}" tabindex="0" role="button">
    <div class="inc-heading"><div class="inc-id">PHÁT HIỆN NGÃ</div><time class="inc-time">${incidentTime(row.created_at)}</time></div>
    <div class="inc-camera">${escapeHtml(row.host ? (currentCameras.find(c => c.host === row.host)?.name?.trim() || row.camera || row.host) : cameraLabel(row.camera))}</div>
    <div class="inc-ack-hint">Đã xác nhận</div>
    </article>`).join("");
  const testMarkup = testVideoNotices.map(row => `<article class="incident state-fall">
    <div class="inc-heading"><div class="inc-id">VIDEO TEST · PHÁT HIỆN NGÃ</div><time class="inc-time">${incidentTime(row.created_at)}</time></div>
    <div class="inc-camera">${escapeHtml(row.camera)}</div></article>`).join("");
  const markup = liveMarkup + testMarkup || '<div class="empty-state">Chưa có thông báo nào</div>';
  if (feed._fg_markup !== markup) { feed.innerHTML = markup; feed._fg_markup = markup; }
}

async function dismissIncident(id) {
  if (!id) return;
  const removed = currentIncidents.find(row => row.id === id);
  currentIncidents = currentIncidents.filter(row => row.id !== id);
  renderIncidents(currentIncidents);
  try {
    await json("/api/web-incidents/resolve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }),
    });
    if (removed) logActivity("Đã xác nhận cảnh báo · " + (removed.camera || "Camera"));
  } catch (error) {
    showToast(error.message);
    void refreshNotices();
  }
}

async function refreshNotices() {
  if (document.hidden || refreshBusy) return;
  refreshBusy = true;
  try {
    renderIncidents(await json("/api/web-incidents", {signal:AbortSignal.timeout(10000)}));
  } catch (error) {
    if (activityLog[0]?.message !== "Chưa đồng bộ được thông báo") logActivity("Chưa đồng bộ được thông báo");
  } finally { refreshBusy = false; }
}

function setView(view, persist = true) {
  const isSingle = view === "single";
  closeVideoOptions();
  document.querySelectorAll(".view-switch .chip").forEach((c) => {
    c.classList.toggle("active", c.dataset.view === view);
  });
  const grid = $("camera-grid");
  if (grid) grid.classList.toggle("single", isSingle);
  fitSingleTile();
  syncVideoPlayback();
  syncRemoteViews();
  try {
    if (persist) localStorage.setItem("fallguard_view", view);
  } catch (_) {}
}

function escapeHtml(value) {
  return String(value ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;").replace(/'/g,"&#39;");
}

async function initializeDashboard() {
  primeRecentCamera();
  void refreshCameras();
  try {videoAccount = (await fgInitializeAccount()).account_id;} catch {const e=document.getElementById("splash-error");e.hidden=false;e.textContent="Không kết nối được. Hãy tải lại trang.";return;}
  restoreCameraListForReload();
  void fgEndSplash(0);

$("camera-grid")?.addEventListener("click", (e) => {
  if (e.target.closest("video, button, input, a")) return;
  const tile = e.target.closest(".camera-tile");
  if (!tile) return;
  const idx = parseInt(tile.dataset.index, 10);
  if (!isNaN(idx)) {
    selectCamera(idx);

  }
});

document.querySelector(".rail-left")?.addEventListener("click", (e) => {
  if (e.target.closest(".cam-actions") || e.target.closest(".cam-rename-input")) return;
  const row = e.target.closest(".cam-row");
  if (!row) return;
  const idx = parseInt(row.dataset.index, 10);
  if (!isNaN(idx)) {
    selectCamera(idx);

  }
});

document.querySelectorAll(".view-switch .chip").forEach((chip) => {
  chip.addEventListener("click", () => setView(chip.dataset.view));
});

setView("single", false);

document.querySelectorAll(".nav-item").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".nav-item").forEach((t) => {
      t.classList.remove("active");
      t.setAttribute("aria-selected", "false");
    });
    tab.classList.add("active");
    tab.setAttribute("aria-selected", "true");
    document.body.dataset.tab = tab.dataset.tab;
    syncRemoteViews();
    syncTestVideoAi();
  });
});

document.getElementById("rename-cam-input")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") submitRenameModal();
  if (e.key === "Escape") closeRenameModal();
});

window.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    const openSelect = document.querySelector(".custom-select.open");
    if (openSelect) {
      openSelect.classList.remove("open");
      openSelect.querySelector(".custom-select-trigger")?.setAttribute("aria-expanded", "false");
      return;
    }
    closeRenameModal();
    closeDeleteModal();
    closeScanModal();
    closeSettingsModal();
  }
});


$("incident-feed")?.addEventListener("click", event => {
  const card = event.target.closest(".incident[data-incident-id]");
  if (card) void dismissIncident(card.dataset.incidentId);
});
$("incident-feed")?.addEventListener("keydown", event => {
  if (event.key !== "Enter" && event.key !== " ") return;
  const card = event.target.closest(".incident[data-incident-id]");
  if (card) {
    event.preventDefault();
    void dismissIncident(card.dataset.incidentId);
  }
});
$("camera-grid")?.addEventListener("dblclick", event => {
  if (event.target.closest("button,input,a")) return;
  const tile = event.target.closest(".camera-tile");
  if (tile) { selectCamera(Number(tile.dataset.index)); setView("single"); }
});
window.addEventListener("keydown", event => {
  if (event.code !== "Space" || event.target.closest("input,textarea,select,button") || document.querySelector('.modal-overlay:not([hidden])')) return;
  const source = currentCameras[selectedCameraIndex];
  const tile = [...document.querySelectorAll('.camera-tile')].find(tile => tile.dataset.host === source?.host);
  if (tile?.querySelector('.tile-video')) { event.preventDefault(); toggleVideo(tile); }
});
initCustomSelects();
initMedia();
updateClock(); setInterval(updateClock,1000);
logActivity("Phiên FallGuard bắt đầu");
loadUiPreferences().finally(refreshNotices);
refreshVideos();
setInterval(refreshNotices, 5000);
setInterval(refreshCameras, 20000);
setInterval(refreshWebMonitor, 5000);
setInterval(() => { if (!document.hidden && $("settings-modal").hidden) loadUiPreferences(); }, 20000);
document.addEventListener("visibilitychange", refreshNotices);

}
window.addEventListener("DOMContentLoaded",initializeDashboard,{once:true});
