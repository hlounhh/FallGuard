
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

function sourceTileMarkup(source) {
  const title = `<span class="tile-name">${escapeHtml(source.name)}</span>`;
  if (source.role === 'video') {
    if (source.status !== 'ready') return title + `<span class="tile-placeholder video-progress">${escapeHtml(videoStateText(source))}</span>`;
    return title + `<video class="tile-video" src="/api/videos/${encodeURIComponent(source.videoId)}/content" playsinline loop muted preload="metadata" aria-label="${escapeHtml(source.name)}"></video>
      <div class="video-controls"><div class="video-controls-row">
        <button type="button" class="media-button video-play" aria-label="Phát video">${mediaIcon('play')}</button>
        <span class="video-time">0:00</span><span class="media-spacer"></span>
        <button type="button" class="media-button video-mute" aria-label="Bật âm thanh">${mediaIcon('muted')}</button>
        <button type="button" class="media-button video-fullscreen" aria-label="Toàn màn hình">${mediaIcon('fullscreen')}</button>
        <button type="button" class="media-button video-more" aria-label="Tùy chọn video" aria-haspopup="menu" aria-expanded="false">${mediaIcon('more')}</button>
      </div><input class="video-seek" type="range" min="0" max="1" step="0.01" value="0" aria-label="Tua video"></div>`;
  }
  return title + `<span class="tile-status"></span><img class="tile-frame" alt="${escapeHtml(source.name)}" hidden onload="tileFrameLoad(this)" onerror="tileFrameError(this)"><canvas class="tile-canvas" hidden></canvas><span class="tile-placeholder">Đang kết nối…</span>`;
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
  video.ontimeupdate = () => { updateVideoControls(tile); if (!video.seeking) testVideoTime(video,tile._fg_source); };
  for (const event of ['play','pause','loadedmetadata','volumechange','seeked','durationchange']) video.addEventListener(event,() => updateVideoControls(tile));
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
  if (video.paused) video.play().catch(() => showToast('Bấm phát để bắt đầu video')); else video.pause();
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
    else if (transition || !video._fg_started) { video._fg_started=true; video.play().catch(() => updateVideoControls(tile)); }
  });
  playbackLayout=layout; lastPlaybackHost=selected;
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
  menu.innerHTML='<div class="video-menu-heading">Tốc độ phát</div>' + [0.5,1,1.5,2].map(rate => `<button role="menuitemradio" aria-checked="${video.playbackRate===rate}" data-rate="${rate}"><span>${rate===1?'Bình thường':rate+'×'}</span><span>${video.playbackRate===rate?'✓':''}</span></button>`).join('') + `<div class="menu-divider"></div><button role="menuitemcheckbox" aria-checked="${video.loop}" data-loop><span>Lặp video</span><span>${video.loop?'✓':''}</span></button><a role="menuitem" href="/api/videos/${encodeURIComponent(tile._fg_source.videoId)}/content" download="${escapeHtml(tile._fg_source.name.replace(/[\\/:*?"<>|]/g,'_'))}.mp4">Tải video xuống</a>`;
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
function cameraPlaceholder(status) {
  return {setup_required:'Cần thiết lập kết nối Imou từ xa',authorization_required:'Cần liên kết lại tài khoản Imou',connection_failed:'Chưa mở được luồng Imou · Đang thử lại…',down:'Mất tín hiệu — đang thử lại…'}[status] || 'Đang kết nối…';
}
function cameraVisible(tile) {
  if (document.hidden || document.fullscreenElement) return false;
  const grid=$('camera-grid');
  if (grid.classList.contains('single') && !tile.classList.contains('selected')) return false;
  const rect=tile.getBoundingClientRect(),area=grid.getBoundingClientRect();
  return rect.width>0 && rect.height>0 && rect.bottom>area.top && rect.top<area.bottom;
}
function stopCloudPipeline(tile) {
  tile._fg_abort?.abort(); tile._fg_abort=null;
  clearInterval(tile._fg_timer); tile._fg_timer=null;
  if (tile._fg_raf) cancelAnimationFrame(tile._fg_raf); tile._fg_raf=null;
  clearTimeout(tile._fg_retryTimer); tile._fg_retryTimer=null;
  tile._fg_queue=[];
}
function cloudPreviewReady(host) {
  return cloudEnabled && cloudInfo?.reachable===true &&
    cloudInfo?.connected===true &&
    Array.isArray(cloudInfo.cameras) &&
    cloudInfo.cameras.some(camera => camera.camera===host && camera.active===true && camera.ann_age<1.5);
}
function applyPreviewMode(force=false) {
  document.querySelectorAll('.camera-tile:not([data-role="video"])').forEach(tile => {
    const blocked=['setup_required','authorization_required','connection_failed'].includes(tile.dataset.status);
    const mode=cameraVisible(tile) && !blocked ? (tile.dataset.provider!=='imou' && cloudPreviewReady(tile.dataset.host) ? 'cloud':'raw') : 'hidden';
    const profile=$('camera-grid').classList.contains('single')?'focus':'grid';
    if (!force && tile._fg_mode===mode && (mode!=='cloud' || tile._fg_profile===profile)) return;
    tile._fg_profile=profile;
    stopCloudPipeline(tile); tile._fg_mode=mode;
    const image=tile.querySelector('.tile-frame'),canvas=tile.querySelector('canvas'),placeholder=tile.querySelector('.tile-placeholder');
    if (image) { image.hidden=true; image.removeAttribute('src'); }
    if (canvas) canvas.hidden=true;
    if (placeholder) placeholder.textContent=cameraPlaceholder(tile.dataset.status);
    if (mode==='cloud') startCloudPipeline(tile);
    if (mode==='raw' && image) image.src=`/api/stream/${encodeURIComponent(tile.dataset.host)}`;
  });
}
function updateTileStatus() {
  currentCameras.forEach((source,index) => {
    if (source.role==='video') return;
    const tile=document.querySelector(`.camera-tile[data-index="${index}"]`); if (!tile) return;
    const dot=tile.querySelector('.tile-status'),placeholder=tile.querySelector('.tile-placeholder');
    if (dot) dot.className='tile-status'+(source.status==='live'?' ok':source.status==='down'?' bad':'');
    if (placeholder && tile.querySelector('.tile-frame')?.hidden && tile.querySelector('canvas')?.hidden) placeholder.textContent=cameraPlaceholder(source.status);
  });
  updateCameraHealthDisplay(cameraSources);
}
function tileFrameLoad(image) {
  const tile=image.closest('.camera-tile'); if (!tile || tile._fg_mode!=='raw') return;
  tile._fg_rawRetry=0;
  image.hidden=false; tile.querySelector('.tile-placeholder').textContent='';
}
function tileFrameError(image) {
  const tile=image.closest('.camera-tile'); if (!tile || tile._fg_mode!=='raw') return;
  image.hidden=true; tile.querySelector('.tile-placeholder').textContent=cameraPlaceholder(tile.dataset.status==='live'?'down':tile.dataset.status);
  clearTimeout(tile._fg_retryTimer);
  tile._fg_rawRetry=Math.min(2500,(tile._fg_rawRetry || 350)*2);
  tile._fg_retryTimer=setTimeout(() => { if (tile.isConnected && tile._fg_mode==='raw' && cameraVisible(tile)) image.src=`/api/stream/${encodeURIComponent(tile.dataset.host)}?t=${Date.now()}`; },tile._fg_rawRetry);
}
function findBytes(bytes,needle,start=0) {
  outer: for (let index=start;index<=bytes.length-needle.length;index++) {
    for (let offset=0;offset<needle.length;offset++) if (bytes[index+offset]!==needle[offset]) continue outer;
    return index;
  }
  return -1;
}
function startCloudPipeline(tile) {
  const controller=new AbortController(); tile._fg_abort=controller;
  const canvas=tile.querySelector('canvas'),image=tile.querySelector('img'),placeholder=tile.querySelector('.tile-placeholder');
  const ctx=canvas.getContext('2d',{alpha:false}); let drawing=false,lastDraw=0;
  const queue=tile._fg_queue=[];
  const boundary=new TextEncoder().encode('--fgframe\r\n'),endHeader=new TextEncoder().encode('\r\n\r\n');
  const scheduleDraw=()=>{
    if (controller.signal.aborted || drawing || tile._fg_raf || !queue.length) return;
    tile._fg_raf=requestAnimationFrame(async()=>{
    tile._fg_raf=null;
    if (controller.signal.aborted || drawing) return;
    while(queue.length && performance.now()-queue[0].at>150)queue.shift();
    if(!queue.length)return;
    const bytes=queue.shift().bytes; drawing=true;
    try {
      const bitmap=await createImageBitmap(new Blob([bytes],{type:'image/jpeg'}));
      if (controller.signal.aborted) { bitmap.close(); return; }
      const max=$('camera-grid').classList.contains('single')?qualityProfile().width:512;
      const ratio=Math.min(1,max/bitmap.width);
      const width=Math.round(bitmap.width*ratio),height=Math.round(bitmap.height*ratio);
      if (canvas.width!==width || canvas.height!==height) { canvas.width=width; canvas.height=height; }
      ctx.drawImage(bitmap,0,0,width,height); bitmap.close();
      canvas.hidden=false; image.hidden=true; placeholder.textContent=''; lastDraw=Date.now();
    } catch (_) {} finally { drawing=false; scheduleDraw(); }
    });
  };
  tile._fg_timer=setInterval(()=>{
    if (!controller.signal.aborted && Date.now()-lastDraw>5000) {
      canvas.hidden=true; placeholder.textContent=cloudInfo?.connected?'GPU đang nhận hình…':'Worker GPU chưa kết nối';
    }
  },500);
  (async () => {
    while (!controller.signal.aborted) {
      let reader;
      try {
        const response=await fetch(`/api/relay-annotated/${encodeURIComponent(tile.dataset.host)}`,{cache:'no-store',signal:controller.signal});
        if (!response.ok || !response.body) throw new Error('stream unavailable');
        reader=response.body.getReader(); let buffer=new Uint8Array(0);
        while (!controller.signal.aborted) {
          const {done,value}=await reader.read(); if (done) break;
          const merged=new Uint8Array(buffer.length+value.length); merged.set(buffer); merged.set(value,buffer.length); buffer=merged;
          while (true) {
            const start=findBytes(buffer,boundary);
            if (start<0) { if (buffer.length>boundary.length) buffer=buffer.slice(-boundary.length); break; }
            const headerEnd=findBytes(buffer,endHeader,start+boundary.length);
            if (headerEnd<0) { buffer=buffer.slice(start); break; }
            const headers=new TextDecoder().decode(buffer.subarray(start+boundary.length,headerEnd));
            const length=Number(headers.match(/Content-Length:\s*(\d+)/i)?.[1]);
            if (!length || length>12*1024*1024) { buffer=buffer.slice(headerEnd+4); continue; }
            const dataStart=headerEnd+4;
            if (buffer.length<dataStart+length) { buffer=buffer.slice(start); break; }
            if(queue.length>=3)queue.shift();
            queue.push({bytes:buffer.slice(dataStart,dataStart+length),at:performance.now()});
            buffer=buffer.slice(dataStart+length); scheduleDraw();
          }
          if (buffer.length>12*1024*1024) buffer=new Uint8Array(0);
        }
      } catch (_) {} finally { try { await reader?.cancel(); } catch (_) {} }
      if (controller.signal.aborted) return;
      await new Promise(resolve => { const finish=()=>{clearTimeout(timer);controller.signal.removeEventListener('abort',finish);resolve();};const timer=setTimeout(finish,3000);controller.signal.addEventListener('abort',finish,{once:true}); });
    }
  })();
}
function cleanupPreviewCache() {
  closeVideoOptions(); applyPreviewMode(true);
  document.querySelectorAll('.tile-video').forEach(video => { if (video.readyState>=2) video.currentTime=video.currentTime; });
  showToast('Đã dọn bộ nhớ đệm xem trước');
}
function initMedia() {
  new ResizeObserver(() => { fitSingleTile(); document.querySelectorAll('.camera-tile[data-role="video"]').forEach(updateVideoControls); applyPreviewMode(); }).observe($('camera-grid'));
  $('camera-grid').addEventListener('scroll',() => { applyPreviewMode(); closeVideoOptions(); },{passive:true});
  document.addEventListener('click',event => { if (!event.target.closest('#video-options-menu,.video-more')) closeVideoOptions(); });
  document.addEventListener('fullscreenchange',() => { closeVideoOptions(); if (!document.fullscreenElement) document.body.append($('video-options-menu')); syncVideoPlayback(); applyPreviewMode(); });
  document.addEventListener('visibilitychange',() => {
    document.querySelectorAll('.tile-video').forEach(video => {
      if (document.hidden) { video._fg_visibilityPaused=!video.paused; if (!video.paused) video.pause(); }
      else if (video._fg_visibilityPaused) { video._fg_visibilityPaused=false; const tile=video.closest('.camera-tile'); if (!$('camera-grid').classList.contains('single') || tile.classList.contains('selected')) video.play().catch(()=>{}); }
    });
    applyPreviewMode();
  });
  window.addEventListener('resize',closeVideoOptions);
  window.addEventListener('keydown',event => { if (event.key==='Escape') closeVideoOptions(); });
}
