"use strict";

const MAX_VIDEO_SIZE = 50 * 1024 * 1024;
const MAX_LIBRARY_SIZE = 150 * 1024 * 1024;
const videoUrls = new Map();
let videoAccount = "", videoStorePromise, videoKeyPromise;

function videoStore() {
  if (!videoStorePromise) videoStorePromise = new Promise((resolve, reject) => {
    const request = indexedDB.open("FallGuardWebVideos", 2);
    request.onupgradeneeded = ({oldVersion}) => {
      if (oldVersion < 1) {
        const items = request.result.createObjectStore("videos", {keyPath:["account", "id"]});
        items.createIndex("account", "account");
      }
      request.result.createObjectStore("analysis", {keyPath:["account", "id"]});
    };
    request.onsuccess = () => {
      const db = request.result;
      db.onversionchange = () => { db.close(); videoStorePromise = undefined; };
      resolve(db);
    };
    request.onblocked = () => {
      videoStorePromise = undefined;
      reject(new Error("Đóng các tab FallGuard cũ rồi tải lại trang."));
    };
    request.onerror = () => reject(new Error("Không mở được thư viện trên trình duyệt."));
  });
  return videoStorePromise;
}

function browserVideoKey() {
  if (!videoKeyPromise) videoKeyPromise = json("/api/web-video-key", {method:"POST", signal:AbortSignal.timeout(10000)})
    .then(({key}) => crypto.subtle.importKey("raw", Uint8Array.from(atob(key), c => c.charCodeAt(0)), "AES-GCM", false, ["encrypt", "decrypt"]))
    .catch(error => { videoKeyPromise = undefined; throw error; });
  return videoKeyPromise;
}

async function videoOperation(mode, operation, storeName = "videos") {
  const db = await videoStore();
  return new Promise((resolve, reject) => {
    const transaction = db.transaction(storeName, mode);
    const request = operation(transaction.objectStore(storeName));
    transaction.oncomplete = () => resolve(request.result);
    transaction.onabort = () => reject(new Error("Không lưu được video. Hãy thử giải phóng dung lượng trình duyệt."));
  });
}

const listEncryptedVideos = () => videoOperation("readonly", store => store.index("account").getAll(videoAccount));
const findEncryptedVideo = id => videoOperation("readonly", store => store.get([videoAccount, id]));
const videoContext = (id, part) => new TextEncoder().encode(`${videoAccount}:${id}:${part}`);

async function encryptVideoPart(buffer, id, part) {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const data = await crypto.subtle.encrypt({name:"AES-GCM", iv, additionalData:videoContext(id, part)}, await browserVideoKey(), buffer);
  return {iv, data};
}

async function decryptVideoPart(value, id, part) {
  return crypto.subtle.decrypt({name:"AES-GCM", iv:value.iv, additionalData:videoContext(id, part)}, await browserVideoKey(), value.data);
}

const readVideoInfo = async row => JSON.parse(new TextDecoder().decode(await decryptVideoPart(row.info, row.id, "info")));

async function videoHash(buffer) {
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", buffer));
  return Array.from(hash, byte => byte.toString(16).padStart(2,"0")).join("");
}

async function listBrowserVideos() {
  const items = (await listEncryptedVideos()).sort((a,b) => b.created - a.created);
  for (const [id, {url}] of videoUrls) {
    if (!items.some(row => row.id === id)) {
      URL.revokeObjectURL(url);
      videoUrls.delete(id);
    }
  }
  const result = [];
  for (const row of items) {
    const info = await readVideoInfo(row);
    if (!videoUrls.has(row.id)) {
      const content = await decryptVideoPart(row.media, row.id, "media");
      const blob = new Blob([content], {type:info.type});
      videoUrls.set(row.id, {url:URL.createObjectURL(blob),blob});
    }
    result.push({id:row.id, title:info.title, filename:info.filename, status:"ready", url:videoUrls.get(row.id).url});
  }
  return result;
}

async function saveBrowserVideo(file) {
  if (!["video/mp4","video/webm","video/quicktime","video/ogg"].includes(file.type) ||
      !document.createElement("video").canPlayType(file.type))
    throw new Error("Chọn video MP4 hoặc WebM mà trình duyệt có thể phát.");
  if (!file.size || file.size > MAX_VIDEO_SIZE) throw new Error("Video tối đa 50 MB.");
  const account = videoAccount;
  await browserVideoKey();
  const content = await file.arrayBuffer();
  const sha256 = await videoHash(content);
  for (const row of await listEncryptedVideos()) {
    if (row.size !== file.size) continue;
    const existing = await readVideoInfo(row);
    const hash = existing.sha256 ?? await videoHash(await decryptVideoPart(row.media, row.id, "media"));
    if (sha256 === hash) return {id:row.id, reused:true};
  }
  const id = crypto.randomUUID(), filename = file.name.slice(0, 180);
  const title = filename.replace(/\.[^.]+$/, "").slice(0, 120) || "Video test";
  const [info, media] = await Promise.all([
    encryptVideoPart(new TextEncoder().encode(JSON.stringify({title, filename, type:file.type, sha256})), id, "info"),
    encryptVideoPart(content, id, "media"),
  ]);
  const db = await videoStore();
  if (!account || account !== videoAccount) throw new Error("Phiên đăng nhập đã thay đổi.");
  const saved = await new Promise((resolve, reject) => {
    const tx = db.transaction("videos", "readwrite");
    const store = tx.objectStore("videos");
    const request = store.index("account").getAll(account);
    let hasCapacity = false;
    request.onsuccess = () => {
      const rows = request.result;
      hasCapacity = rows.length < 20 && rows.reduce((total, row) => total + row.size, file.size) <= MAX_LIBRARY_SIZE;
      if (hasCapacity) store.add({account, id, size:file.size, created:Date.now(), info, media});
    };
    tx.oncomplete = () => resolve(hasCapacity);
    tx.onabort = () => reject(new Error("Không lưu được video vào trình duyệt."));
  });
  if (!saved) throw new Error("Thư viện đã đạt 20 video hoặc 150 MB.");
  return {id};
}

async function renameBrowserVideo(id, title) {
  const row = await findEncryptedVideo(id);
  if (!row) throw new Error("Video đã được xóa.");
  const info = await readVideoInfo(row);
  const updated = await encryptVideoPart(new TextEncoder().encode(JSON.stringify({...info, title:title.slice(0,120)})), id, "info");
  const db = await videoStore();
  await new Promise((resolve, reject) => {
    const tx = db.transaction("videos", "readwrite");
    const store = tx.objectStore("videos");
    const check = store.get([videoAccount, id]);
    let found = false;
    check.onsuccess = () => {
      if (!check.result) return;
      found = true;
      store.put({...check.result, info:updated});
    };
    tx.oncomplete = () => found ? resolve() : reject(new Error("Video đã được xóa."));
    tx.onabort = () => reject(new Error("Không lưu được tên video."));
  });
}

async function readBrowserVideoAnalysis(id) {
  const account = videoAccount;
  const row = await videoOperation("readonly", store => store.get([account,id]), "analysis");
  if (!row || account !== videoAccount) return null;
  const data = await decryptVideoPart(row.data,id,"analysis");
  const result = JSON.parse(new TextDecoder().decode(data));
  return result.version === 1 && result.frames?.length && Array.isArray(result.falls) ? result : null;
}

async function saveBrowserVideoAnalysis(id, result) {
  const account = videoAccount;
  const data = await encryptVideoPart(new TextEncoder().encode(JSON.stringify(result)),id,"analysis");
  const db = await videoStore();
  if (!account || account !== videoAccount) throw new Error("Phiên đăng nhập đã thay đổi.");
  await new Promise((resolve,reject) => {
    const tx = db.transaction(["videos","analysis"],"readwrite");
    const check = tx.objectStore("videos").getKey([account,id]);
    let found = false;
    check.onsuccess = () => {
      found = check.result !== undefined;
      if (found) tx.objectStore("analysis").put({account,id,data});
    };
    tx.oncomplete = () => found ? resolve() : reject(new Error("Video đã được xóa."));
    tx.onabort = () => reject(new Error("Không lưu được kết quả video."));
  });
}

async function deleteBrowserVideo(id) {
  const account = videoAccount;
  const db = await videoStore();
  await new Promise((resolve,reject) => {
    const tx = db.transaction(["videos","analysis"],"readwrite");
    tx.objectStore("videos").delete([account,id]);
    tx.objectStore("analysis").delete([account,id]);
    tx.oncomplete = resolve;
    tx.onabort = () => reject(new Error("Không xóa được video."));
  });
}

function lockVideoLibrary() {
  for (const {url} of videoUrls.values()) URL.revokeObjectURL(url);
  videoUrls.clear();
  videoKeyPromise = undefined;
  videoAccount = "";
}
