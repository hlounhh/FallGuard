"use strict";

const testVideoNotices = [];
const VIDEO_UPLOAD_CHUNK = 256 * 1024;
const VIDEO_UPLOAD_WINDOW = 8 * VIDEO_UPLOAD_CHUNK;
let testVideoJob = null;

function selectedTestTile() {
  return document.querySelector('.camera-tile.selected[data-role="video"]');
}

function testVideoHealth() {
  const tile = selectedTestTile();
  if (tile?._fg_analysis) return "Video đã phân tích";
  return testVideoJob?.tile === tile && tile ? "Đang phân tích video" : "";
}

function canPlayTestVideo(tile) {
  return !webAiEnabled || !tile.classList.contains("selected") || Boolean(tile._fg_analysis);
}

function videoAnalysisStatus(tile, text, retry, retryLabel = "Thử lại") {
  const box = tile.querySelector(".video-analysis-status");
  if (!box) return;
  box.hidden = !text;
  box.textContent = text || "";
  if (retry) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn-secondary";
    button.textContent = retryLabel;
    button.addEventListener("click", retry);
    box.append(button);
  }
}

function stopTestVideoAi() {
  const job = testVideoJob;
  if (!job) return;
  testVideoJob = null;
  job.socket?.close();
  clearTimeout(job.timeout);
  videoAnalysisStatus(job.tile, "");
}

function syncTestVideoAi() {
  const tile = selectedTestTile();
  if (!webAiEnabled) {
    stopTestVideoAi();
    document.querySelectorAll('.camera-tile[data-role="video"]').forEach(item => {
      videoAnalysisStatus(item, "");
      item._fg_analysisError = false;
      item._fg_videoCursor = null;
      resetRemoteAi(item);
    });
    if (tile?._fg_heldForAi) {
      tile._fg_heldForAi = false;
      void tile.querySelector(".tile-video").play().catch(() => {});
    }
    updateRemoteHealth();
    return;
  }
  if (testVideoJob && !testVideoJob.tile.isConnected) stopTestVideoAi();
  if (!tile || document.hidden ||
      matchMedia("(max-width: 760px)").matches && document.body.dataset.tab !== "cameras") {
    updateRemoteHealth();
    return;
  }
  const video = tile.querySelector(".tile-video");
  if (tile._fg_analysis) {
    paintTestVideo(tile,video.currentTime);
    tile._fg_watchAnalysis?.();
    updateRemoteHealth();
    return;
  }
  if (testVideoJob) {
    updateRemoteHealth();
    return;
  }

  tile._fg_heldForAi = true;
  video.pause();
  if (!tile._fg_analysisError) void prepareTestVideo(tile,video);
}

async function prepareTestVideo(tile, video) {
  const job = {tile, socket:null, timeout:null};
  testVideoJob = job;
  const source = tile._fg_source;
  videoAnalysisStatus(tile, "Đang chuẩn bị video…");
  updateRemoteHealth();
  try {
    const cached = await readBrowserVideoAnalysis(source.videoId);
    if (testVideoJob !== job) return;
    const result = cached || await analyzeTestVideo(job, videoUrls.get(source.videoId)?.blob);
    if (testVideoJob !== job) return;

    let retrySave = null;
    if (!cached) {
      videoAnalysisStatus(tile, "Đang lưu kết quả…");
      const save = () => saveBrowserVideoAnalysis(source.videoId, result);
      try { await save(); }
      catch (_) {
        retrySave = async () => {
          videoAnalysisStatus(tile, "Đang lưu kết quả…");
          try { await save(); videoAnalysisStatus(tile, ""); }
          catch (_) { videoAnalysisStatus(tile, "Chưa lưu được kết quả.", retrySave, "Thử lưu lại"); }
        };
      }
    }
    if (testVideoJob !== job) return;
    stopTestVideoAi();
    tile._fg_analysis = result;
    tile._fg_heldForAi = false;
    tile._fg_videoCursor = null;
    if (!cached) video.currentTime = 0;
    if (retrySave) videoAnalysisStatus(tile, "Chưa lưu được kết quả.", retrySave, "Thử lưu lại");
    paintTestVideo(tile,video.currentTime);
    updateRemoteHealth();
    if (!document.hidden && tile === selectedTestTile()) {
      video._fg_started = true;
      void video.play().catch(() => updateVideoControls(tile));
    } else video._fg_started = false;
    if (tile !== selectedTestTile()) syncTestVideoAi();
  } catch (error) {
    if (testVideoJob !== job) return;
    stopTestVideoAi();
    tile._fg_analysisError = true;
    videoAnalysisStatus(tile,error.message, () => {
      tile._fg_analysisError = false;
      syncTestVideoAi();
    });
    updateRemoteHealth();
    if (tile !== selectedTestTile()) syncTestVideoAi();
  }
}

function analyzeTestVideo(job, file) {
  if (!file?.size) throw new Error("Không mở được video.");
  if (testVideoJob !== job) throw new Error("Đã dừng phân tích video.");
  const url = new URL("/api/web-video-analysis?file=1",location.href);
  url.searchParams.set("id", job.tile._fg_source.videoId);
  url.searchParams.set("name", job.tile._fg_source.name);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocket(url);
  job.socket = socket;
  const frames = [], falls = [];
  let cursor = 0, acknowledged = 0, width = 0, height = 0, done = false;

  return new Promise((resolve,reject) => {
    const fail = message => {
      if (done) return;
      done = true;
      clearTimeout(job.timeout);
      reject(new Error(message));
      socket.close();
    };
    const deadline = (ms, message) => {
      clearTimeout(job.timeout);
      job.timeout = setTimeout(() => fail(message),ms);
    };
    deadline(12000,"GPU chưa sẵn sàng.");
    const sendChunks = () => {
      while (cursor < file.size && cursor - acknowledged < VIDEO_UPLOAD_WINDOW) {
        const end = Math.min(file.size,cursor + VIDEO_UPLOAD_CHUNK);
        socket.send(file.slice(cursor,end));
        cursor = end;
      }
      if (cursor === file.size) {
        socket.send("video:end");
        videoAnalysisStatus(job.tile,"Đang phân tích video…");
        deadline(45000,"GPU phản hồi quá lâu.");
      } else {
        videoAnalysisStatus(job.tile,`Đang gửi video · ${Math.floor(100*cursor/file.size)}%`);
        deadline(20000,"Gửi video bị gián đoạn.");
      }
    };

    socket.addEventListener("close", () => fail("Mất kết nối GPU."));
    socket.addEventListener("message", ({data}) => {
      if (done || testVideoJob !== job) return;
      const result = JSON.parse(data);
      if (result.type === "gpu") {
        if (result.online && cursor === 0) sendChunks();
        else if (!result.online) fail("GPU chưa sẵn sàng.");
      } else if (result.type === "video-upload" && cursor < file.size && result.loaded > acknowledged) {
        acknowledged = result.loaded;
        sendChunks();
      } else if (result.type === "video-frames") {
        for (const [time,tracks,events] of result.frames) {
          frames.push([time,tracks]);
          if (events.length) falls.push(time);
        }
        width = result.width;
        height = result.height;
        const duration = job.tile.querySelector(".tile-video").duration;
        if (Number.isFinite(duration) && duration > 0) {
          const progress = Math.min(99,Math.floor(100*frames.at(-1)[0]/duration));
          videoAnalysisStatus(job.tile,`Đang phân tích video · ${progress}%`);
        }
        deadline(45000,"GPU phản hồi quá lâu.");
      } else if (result.type === "video-done") {
        if (!frames.length) { fail("Không đọc được video."); return; }
        const duration = job.tile.querySelector(".tile-video").duration;
        if (Number.isFinite(duration) && duration - result.duration > 1) {
          fail("Video chưa được phân tích hết.");
          return;
        }
        done = true;
        clearTimeout(job.timeout);
        resolve({version:1,width,height,frames,falls});
      } else if (result.type === "video-error") {
        fail(({invalid:"Không đọc được video.", too_long:"Video test AI tối đa 10 phút.",
               too_large:"Video test AI hỗ trợ độ phân giải tối đa 4K.",
               processing:"GPU chưa xử lý được video."})[result.reason] || "GPU chưa xử lý được video.");
      }
    });
  });
}

function videoPoseIndex(frames, time) {
  let low = 0, high = frames.length;
  while (low < high) {
    const mid = (low + high) >>> 1;
    if (frames[mid][0] <= time) low = mid+1;
    else high = mid;
  }
  return low-1;
}

function interpolateVideoPose(tracks, nextTracks, ratio) {
  const next = new Map(nextTracks.map(track => [track.id,track]));
  const blend = (a,b) => a + (b-a)*ratio;
  return tracks.map(track => {
    const target = next.get(track.id);
    if (!target || target.fall !== track.fall) return track;
    const box = track.box && target.box ? track.box.map((value,index) => blend(value,target.box[index])) : track.box;
    const points = track.points.map(([x,y,c],index) => {
      const p = target.points[index];
      return p && c >= .35 && p[2] >= .35 ? [blend(x,p[0]),blend(y,p[1]),c] : [x,y,c];
    });
    return {...track,box,points};
  });
}

function paintTestVideo(tile, time) {
  const analysis = tile._fg_analysis;
  if (!webAiEnabled || !analysis) return;
  const index = videoPoseIndex(analysis.frames,time+.003);
  const [at,tracks] = analysis.frames[Math.max(0,index)];
  const next = analysis.frames[index+1];
  const gap = next && next[0] - at;
  const interpolated = gap > 0 && gap <= .15
    ? interpolateVideoPose(tracks,next[1],Math.max(0,Math.min(1,(time-at)/gap))) : tracks;
  drawRemotePose(tile,{ok:true,width:analysis.width,height:analysis.height,tracks:interpolated},false);
}

function bindTestVideoAnalysis(tile,video) {
  let callback = null;
  const frame = (now,metadata) => {
    callback = null;
    if (!webAiEnabled || video.paused || video.seeking || !tile._fg_analysis) return;
    updateAnalysis(metadata.mediaTime);
    watch();
  };
  const watch = () => {
    if (callback === null && webAiEnabled && !video.paused && !video.seeking && tile._fg_analysis &&
        video.requestVideoFrameCallback)
      callback = video.requestVideoFrameCallback(frame);
  };
  const updateAnalysis = time => {
    if (!webAiEnabled || video.seeking || !tile._fg_analysis) return;
    paintTestVideo(tile,time);
    if (video.paused || tile !== selectedTestTile()) {
      tile._fg_videoCursor = time;
      return;
    }
    const previous = tile._fg_videoCursor ?? Math.min(-.01,time);
    tile._fg_videoCursor = time;
    const from = time < previous-.2 ? -.01 : previous;
    if (tile._fg_analysis.falls.some(at => from + .003 < at && at <= time + .003)) {
      const title = tile._fg_source.name;
      testVideoNotices.unshift({camera:title,created_at:new Date().toISOString()});
      testVideoNotices.length = Math.min(60,testVideoNotices.length);
      renderIncidents(currentIncidents);
      logActivity("Video test: phát hiện ngã · " + title);
      playAlertSound();
    }
  };
  video.addEventListener("play",watch);
  video.addEventListener("pause",() => {
    if (callback !== null) video.cancelVideoFrameCallback(callback);
    callback = null;
  });
  video.addEventListener("seeking", () => {
    tile._fg_videoCursor = video.currentTime;
    if (callback !== null) video.cancelVideoFrameCallback(callback);
    callback = null;
  });
  video.addEventListener("seeked", () => {
    tile._fg_videoCursor = video.currentTime;
    paintTestVideo(tile,video.currentTime);
    watch();
  });
  if (!video.requestVideoFrameCallback)
    video.addEventListener("timeupdate",() => updateAnalysis(video.currentTime));
  tile._fg_watchAnalysis = watch;
}
