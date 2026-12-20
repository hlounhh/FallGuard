
const mediaIcons = {
  play:'<path fill="currentColor" stroke="none" d="M7 4v16l13-8z"/>',
  pause:'<path d="M8 5v14M16 5v14" stroke-width="4"/>',
  muted:'<path d="M11 5 6 9H3v6h3l5 4zM16 9l6 6M22 9l-6 6"/>',
  volume:'<path d="M11 5 6 9H3v6h3l5 4zM15 8c3 2 3 6 0 8M18 5c5 4 5 10 0 14"/>',
  fullscreen:'<path d="M8 3H3v5M16 3h5v5M21 16v5h-5M8 21H3v-5"/>',
  more:'<circle cx="12" cy="5" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="12" cy="19" r="1"/>'
};
const mediaIcon = name => `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${mediaIcons[name]}</svg>`;
let playbackLayout = null;
let webAiEnabled = false;
let webAiChanging = false;
let webMonitor = null;
const poseEdges = [[5,6],[5,7],[7,9],[6,8],[8,10],[5,11],[6,12],[11,12],[11,13],[13,15],[12,14],[14,16],[0,1],[0,2],[1,3],[2,4]];

function sourceTileMarkup(source) {
  const title = `<span class="tile-name">${escapeHtml(source.name)}</span>`;
  if (source.role === "camera") return title + '<span class="tile-status"></span><canvas class="remote-frame" hidden aria-hidden="true"></canvas><video class="remote-stream" muted playsinline hidden aria-hidden="true"></video><svg class="remote-pose" aria-hidden="true" preserveAspectRatio="xMidYMid slice"></svg><span class="tile-placeholder">Đang kết nối…</span>';
  return title + `<video class="tile-video" src="${escapeHtml(source.url)}" playsinline loop muted preload="metadata" aria-label="${escapeHtml(source.name)}"></video>
      <svg class="remote-pose" aria-hidden="true" preserveAspectRatio="xMidYMid meet"></svg>
      <div class="video-analysis-status" hidden></div>
      <div class="video-controls"><div class="video-controls-row">
        <button type="button" class="media-button video-play" aria-label="Phát video">${mediaIcon('play')}</button>
        <span class="video-time">0:00</span><span class="media-spacer"></span>
        <button type="button" class="media-button video-mute" aria-label="Bật âm thanh">${mediaIcon('muted')}</button>
        <button type="button" class="media-button video-fullscreen" aria-label="Toàn màn hình">${mediaIcon('fullscreen')}</button>
        <button type="button" class="media-button video-more" aria-label="Tùy chọn video" aria-haspopup="menu" aria-expanded="false">${mediaIcon('more')}</button>
      </div><input class="video-seek" type="range" min="0" max="1" step="0.01" value="0" aria-label="Tua video"></div>`;
}

function syncRemoteViews() {
  const grid = $("camera-grid");
  if (!grid) return;
  const tiles = [...grid.querySelectorAll('[data-role="camera"]')];
  const single = grid.classList.contains("single");
  const visible = document.body.dataset.tab === "cameras" || !matchMedia("(max-width: 760px)").matches;
  const active = tiles.filter(tile => !single || tile.classList.contains("selected")).slice(0,4);
  const paused = document.hidden || !visible;
  const quality = uiPreferences.quality;
  for (const tile of tiles) {
    if (!paused && tile._remoteSocket && tile._remoteQuality !== quality) stopRemoteView(tile);
    if (!active.includes(tile)) stopRemoteView(tile);
    else if (tile._setRemotePaused) tile._setRemotePaused(paused);
    else if (!paused) {
      if (tile._retryRemote && visible && tile.dataset.status === "paused") {
        clearTimeout(tile._retryRemote);
        tile._retryRemote = null;
      }
      startRemoteView(tile);
    } else if (tile._retryRemote) {
      clearTimeout(tile._retryRemote);
      tile._retryRemote = null;
      tile.dataset.status = "paused";
    }
  }
  updateRemoteHealth();
}

function updateRemoteHealth() {
  const live = Boolean(document.querySelector('.camera-tile[data-role="camera"][data-status="live"]'));
  const reconnecting = Boolean(document.querySelector('.camera-tile[data-role="camera"][data-status="reconnecting"]'));
  const waiting = Boolean(document.querySelector('.camera-tile[data-role="camera"][data-status="waiting"]'));
  $("cam-dot").className = "health-dot " + (live ? "ok" : remoteCameras.length ? "warn" : "idle");
  $("cam-status-text").textContent = live ? "Camera: Trực tiếp" : reconnecting ? "Camera: Đang kết nối lại" : waiting ? "Camera: Chờ hình mới" : remoteCameras.length ? "Camera: Đang kết nối" : "Camera: Chưa kết nối";
  const online = webAiEnabled && [...document.querySelectorAll(".camera-tile")].some(tile => Date.now() - (tile._aiAt || 0) < 2500);
  const testStatus = webAiEnabled ? testVideoHealth() : "";
  $("ai-dot").className = "health-dot " + (online || testStatus === "Video đã phân tích" ? "ok" : testStatus ? "warn" : "bad");
  const coverage = webAiEnabled && remoteCameras.length && webMonitor
    ? `${webMonitor.active}/${remoteCameras.length} camera` : "";
  $("health-text").textContent = "AI: " + (coverage || (online ? "Đang online" : testStatus || "Đang offline"));
  const button = $("engine-btn");
  button.disabled = webAiChanging || !remoteCameras.length && !currentVideos.length;
  button.textContent = webAiEnabled ? "Dừng AI" : "Bật AI";
  button.classList.toggle("running", webAiEnabled);
  button.classList.toggle("stopped", !webAiEnabled);
  button.setAttribute("aria-pressed", String(webAiEnabled));
}

function resetRemoteAi(tile) {
  tile._aiAt = 0;
  clearTimeout(tile._aiTimer);
  tile.querySelector(".remote-pose")?.replaceChildren();
}

async function setWebMonitoring(enabled) {
  return json("/api/web-monitor", {
    method:"POST", headers:{"Content-Type":"application/json"},
    body:JSON.stringify({enabled}), signal:AbortSignal.timeout(16000)
  });
}

async function refreshWebMonitor() {
  if (!remoteCameras.length || document.hidden || webAiChanging) return;
  try {
    const state = await json("/api/web-monitor",{signal:AbortSignal.timeout(6000)});
    if (webAiChanging) return;
    webMonitor = state;
    if (webAiEnabled !== state.enabled) {
      webAiEnabled = state.enabled;
      if (!state.enabled) document.querySelectorAll('[data-role="camera"]').forEach(resetRemoteAi);
      syncTestVideoAi();
    }
    updateRemoteHealth();
  } catch {    }
}

async function toggleWebAi() {
  if (webAiChanging) return;
  const enabled = !webAiEnabled;
  webAiChanging = true;
  updateRemoteHealth();
  try {
    if (remoteCameras.length) {
      const state = await setWebMonitoring(enabled);
      webMonitor = {enabled, active:0, monitoring:state.monitoring};
    }
    webAiEnabled = enabled;
    if (!enabled) document.querySelectorAll('[data-role="camera"]').forEach(resetRemoteAi);
    syncTestVideoAi();
  } catch (error) {
    showToast(error.message);
  } finally {
    webAiChanging = false;
    updateRemoteHealth();
  }
}

function drawRemotePose(tile, result, live = true) {
  const overlay = tile.querySelector(".remote-pose");
  if (!webAiEnabled || !result.ok || !(result.width > 0 && result.height > 0)) return;
  const elements = [];
  const append = (tag, attributes) => {
    const element = document.createElementNS("http://www.w3.org/2000/svg",tag);
    for (const [name,value] of Object.entries(attributes)) element.setAttribute(name,value);
    elements.push(element);
    return element;
  };
  const coordinate = p => Array.isArray(p) && Number.isFinite(p[0]) && Number.isFinite(p[1]) && Number(p[2]) >= .35;
  for (const track of (Array.isArray(result.tracks) ? result.tracks : []).slice(0,20)) {
    const color = track.fall ? "#ff4545" : "#63e279";
    const box = Array.isArray(track.box) && track.box.length === 4 && track.box.every(Number.isFinite) ? track.box : null;
    const points = Array.isArray(track.points) ? track.points : [];
    if (box) append("rect",{x:box[0],y:box[1],width:Math.max(0,box[2]-box[0]),height:Math.max(0,box[3]-box[1]),fill:"none",stroke:color,"stroke-width":2});
    if (Number.isFinite(track.confidence) && (box || coordinate(points[0]))) {
      const [x,y] = box || points[0];
      append("text",{x,y:Math.max(12,y-4),fill:color,"font-size":12}).textContent = Math.round(track.confidence*100)+"%";
    }
    for (const [a,b] of poseEdges) if (coordinate(points[a]) && coordinate(points[b]))
      append("line",{x1:points[a][0],y1:points[a][1],x2:points[b][0],y2:points[b][1],stroke:color,"stroke-width":2});
    for (const point of points.slice(0,17)) if (coordinate(point))
      append("circle",{cx:point[0],cy:point[1],r:2,fill:color});
  }
  overlay.setAttribute("viewBox",`0 0 ${result.width} ${result.height}`);
  overlay.replaceChildren(...elements);
  if (!live) return;
  const wasOnline = Date.now() - (tile._aiAt || 0) < 2500;
  tile._aiAt = Date.now();
  tile._inferMs = result.infer_ms;
  clearTimeout(tile._aiTimer);
  tile._aiTimer = setTimeout(() => {resetRemoteAi(tile);updateRemoteHealth();},2500);
  if (!wasOnline) updateRemoteHealth();
}

function stopRemoteView(tile) {
  if (tile._retryRemote) clearTimeout(tile._retryRemote);
  tile._retryRemote = null;
  const socket = tile._remoteSocket;
  tile._remoteSocket = null;
  tile._setRemotePaused = null;
  tile._resumeRemoteAfterNetwork = null;
  tile._closeMp4Preview?.();
  socket?.close();
  const canvas = tile.querySelector(".remote-frame");
  if (canvas) {
    canvas.hidden = true;
    canvas.width = 0;
    const placeholder = tile.querySelector(".tile-placeholder");
    placeholder.textContent = "Đang kết nối…";
    placeholder.hidden = false;
  }
  resetRemoteAi(tile);
  tile.dataset.status = "";
}

function isGrayDecoderFrame(bitmap, sampler) {
  const {width,height} = sampler.canvas;
  sampler.drawImage(bitmap,0,0,width,height);
  const {data} = sampler.getImageData(0,0,width,height);
  let gray = 0;
  for (let i=0; i<data.length; i+=4) {
    const low = Math.min(data[i],data[i+1],data[i+2]);
    const high = Math.max(data[i],data[i+1],data[i+2]);
    if (low >= 112 && high <= 145 && high-low <= 10) gray++;
  }
  return gray > width*height*.92;
}

function openMp4Preview(video, Media, mime, mobile, displayed, failed) {
  const source = new Media();
  const url = URL.createObjectURL(source);
  const pending = [];
  let pendingBytes = 0;
  let buffer;
  let stopped = false;
  let callback;
  let started = false;
  let rebuffering = false;
  const initialBuffer = mobile ? .65 : .35;
  const maxBuffer = mobile ? 1.15 : .82;
  let targetBuffer = initialBuffer;
  let lastChunkAt = 0;
  let lastJitter = 0;
  video.muted = true;
  video.disableRemotePlayback = true;
  video.src = url;
  const pump = () => {
    if (stopped || !buffer || buffer.updating || !pending.length) return;
    const parts = pending.splice(0);
    const size = pendingBytes;
    pendingBytes = 0;
    let payload = parts[0];
    if (parts.length > 1) {
      payload = new Uint8Array(size);
      let offset = 0;
      for (const part of parts) {
        payload.set(new Uint8Array(part),offset);
        offset += part.byteLength;
      }
    }
    try { buffer.appendBuffer(payload); } catch { failed(); }
  };
  function onWaiting() {
    if (!started || rebuffering || video.seeking || document.hidden) return;
    const ranges = video.buffered;
    if (ranges.length && ranges.end(ranges.length-1)-video.currentTime >= .15) return;
    targetBuffer = Math.min(maxBuffer,targetBuffer+.16);
    lastJitter = performance.now();
    rebuffering = true;
    video.pause();
  }
  source.addEventListener("sourceopen", () => {
    if (stopped) return;
    try {
      buffer = source.addSourceBuffer(mime);
      buffer.addEventListener("error",failed);
      buffer.addEventListener("updateend", () => {
        if (stopped) return;
        if (buffer.buffered.length) {
          const last = buffer.buffered.length-1;
          const edge = buffer.buffered.end(last);
          const start = buffer.buffered.start(last);
          const position = video.currentTime;
          const ahead = edge-position;
          const seek = !started || position < start || ahead > targetBuffer+(mobile ? .55 : .43);
          const required = !started ? initialBuffer : targetBuffer;
          if ((!started || rebuffering || position < start) && edge-start < required) { pump(); return; }
          if (rebuffering && !seek && ahead < required) { pump(); return; }
          if (seek) {
            video.currentTime = Math.max(start,edge-targetBuffer);
            started = true;
          }
          rebuffering = false;
          const lead = edge-video.currentTime;
          video.playbackRate = lead < targetBuffer*.45 ? .97 : lead > targetBuffer+.18 ? 1.05 : 1;
          if (video.paused) void video.play().catch(failed);
          const discardBefore = video.currentTime-2;
          if (discardBefore > buffer.buffered.start(0)+1) {
            if (source.readyState === "open") source.setLiveSeekableRange?.(start,edge);
            buffer.remove(0,discardBefore);
            return;
          }
        }
        pump();
      });
      pump();
    } catch { failed(); }
  }, {once:true});
  function presented(_, metadata) {
    if (stopped) return;
    displayed(metadata);
    callback = video.requestVideoFrameCallback(presented);
  }
  callback = video.requestVideoFrameCallback(presented);
  video.addEventListener("error",failed);
  video.addEventListener("waiting",onWaiting);
  return {
    add(bytes) {
      if (stopped) return;
      if (pendingBytes+bytes.byteLength > 2_000_000) { failed(); return; }
      const now = performance.now();
      const gap = (now-lastChunkAt)/1000;
      if (started && gap > .45) {
        targetBuffer = Math.max(targetBuffer,Math.min(maxBuffer,gap+.12));
        lastJitter = now;
      } else if (now-lastJitter > 12000) {
        targetBuffer = Math.max(initialBuffer,targetBuffer-.008);
      }
      lastChunkAt = now;
      pending.push(bytes);
      pendingBytes += bytes.byteLength;
      pump();
    },
    close() {
      if (stopped) return;
      stopped = true;
      video.cancelVideoFrameCallback(callback);
      video.removeEventListener("error",failed);
      video.removeEventListener("waiting",onWaiting);
      video.pause();
      video.playbackRate = 1;
      video.removeAttribute("src");
      video.load();
      video.hidden = true;
      URL.revokeObjectURL(url);
    },
  };
}

function startRemoteView(tile) {
  if (tile._remoteSocket || tile._retryRemote) return;
  const url = new URL("/api/web-cameras/" + encodeURIComponent(tile.dataset.host) + "/view", location.href);
  tile._remoteQuality = uiPreferences.quality;
  url.searchParams.set("quality",tile._remoteQuality);
  const video = tile.querySelector(".remote-stream");
  const Media = window.ManagedMediaSource ?? window.MediaSource;
  const mobile = matchMedia("(pointer: coarse)").matches;
  if (!tile._jpegOnly && Media && video.requestVideoFrameCallback) {
    url.searchParams.set("format","mp4");
    url.searchParams.set("timed","1");
  }
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocket(url);
  tile._remoteSocket = socket;
  socket.binaryType = "arraybuffer";
  const canvas = tile.querySelector(".remote-frame");
  const context = canvas.getContext("2d", {alpha:false});
  const sample = document.createElement("canvas");
  sample.width = 32;
  sample.height = 18;
  const sampler = sample.getContext("2d", {alpha:false,willReadFrequently:true});
  const placeholder = tile.querySelector(".tile-placeholder");
  let decoding = false;
  let latest;
  let paused = false;
  let ready = false;
  let received = 0;
  let relayClockOffset = 0;
  let displaySince = performance.now();
  let displayCount = 0;
  let resumeRevision = 0;
  let deadline = setTimeout(() => socket.close(), 105000);
  let freshnessTimer;
  let reconnectNotice;
  let mp4;
  let mp4Deadline;
  let mp4NeedsSync = false;
  let lastMp4Sync = 0;
  let lastPresented = 0;
  let lastMediaAt = 0;
  let lastReply = performance.now();
  const watchdog = setInterval(() => {
    if (tile._remoteSocket !== socket) { clearInterval(watchdog); return; }
    if (paused || document.hidden || !navigator.onLine) return;
    const silence = performance.now()-lastReply;
    if (silence >= 8500) reconnectStalledSocket();
    else if (silence >= 4000 && socket.readyState === WebSocket.OPEN) socket.send("view:resume");
  }, 2500);
  tile._resumeRemoteAfterNetwork = () => {
    if (!paused && performance.now()-lastReply >= 1250) reconnectStalledSocket();
  };

  function reconnectStalledSocket() {
    if (tile._remoteSocket !== socket || paused) return;
    finishView();
    socket.close();
  }
  function holdVideoFrame() {
    if (video.hidden || video.readyState < 2 || !video.videoWidth) return;
    const scale = Math.min(1,960/video.videoWidth);
    canvas.width = Math.round(video.videoWidth*scale);
    canvas.height = Math.round(video.videoHeight*scale);
    context.drawImage(video,0,0,canvas.width,canvas.height);
    canvas.hidden = false;
  }
  function closeMp4() {
    clearTimeout(mp4Deadline);
    if (mp4) holdVideoFrame();
    mp4?.close();
    mp4 = null;
    tile._closeMp4Preview = null;
  }
  function retryAsJpeg() {
    if (tile._remoteSocket !== socket || !mp4) return;
    tile._jpegOnly = true;
    closeMp4();
    socket.close();
  }
  function syncMp4() {
    if (!mp4 || paused || mp4NeedsSync || socket.readyState !== WebSocket.OPEN) return;
    if (Date.now()-lastMp4Sync < 1000) return;
    mp4NeedsSync = true;
    lastMp4Sync = Date.now();
    socket.send("mp4:sync");
    clearTimeout(mp4Deadline);
    mp4Deadline = setTimeout(() => socket.close(),4500);
  }
  tile._setRemotePaused = (next) => {
    if (paused === next) return;
    paused = next;
    resumeRevision++;
    ready = false;
    latest = null;
    received = 0;
    clearTimeout(deadline);
    clearTimeout(freshnessTimer);
    clearTimeout(reconnectNotice);
    if (paused) {
      resetRemoteAi(tile);
      tile.dataset.status = "paused";
    } else {
      lastReply = performance.now();
      mp4NeedsSync = false;
      markInterrupted(true);
      deadline = setTimeout(() => socket.close(), 105000);
    }
    if (socket.readyState === WebSocket.OPEN) {
      socket.send(paused ? "view:pause" : "view:resume");
      if (!paused) syncMp4();
    }
  };
  function markInterrupted(waiting = false) {
    resetRemoteAi(tile);
    tile.dataset.status = waiting ? "waiting" : "reconnecting";
    delete tile.dataset.fps;
    displaySince = performance.now();
    displayCount = 0;
    if (!waiting && performance.now()-lastMediaAt < 1000) syncMp4();
    placeholder.textContent = "Đang kết nối lại…";
    placeholder.hidden = waiting || !video.hidden || !canvas.hidden;
    updateRemoteHealth();
  }
  function noteDisplayedFrame(count = 1) {
    displayCount += count;
    const displayedAt = performance.now();
    if (!tile.dataset.firstFrameMs) tile.dataset.firstFrameMs = String(Math.round(displayedAt));
    const firstFrame = tile.dataset.status !== "live";
    if (firstFrame) {
      displaySince = displayedAt;
      displayCount = 0;
    } else if (displayedAt-displaySince >= 1000) {
      tile.dataset.fps = (displayCount*1000/(displayedAt-displaySince)).toFixed(1);
      displaySince = displayedAt;
      displayCount = 0;
    }
    tile.dataset.status = "live";
    tile._remoteRetryDelay = 0;
    placeholder.hidden = true;
    clearTimeout(deadline);
    clearTimeout(freshnessTimer);
    clearTimeout(reconnectNotice);
    freshnessTimer = setTimeout(() => markInterrupted(true),mobile ? 1650 : 1250);
    reconnectNotice = setTimeout(markInterrupted,3100);
    deadline = setTimeout(() => socket.close(),72000);
    if (firstFrame) updateRemoteHealth();
  }
  async function paint() {
    decoding = true;
    while (latest && tile._remoteSocket === socket) {
      const {frame, at} = latest;
      const revision = resumeRevision;
      latest = null;
      let bitmap;
      try {
        bitmap = await createImageBitmap(new Blob([frame], {type:"image/jpeg"}));
        if (tile._remoteSocket !== socket || !ready || paused || revision !== resumeRevision ||
            Date.now() - at - relayClockOffset > 500) continue;
        if (sampler && isGrayDecoderFrame(bitmap,sampler)) continue;
        if (canvas.width !== bitmap.width || canvas.height !== bitmap.height) {
          canvas.width = bitmap.width;
          canvas.height = bitmap.height;
        }
        context.drawImage(bitmap,0,0);
        tile._displayFrames = (tile._displayFrames || 0) + 1;
        canvas.hidden = false;
        noteDisplayedFrame();
      } catch {    }
      finally { bitmap?.close(); }
    }
    decoding = false;
  }
  socket.onopen = () => {
    if (tile._remoteSocket !== socket) return;
    lastReply = performance.now();
    socket.send(paused ? "view:pause" : "view:resume");
  };
  socket.onmessage = event => {
    if (tile._remoteSocket !== socket) return;
    lastReply = performance.now();
    if (typeof event.data === "string") {
      try {
        const result = JSON.parse(event.data);
        if (result.type === "mp4-format") {
          closeMp4();
          if (!Media || !Media.isTypeSupported(result.mime)) {
            tile._jpegOnly = true;
            socket.close();
            return;
          }
          mp4NeedsSync = false;
          lastPresented = 0;
          mp4 = openMp4Preview(video,Media,result.mime,mobile,metadata => {
            const count = Math.max(1,metadata.presentedFrames-lastPresented);
            lastPresented = metadata.presentedFrames;
            if (paused || mp4NeedsSync) return;
            clearTimeout(mp4Deadline);
            canvas.hidden = true;
            video.hidden = false;
            noteDisplayedFrame(count);
          },syncMp4);
          tile._closeMp4Preview = closeMp4;
          mp4Deadline = setTimeout(retryAsJpeg,mobile ? 7500 : 4500);
        }
        if (result.type === "mp4-reset") { closeMp4(); mp4NeedsSync = false; }
        if (result.type === "view-ready" && !paused && Number.isFinite(result.at)) {
          relayClockOffset = Date.now() - result.at;
          ready = true;
        }
        if (result.type === "analysis" && tile.dataset.status === "live") drawRemotePose(tile,result);
        if (result.type === "incident") refreshNotices();
        if (result.type === "gpu") {
          if (!result.online) {
            resetRemoteAi(tile);
          }
          updateRemoteHealth();
        }
      } catch {    }
      return;
    }
    if (event.data instanceof ArrayBuffer && event.data.byteLength >= 12) {
      const bytes = new DataView(event.data);
      const tag = bytes.getUint32(0);
      if (tag === 0x46474d31 || tag === 0x46474d32) {
        if (!mp4 || paused || mp4NeedsSync) return;
        if (tag === 0x46474d32 && ready && Date.now() - bytes.getFloat64(4) - relayClockOffset > (mobile ? 2300 : 1500)) {
          syncMp4();
          return;
        }
        lastMediaAt = performance.now();
        mp4.add(event.data.slice(tag === 0x46474d32 ? 12 : 4));
        return;
      }
    }
    if (!(event.data instanceof ArrayBuffer) || event.data.byteLength < 12 || paused || !ready) return;
    if (++received === 4) {
      received = 0;
      if (socket.readyState === WebSocket.OPEN) socket.send("view:seen");
    }
    const relayTime = new DataView(event.data).getFloat64(0);
    if (!Number.isFinite(relayTime) || Date.now() - relayTime - relayClockOffset > 500) return;
    latest = {frame:event.data.slice(8),at:relayTime};
    if (!decoding) void paint();
  };
  function finishView(event) {
    clearInterval(watchdog);
    clearTimeout(deadline);
    clearTimeout(freshnessTimer);
    clearTimeout(reconnectNotice);
    if (tile._remoteSocket !== socket) return;
    closeMp4();
    if (event?.code === 1008) { stopRemoteView(tile); fgLock(); return; }
    tile._remoteSocket = null;
    tile._setRemotePaused = null;
    tile._resumeRemoteAfterNetwork = null;
    if (paused) { tile.dataset.status = "paused"; return; }
    markInterrupted();
    if (canvas.hidden && event?.reason) placeholder.textContent = event.reason;
    tile._remoteRetryDelay = Math.min(8000,(tile._remoteRetryDelay || 500)*2);
    tile._retryRemote = setTimeout(() => {tile._retryRemote = null; syncRemoteViews();}, tile._remoteRetryDelay);
  }
  socket.onclose = finishView;
}
function mediaTime(value) {
  value = Number.isFinite(value) ? Math.max(0,value) : 0;
  return `${Math.floor(value / 60)}:${String(Math.floor(value % 60)).padStart(2,'0')}`;
}
function updateVideoControls(tile) {
  const video = tile.querySelector('video'); if (!video) return;
  const play = tile.querySelector('.video-play'), mute = tile.querySelector('.video-mute'), seek = tile.querySelector('.video-seek');
  const paused = video.paused;
  if (play.dataset.paused !== String(paused)) {
    play.innerHTML = mediaIcon(paused ? 'play' : 'pause'); play.dataset.paused = String(paused);
    play.setAttribute('aria-label',paused ? 'Phát video' : 'Tạm dừng');
  }
  const muted = video.muted || video.volume === 0;
  if (mute.dataset.muted !== String(muted)) {
    mute.innerHTML = mediaIcon(muted ? 'muted' : 'volume'); mute.dataset.muted = String(muted);
    mute.setAttribute('aria-label',muted ? 'Bật âm thanh' : 'Tắt âm thanh');
  }
  const duration = Number.isFinite(video.duration) ? video.duration : 0;
  seek.max = duration || 1;
  const position = seek._dragging ? Number(seek.value) : video.currentTime;
  if (!seek._dragging) seek.value = position;
  seek.style.setProperty('--progress',`${duration ? Math.min(100,position/duration*100) : 0}%`);
  tile.querySelector('.video-time').textContent = mediaTime(position) + (tile.clientWidth > 420 ? ` / ${mediaTime(duration)}` : '');
  tile.classList.toggle('video-paused',paused);
}
function bindVideoControls(tile,source) {
  const video = tile.querySelector('video'); if (!video) return;
  tile._fg_source = source;
  if (video._fg_bound) return;
  video._fg_bound = true;
  const seek = tile.querySelector('.video-seek');
  for (const event of ['play','pause','loadedmetadata','volumechange','seeked','durationchange']) video.addEventListener(event,() => updateVideoControls(tile));
  bindTestVideoAnalysis(tile,video);
  video.addEventListener('error',() => {
    let error = tile.querySelector('.video-error');
    if (!error) { error = document.createElement('span'); error.className='tile-placeholder video-error'; tile.append(error); }
    error.textContent='Không phát được video này trong trình duyệt';
  });
  tile.querySelector('.video-play').onclick = event => { event.stopPropagation(); toggleVideo(tile); };
  tile.querySelector('.video-mute').onclick = event => { event.stopPropagation(); video.muted=!video.muted; if (!video.muted && video.volume===0) video.volume=1; };
  tile.querySelector('.video-fullscreen').onclick = async event => {
    event.stopPropagation();
    try { if (document.fullscreenElement) await document.exitFullscreen(); else await tile.requestFullscreen(); }
    catch (_) { showToast('Trình duyệt chưa cho phép toàn màn hình'); }
  };
  tile.querySelector('.video-more').onclick = event => { event.stopPropagation(); openVideoOptions(tile,event.currentTarget); };
  seek.oninput = () => { seek._dragging=true; updateVideoControls(tile); };
  seek.onchange = () => { video.currentTime=Number(seek.value); seek._dragging=false; updateVideoControls(tile); };
  seek.addEventListener('pointercancel',() => { seek._dragging=false; updateVideoControls(tile); });
  updateVideoControls(tile);
}
function toggleVideo(tile) {
  const video=tile.querySelector('video'); if (!video) return;
  selectCamera(Number(tile.dataset.index));
  if (video.paused) {
    if (canPlayTestVideo(tile)) video.play().catch(() => showToast('Bấm phát để bắt đầu video'));
    else syncTestVideoAi();
  } else video.pause();
}
function syncVideoPlayback() {
  const full=document.fullscreenElement?.closest('.camera-tile');
  const single=$('camera-grid')?.classList.contains('single');
  const selected=currentCameras[selectedCameraIndex]?.host;
  const layout=`${single ? 'single':'grid'}:${full?.dataset.host || ''}`;
  const transition=layout!==playbackLayout || (single && selected!==lastPlaybackHost);
  document.querySelectorAll('.tile-video').forEach(video => {
    const tile=video.closest('.camera-tile');
    const visible=!document.hidden && (full ? tile===full : !single || tile.dataset.host===selected);
    if (!visible) { if (!video.paused) video.pause(); }
    else if (canPlayTestVideo(tile) && (transition || !video._fg_started)) {
      video._fg_started=true;
      video.play().catch(() => updateVideoControls(tile));
    }
  });
  playbackLayout=layout; lastPlaybackHost=selected;
  syncTestVideoAi();
}
function fitSingleTile() {
  const grid=$('camera-grid'); if (!grid) return;
  grid.style.setProperty('--single-width',`${Math.max(0,Math.min(grid.clientWidth,grid.clientHeight*16/9))}px`);
}
function closeVideoOptions() {
  const menu=$('video-options-menu'); if (menu) menu.hidden=true;
  document.querySelectorAll('.video-more[aria-expanded="true"]').forEach(button => button.setAttribute('aria-expanded','false'));
}
function openVideoOptions(tile,button) {
  const menu=$('video-options-menu'),video=tile.querySelector('video'); if (!menu || !video) return;
  const same=!menu.hidden && menu.dataset.host===tile.dataset.host; closeVideoOptions(); if (same) return;
  (document.fullscreenElement || document.body).append(menu);
  menu.dataset.host=tile.dataset.host;
  menu.innerHTML='<div class="video-menu-heading">Tốc độ phát</div>' + [0.5,1,1.5,2].map(rate => `<button role="menuitemradio" aria-checked="${video.playbackRate===rate}" data-rate="${rate}"><span>${rate===1?'Bình thường':rate+'×'}</span><span>${video.playbackRate===rate?'✓':''}</span></button>`).join('') + `<div class="menu-divider"></div><button role="menuitemcheckbox" aria-checked="${video.loop}" data-loop><span>Lặp video</span><span>${video.loop?'✓':''}</span></button><a role="menuitem" href="${escapeHtml(tile._fg_source.url)}" download="${escapeHtml(tile._fg_source.filename)}">Tải video xuống</a>`;
  menu.hidden=false; button.setAttribute('aria-expanded','true');
  const rect=button.getBoundingClientRect();
  menu.style.left=`${Math.max(8,Math.min(innerWidth-menu.offsetWidth-8,rect.right-menu.offsetWidth))}px`;
  menu.style.top=`${Math.max(8,Math.min(innerHeight-menu.offsetHeight-8,rect.top-menu.offsetHeight-8))}px`;
  menu.onclick=event => {
    const target=event.target.closest('button,a'); if (!target) return;
    if (target.dataset.rate) video.playbackRate=Number(target.dataset.rate);
    if ('loop' in target.dataset) video.loop=!video.loop;
    closeVideoOptions();
  };
  menu.querySelector('button')?.focus({preventScroll:true});
}
function initMedia() {
  $("engine-btn").addEventListener("click",toggleWebAi);
  new ResizeObserver(() => { fitSingleTile(); document.querySelectorAll('.camera-tile[data-role="video"]').forEach(updateVideoControls); }).observe($('camera-grid'));
  $('camera-grid').addEventListener('scroll',() => { closeVideoOptions(); },{passive:true});
  document.addEventListener('click',event => { if (!event.target.closest('#video-options-menu,.video-more')) closeVideoOptions(); });
  document.addEventListener('fullscreenchange',() => { closeVideoOptions(); if (!document.fullscreenElement) document.body.append($('video-options-menu')); syncVideoPlayback(); });
  document.addEventListener('visibilitychange',() => {
    document.querySelectorAll('.tile-video').forEach(video => {
      if (document.hidden) { video._fg_visibilityPaused=!video.paused; if (!video.paused) video.pause(); }
      else if (video._fg_visibilityPaused) {
        video._fg_visibilityPaused=false;
        const tile=video.closest('.camera-tile');
        if (canPlayTestVideo(tile) && (!$('camera-grid').classList.contains('single') || tile.classList.contains('selected')))
          video.play().catch(()=>{});
      }
    });
    syncTestVideoAi();
  });
  window.addEventListener('resize',closeVideoOptions);
  document.addEventListener('visibilitychange',syncRemoteViews);
  window.addEventListener('pagehide',event => {
    stopTestVideoAi();
    for (const tile of document.querySelectorAll('[data-role="camera"]')) {
      if (event.persisted) tile._setRemotePaused?.(true);
      else stopRemoteView(tile);
    }
  });
  window.addEventListener('online',() => {
    if (document.hidden) return;
    for (const tile of document.querySelectorAll('[data-role="camera"]')) {
      tile._resumeRemoteAfterNetwork?.();
      if (tile._retryRemote) {
        clearTimeout(tile._retryRemote);
        tile._retryRemote = null;
        tile._remoteRetryDelay = 0;
      }
    }
    syncRemoteViews();
  });
  window.addEventListener('keydown',event => { if (event.key==='Escape') closeVideoOptions(); });
}
