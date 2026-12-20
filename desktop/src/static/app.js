const $ = (id) => document.getElementById(id);

let currentCameras = [];
let viewInitialized = false;
let selectedCameraIndex = 0;
let selectedScanHost = null;
let pendingRenameHost = null;
let pendingDeleteHost = null;
let toastTimer = null;
let connectionState = "up";
const activityLog = [];
let engineRunning = false;
let engineBusy = false;
let engineCamHost = null;
let previewMode = "stream";
let previewTimers = [];
let cloudEnabled = false;
let cloudActive = false;
let cloudInfo = null;
let refreshBusy = false;
let currentVideos = [];
let cameraSources = [];
let selectedSourceHost = null;
let pendingSourceSelection = null;
let videoUploadBusy = false;
let videoRefreshBusy = false;
let lastPlaybackHost = null;
let pendingRenameVideoId = null;
let pendingDeleteVideoId = null;
const alertedVideoFalls = new Set();
try { selectedSourceHost = localStorage.getItem("fallguard_selected_source"); } catch (_) {}
let currentIncidents = [];
const testNotifications = [];
const CLOUD_PREVIEW = "/api/relay-annotated.mjpeg";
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
  if (!res.ok) throw new Error((await res.text()).slice(0, 1000) || `Yêu cầu thất bại (${res.status})`);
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

function formatRelativeTime(dateStr) {
  if (!dateStr) return "—";
  const iso = dateStr.endsWith("Z") || dateStr.includes("+") ? dateStr : dateStr + "Z";
  const date = new Date(iso);
  const diffSec = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
  if (diffSec < 60) return "vừa xong";
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin} phút trước`;
  const diffHours = Math.floor(diffMin / 60);
  if (diffHours < 24) return `${diffHours} giờ trước`;
  const diffDays = Math.floor(diffHours / 24);
  return `${diffDays} ngày trước`;
}

function renderHealth(h) {
  const reachable = h !== null;
  if (reachable !== (connectionState === "up")) {
    connectionState = reachable ? "up" : "down";
    logActivity(reachable ? "Khôi phục kết nối server" : "Mất kết nối server");
  }
  const online = !!cloudInfo?.active;
  const dot = $("ai-dot");
  const label = $("health-text");
  if (dot) dot.className = "health-dot " + (online ? "ok" : "bad");
  if (label) label.textContent = online ? "AI: Đang online" : "AI: Đang offline";
}

function updateCameraHealthDisplay(cameras) {
  const camDot = $("cam-dot");
  const camText = $("cam-status-text");
  if (!camDot || !camText) return;

  const list = cameras || currentCameras || [];
  if (!list.length) {
    camDot.className = "health-dot idle";
    camText.textContent = "Camera: Chưa kết nối";
    return;
  }

  const liveCount = list.filter((c) => c.status === "live").length;
  const downCount = list.filter((c) => c.status === "down").length;
  if (downCount === list.length) {
    camDot.className = "health-dot bad";
    camText.textContent = "Camera: Mất tín hiệu";
  } else if (liveCount > 0 && liveCount < list.length) {
    camDot.className = "health-dot ok";
    camText.textContent = liveCount === 1 ? "Camera: Trực tiếp" : `Camera: ${liveCount} trực tiếp`;
  } else if (liveCount === list.length) {
    camDot.className = "health-dot ok";
    camText.textContent = list.length === 1 ? "Camera: Trực tiếp" : `Camera: ${list.length} trực tiếp`;
  } else {
    camDot.className = "health-dot warn";
    camText.textContent = "Camera: Đang kết nối lại";
  }
}

function renderEngineButton() {
  const btn = $("engine-btn");
  if (!btn) return;
  btn.textContent = engineBusy ? "Đang xử lý…" : cloudEnabled ? "Dừng AI" : "Bật AI";
  btn.className = "chip engine-btn " + (cloudEnabled ? "running" : "stopped");
  btn.disabled = engineBusy;
}

async function toggleEngine() {
  if (engineBusy) return;
  const enabled = !cloudEnabled;
  engineBusy = true;
  renderEngineButton();
  try {
    const result = await json("/api/cloud-toggle", {
      method: "POST", headers: { "Content-Type": "application/json", "X-FallGuard-Client":"web", "X-FG-CSRF":fgCsrf },
      body: JSON.stringify({ enabled }), signal: AbortSignal.timeout(6000),
    });
    cloudEnabled = result.enabled;
    applyPreviewMode(true);
    showToast(enabled ? "Đã gửi lệnh bật AI tới GPU" : "Đã dừng AI");
    logActivity(enabled ? "Bật AI (GPU cloud)" : "Dừng AI (GPU cloud)");
    await refresh();
  } catch (_) {
    showToast("Không gửi được lệnh tới GPU relay. Vui lòng thử lại.");
  } finally {
    engineBusy = false;
    renderEngineButton();
  }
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
  document.querySelectorAll(".camera-tile").forEach((t, i) => {
    t.classList.toggle("selected", i === selectedCameraIndex);
  });
  document.querySelectorAll(".cam-row").forEach((r, i) => {
    const isSel = i === selectedCameraIndex;
    r.classList.toggle("selected", isSel);
    r.classList.toggle("active", isSel);
  });
  syncVideoPlayback();
  applyPreviewMode();
}

function videoStateText(video) {
  if (video.status === "ready") return "Video test";
  if (video.status === "processing") return `Đang xử lý · ${Math.round((video.progress || 0) * 100)}%`;
  if (video.status === "error") return "Xử lý thất bại";
  return "Chờ GPU";
}



function testVideoTime(video, source) {
  for (const timestamp of source.falls || []) {
    const key = `${source.videoId}:${timestamp}`;
    if (video.currentTime >= timestamp && video.currentTime - timestamp < 0.6 && !alertedVideoFalls.has(key)) {
      alertedVideoFalls.add(key);
      playAlertSound();
      testNotifications.unshift({created_at:new Date().toISOString(), name:source.name});
      testNotifications.length = Math.min(testNotifications.length, 100);
      renderIncidents(currentIncidents);
      logActivity(`Video test "${source.name}": phát hiện ngã tại ${Number(timestamp).toFixed(2)}s`);
    }
  }
}

function renderCameras(cameras) {
  const hadSources = currentCameras.length > 0;
  cameraSources = (cameras || []).filter(source => source.role !== "video");
  currentCameras = [...cameraSources, ...currentVideos.map(video => ({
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
  let selectedVideoReady = false;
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
    const mode = source.role === "video" ? (source.status === "ready" ? "ready" : "pending") : "camera";
    if (isNew || tile.dataset.mode !== mode) {
      if (source.role === "video" && mode === "ready" && index === selectedCameraIndex) selectedVideoReady = true;
      tile.querySelector("video")?.pause();
      tile.innerHTML = sourceTileMarkup(source);
      tile.dataset.mode = mode;
      if (source.role !== "video") {
        const image = tile.querySelector(".tile-frame");

      }
    }
    tile.dataset.index = String(index);
    tile.dataset.provider = source.provider || "";
    tile.dataset.status = source.status || "";
    tile.classList.toggle("selected", index === selectedCameraIndex);
    const label = tile.querySelector(".tile-name");
    if (label) label.textContent = source.name;
    if (source.role === "video") {
      const message = tile.querySelector(".video-progress");
      if (message) message.textContent = videoStateText(source);
      bindVideoControls(tile, source);
    }
    if (!tile.isConnected || grid.children[index] !== tile) grid.insertBefore(tile,grid.children[index] || null);
    existing.delete(source.host);
  });
  existing.forEach(tile => {
    stopCloudPipeline(tile);
    const video = tile.querySelector("video");
    if (video) { video.pause(); video.removeAttribute("src"); video.load(); }
    tile.remove();
  });
  if (!currentCameras.length) grid.innerHTML = '<div class="empty-state connect-state"><button class="connect-btn" onclick="openScanModal()">Kết nối camera</button></div>';
  const pencil = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75"><path d="M17 3a2.85 2.85 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/><path d="m15 5 4 4"/></svg>';
  const trash = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75"><path d="M3 6h18M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/></svg>';
  const rows = role => currentCameras.map((source,index) => {
    if ((source.role === "video") !== (role === "video")) return "";
    const kind = role === "video" ? "video" : "camera";
    return `<div class="cam-row ${index === selectedCameraIndex ? "selected active" : ""}" data-index="${index}" data-host="${escapeHtml(source.host)}" role="button" tabindex="0">
      <div class="cam-info"><div class="cam-name">${escapeHtml(source.name)}</div><div class="cam-host">${escapeHtml(kind === "video" ? videoStateText(source) : source.provider === "imou" ? "Imou · Từ xa" : source.host)}</div></div>
      <div class="cam-actions"><button class="cam-action-btn edit-btn" title="Đổi tên ${kind}" aria-label="Đổi tên ${kind}" onclick="openRenameModal(${index},event)">${pencil}</button><button class="cam-action-btn del-btn" title="Xóa ${kind}" aria-label="Xóa ${kind}" onclick="openDeleteModal(${index},event)">${trash}</button></div></div>`;
  }).join("");
  const cameraList = $("camera-list"), videoList = $("video-list");
  for (const [element,markup] of [[cameraList,rows("camera") || '<div class="empty-state">Chưa có camera nào</div>'],
                                [videoList,rows("video") || '<div class="empty-state">Chưa có video test</div>']]) {
    if (element && element._fg_markup !== markup) { element.innerHTML = markup; element._fg_markup = markup; }
  }
  updateTileStatus();
  syncVideoPlayback();
  applyPreviewMode();
  fitSingleTile();
}

async function refreshVideos(render = true) {
  if (videoRefreshBusy) return;
  videoRefreshBusy = true;
  try {
    currentVideos = await json("/api/videos", { signal: AbortSignal.timeout(6000) });
    if (render) renderCameras(cameraSources);
  } catch (_) {} finally { videoRefreshBusy = false; }
}

function uploadVideoFile(file) {
  return new Promise((resolve,reject) => {
    const request = new XMLHttpRequest();
    const title = Array.from(file.name.replace(/\.[^.]+$/, "")).slice(0,120).join("") || "Video test";
    request.open("POST", "/api/videos?" + new URLSearchParams({ filename:file.name,title }));
    request.setRequestHeader("Content-Type", "application/octet-stream");
    request.setRequestHeader("X-FG-CSRF", fgCsrf);
    request.upload.onprogress = event => {
      if (event.lengthComputable) $("upload-video-btn").textContent = `${Math.round(event.loaded / event.total * 100)}%`;
    };
    request.onload = () => {
      if (request.status >= 200 && request.status < 300) {
        try { resolve(JSON.parse(request.responseText)); } catch (_) { reject(new Error("Không đọc được kết quả tải lên")); }
      } else reject(new Error(request.responseText || "Không tải được video"));
    };
    request.onerror = () => reject(new Error("Mất kết nối khi tải video"));
    request.onabort = () => reject(new Error("Đã hủy tải video"));
    request.send(file);
  });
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
      if (file.size > 1024 * 1024 * 1024) { showToast("Video tối đa 1 GB"); continue; }
      button.textContent = "0%";
      try {
        const item = await uploadVideoFile(file);
        pendingSourceSelection = `video-${item.id}`;
        await refreshVideos();
        showToast("Đã tải video lên");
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
  const host = pendingRenameHost;
  const videoId = pendingRenameVideoId;
  try {
    const res = await fetch(videoId ? `/api/videos/${videoId}` : "/api/cameras/rename", {
      method: videoId ? "PATCH" : "POST",
      headers: { "Content-Type": "application/json", "X-FallGuard-Client":"web", "X-FG-CSRF":fgCsrf },
      body: JSON.stringify(videoId ? { title:newName } : { host, name: newName }),
    });
    if (res.ok) {
      closeRenameModal();
      showToast(videoId ? "Đã đổi tên video" : "Đã đổi tên camera");
      logActivity(`Đổi tên ${videoId ? "video" : "camera"} thành "${newName}"`);
      if (videoId) await refreshVideos(); else refresh();
    } else {
      showToast(await res.text());
    }
  } catch (_) {
    showToast("Lỗi kết nối khi đổi tên");
  }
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
  const host = pendingDeleteHost;
  const videoId = pendingDeleteVideoId;
  const name = document.getElementById("del-cam-name")?.textContent || host;
  try {
    const res = await fetch(videoId ? `/api/videos/${videoId}` : "/api/cameras/delete", {
      method: videoId ? "DELETE" : "POST",
      headers: { "Content-Type": "application/json", "X-FallGuard-Client":"web", "X-FG-CSRF":fgCsrf },
      body: JSON.stringify({ host }),
    });
    if (res.ok) {
      closeDeleteModal();
      showToast(`Đã xóa ${name}`);
      logActivity(`Đã xóa ${videoId ? "video" : "camera"} ${name}`);
      if (videoId) await refreshVideos(); else refresh();
    } else {
      showToast(videoId ? "Xóa video thất bại" : "Xóa camera thất bại");
    }
  } catch (_) {
    showToast("Lỗi kết nối khi xóa");
  }
}



function renderIncidents(incidents) {
  currentIncidents = (incidents || []).filter(row => !row.resolved_at);
  const unresolved = currentIncidents.length + testNotifications.length;
  for (const id of ["incident-count","nav-incident-count"]) if ($(id)) $(id).textContent = unresolved;
  const fresh = currentIncidents.filter(row => !seenIncidents.has(row.id));
  currentIncidents.forEach(row => seenIncidents.add(row.id));
  if (incidentsPrimed) {
    const alerts = fresh.filter(row => !row.acknowledged_at && !row.resolved_at);
    if (alerts.length) playAlertSound();
    for (const row of alerts) logActivity("Phát hiện ngã · " + cameraLabel(row.camera));
  }
  incidentsPrimed = true;
  const feed = $("incident-feed"); if (!feed) return;
  const liveMarkup = currentIncidents.map(row => `<article class="incident state-fall" data-incident-id="${escapeHtml(row.id)}" tabindex="0" role="button">
    <div class="inc-heading"><div class="inc-id">PHÁT HIỆN NGÃ</div><time class="inc-time">${incidentTime(row.created_at)}</time></div>
    <div class="inc-camera">${escapeHtml(cameraLabel(row.camera))}</div>
    <div class="inc-ack-hint">Đã xác nhận</div>
    </article>`).join("");
  const testMarkup = testNotifications.map((row, idx) => `<article class="incident state-fall" data-test-idx="${idx}" tabindex="0" role="button"><div class="inc-heading"><div class="inc-id">VIDEO TEST · PHÁT HIỆN NGÃ</div><time class="inc-time">${incidentTime(row.created_at)}</time></div><div class="inc-camera">${escapeHtml(row.name)}</div><div class="inc-ack-hint">Đã xác nhận</div></article>`).join("");
  const markup = testMarkup + liveMarkup || '<div class="empty-state">Chưa có thông báo nào</div>';
  if (feed._fg_markup !== markup) { feed.innerHTML = markup; feed._fg_markup = markup; }
}

function dismissLocalNotice(card) {
  if (!card) return;
  if (card.dataset.testIdx !== undefined) {
    const idx = Number(card.dataset.testIdx);
    if (Number.isInteger(idx) && idx >= 0 && idx < testNotifications.length) {
      testNotifications.splice(idx, 1);
      renderIncidents(currentIncidents);
    }
    return;
  }
  const id = card.dataset.incidentId;
  if (!id) return;
  currentIncidents = currentIncidents.filter(row => row.id !== id);
  renderIncidents(currentIncidents);
  void resolve(id);
}

function receiveGpuEvent(event) {
  if (event.type === "incident") {
    const incident = event.incident;
    const firstAlert = !incidentsPrimed && !seenIncidents.has(incident.id);
    renderIncidents([incident, ...currentIncidents.filter(row => row.id !== incident.id)]);
    if (firstAlert) {
      playAlertSound();
      logActivity("Phát hiện ngã · " + cameraLabel(incident.camera));
    }
  } else if (event.type === "videos-changed") {
    refreshVideos();
  }
}

async function ack(id) {
  try {
    const response = await fetch(`/api/incidents/${id}/ack`, { method: "POST",headers:{"X-FG-CSRF":fgCsrf} });
    if (!response.ok) throw new Error("ack failed");
    showToast("Đã xác nhận");
    logActivity("Xác nhận cảnh báo " + id.slice(0, 8));
    refresh();
  } catch (_) {
    showToast("Thao tác thất bại");
  }
}

async function resolve(id) {
  try {
    const response = await fetch(`/api/incidents/${id}/resolve`, { method: "POST",headers:{"X-FG-CSRF":fgCsrf} });
    if (!response.ok) throw new Error("resolve failed");
    showToast("Đã đánh dấu xử lý xong");
    logActivity("Xử lý xong cảnh báo " + id.slice(0, 8));
    refresh();
  } catch (_) {
    showToast("Thao tác thất bại");
  }
}

async function refresh() {
  if (refreshBusy) return;
  refreshBusy = true;
  try {
  try {
    const cs = await json("/api/cloud-status", { signal: AbortSignal.timeout(6000) });
    cloudActive = !!cs.active;
    cloudInfo = cs;
    if (cs.reachable && !engineBusy) cloudEnabled = !!cs.enabled;
  } catch (_) {
    cloudActive = false;
    cloudInfo = null;
  }

  try {
    const st = await json("/api/engine/status");
    engineRunning = !!st.running;
  } catch (_) {
    engineRunning = false;
  }
  renderEngineButton();
  applyPreviewMode();

  try {
    const health = await json("/api/health").catch(() => null);
    renderHealth(health);
  } catch (_) {
    renderHealth(null);
  }

  try {
    await refreshVideos(false);
    const cameras = await json("/api/cameras").catch(() => []);
    renderCameras(cameras);
  } catch (_) {
    renderCameras([]);
  }

  try {
    const incidents = await json("/api/incidents").catch(() => []);
    renderIncidents(incidents);
  } catch (_) {
    renderIncidents([]);
  }
  } finally {
    refreshBusy = false;
  }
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
  applyPreviewMode();
  try {
    if (persist) localStorage.setItem("fallguard_view", view);
  } catch (_) {}
}

function escapeHtml(value) {
  return String(value ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;").replace(/'/g,"&#39;");
}

async function initializeDashboard() {
  try {await fgInitializeAccount();} catch {const e=document.getElementById("splash-error");e.hidden=false;e.textContent="Không kết nối được. Hãy tải lại trang.";return;}
  Promise.allSettled([document.fonts.ready, ...Array.from(document.images).map(i=>i.decode().catch(()=>{}))]).then(fgEndSplash);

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
  });
});

document.getElementById("cam-pass")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") addSelectedCamera();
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


$("camera-grid")?.addEventListener("dblclick", event => {
  if (event.target.closest("button,input,a")) return;
  const tile = event.target.closest(".camera-tile");
  if (tile) { selectCamera(Number(tile.dataset.index)); setView("single"); }
});
$("incident-feed")?.addEventListener("click", event => {
  const card = event.target.closest(".incident[data-incident-id], .incident[data-test-idx]");
  if (card) { dismissLocalNotice(card); return; }
  const button = event.target.closest("button[data-action]");
  if (button) (button.dataset.action === "ack" ? ack : resolve)(button.dataset.id);
});
$("incident-feed")?.addEventListener("keydown", event => {
  if (event.key !== "Enter" && event.key !== " ") return;
  const card = event.target.closest(".incident[data-incident-id], .incident[data-test-idx]");
  if (card) {
    event.preventDefault();
    dismissLocalNotice(card);
  }
});
document.querySelector(".rail-left")?.addEventListener("keydown", event => {
  if (event.target.closest("button") || !["Enter"," "].includes(event.key)) return;
  const row = event.target.closest(".cam-row");
  if (row) { event.preventDefault(); selectCamera(Number(row.dataset.index)); }
});
window.addEventListener("keydown", event => {
  if (event.code !== "Space" || event.target.closest("input,textarea,select,button") || document.querySelector('.modal-overlay:not([hidden])')) return;
  const source = currentCameras[selectedCameraIndex];
  const tile = [...document.querySelectorAll('.camera-tile')].find(tile => tile.dataset.host === source?.host);
  if (tile?.querySelector('video')) { event.preventDefault(); toggleVideo(tile); }
});
initCustomSelects();
initMedia();
initConnections();
updateClock(); setInterval(updateClock,1000);
logActivity("Phiên FallGuard bắt đầu");
loadUiPreferences().finally(refresh);
const gpuEvents = new EventSource("/api/gpu-events");
gpuEvents.onmessage = message => { try { receiveGpuEvent(JSON.parse(message.data)); } catch (_) {} };
setInterval(refresh,3000);
renderEngineButton();

}
window.addEventListener("DOMContentLoaded",initializeDashboard,{once:true});
