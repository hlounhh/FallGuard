"use strict";

let qrStream, qrTimer, qrGeneration = 0;
let qrReturnFocus;
let cameraSerial = "", connectingCamera = false;
const serialPattern = /^[a-z0-9]{8,32}$/i;
const serialFields = new Set(["SN","DEVICEID","DEVICE_ID","SERIAL","SERIALNUMBER"]);

function qrSerial(text) {
  if (!text || text.length > 4096) return "";
  const raw = text.trim();
  if (serialPattern.test(raw)) return raw.toUpperCase();
  let fields;
  try { fields = Object.entries(JSON.parse(raw)); }
  catch {
    try { fields = [...new URL(raw).searchParams]; }
    catch {
      fields = raw.replace(/^\{|\}$/g,"").split(/[,;\n&]/).map(part =>
        part.split(/[:=]/, 2).map(value => value.trim().replace(/^["']|["']$/g,"")));
    }
  }
  const serials = new Set(fields.filter(([name,value]) => serialFields.has(name.toUpperCase()) &&
    typeof value === "string" && serialPattern.test(value.trim())).map(([,value]) => value.trim().toUpperCase()));
  return serials.size === 1 ? [...serials][0] : "";
}

function scanFrame(source, width, height, maxSize) {
  const size = Math.min(1, maxSize / Math.max(width,height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(width * size));
  canvas.height = Math.max(1, Math.round(height * size));
  const ctx = canvas.getContext("2d", {willReadFrequently:true});
  ctx.drawImage(source, 0, 0, canvas.width, canvas.height);
  const {data} = ctx.getImageData(0, 0, canvas.width, canvas.height);
  return qrSerial(jsQR(data, canvas.width, canvas.height, {inversionAttempts:"attemptBoth"})?.data);
}

function connectionResult(message = "", error = false) {
  const box = $("connection-result");
  box.textContent = message;
  box.hidden = !message;
  box.dataset.state = error ? "error" : "success";
}

function stopImouScanner() {
  qrGeneration++;
  clearTimeout(qrTimer);
  qrStream?.getTracks().forEach(track => track.stop());
  qrStream = undefined;
  $("qr-preview").srcObject = null;
  $("qr-preview").hidden = true;
  $("qr-viewport").classList.remove("starting","scanning");
}

function acceptCameraQr(serial) {
  stopImouScanner();
  cameraSerial = serial;
  $("connection-imou").hidden = true;
  $("camera-qr-form").hidden = false;
  $("camera-qr-form").elements.password.focus();
  connectionResult();
}

async function startImouScanner() {
  if (qrStream || $("qr-viewport").classList.contains("starting")) return;
  stopImouScanner();
  connectionResult();
  const generation = qrGeneration;
  $("qr-viewport").classList.add("starting");
  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      video:{facingMode:{ideal:"environment"},width:{ideal:960}},audio:false,
    });
    if (qrGeneration !== generation) {
      stream.getTracks().forEach(track => track.stop());
      return;
    }
    qrStream = stream;
    const preview = $("qr-preview");
    preview.srcObject = stream;
    await preview.play();
    if (qrGeneration !== generation) return;
    preview.hidden = false;
    $("qr-viewport").classList.remove("starting");
    $("qr-viewport").classList.add("scanning");
    const scan = () => {
      if (qrGeneration !== generation) return;
      if (preview.readyState >= 2 && preview.videoWidth) {
        const serial = scanFrame(preview, preview.videoWidth, preview.videoHeight, 720);
        if (serial) { acceptCameraQr(serial); return; }
      }
      qrTimer = setTimeout(scan, 500);
    };
    scan();
  } catch {
    if (qrGeneration === generation) {
      stopImouScanner();
      connectionResult("Chưa mở được camera điện thoại. Thử tải ảnh QR lên.", true);
    }
  }
}

async function loadCameraQr(event) {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;
  stopImouScanner();
  const generation = qrGeneration;
  if (!["image/png","image/jpeg"].includes(file.type) || file.size > 8 * 1024 * 1024) {
    connectionResult("Chọn ảnh JPG hoặc PNG tối đa 8 MB.", true);
    return;
  }
  try {
    const image = await createImageBitmap(file);
    try {
      if (generation !== qrGeneration) return;
      const serial = scanFrame(image, image.width, image.height, 1600);
      if (!serial) throw new Error("unreadable");
      acceptCameraQr(serial);
    } finally { image.close(); }
  } catch {
    if (generation === qrGeneration) connectionResult("Chưa đọc được QR. Dùng ảnh rõ của nhãn dưới đáy camera.", true);
  }
}

function resetQrScanner() {
  if (connectingCamera) return;
  cameraSerial = "";
  $("camera-qr-form").hidden = true;
  $("camera-qr-form").reset();
  $("connection-imou").hidden = false;
  void startImouScanner();
}

function openScanModal() {
  qrReturnFocus = document.activeElement;
  $("scan-modal").hidden = false;
  resetQrScanner();
  $("qr-live").focus();
}

function closeScanModal() {
  if ($("scan-modal").hidden || connectingCamera) return;
  stopImouScanner();
  $("scan-modal").hidden = true;
  cameraSerial = "";
  $("camera-qr-form").reset();
  qrReturnFocus?.focus();
}

async function registerWebCamera(event) {
  event.preventDefault();
  if (connectingCamera) return;
  const form = event.currentTarget;
  const serial = cameraSerial;
  if (!serialPattern.test(serial)) {connectionResult("Nhập đúng S/N trên nhãn camera.", true); return;}
  connectingCamera = true;
  const submit = form.querySelector('button[type="submit"]');
  submit.disabled = true;
  connectionResult("Đang kiểm tra camera…");
  try {
    const {camera} = await json("/api/web-cameras", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({serial,password:form.elements.password.value}),
      signal:AbortSignal.timeout(112000),
    });
    pendingSourceSelection = camera.id;
    connectingCamera = false;
    closeScanModal();
    await refreshCameras();
    showToast("Đã kết nối camera từ xa");
  } catch (error) { connectionResult(error.message, true); }
  finally { connectingCamera = false; submit.disabled = false; }
}

$("qr-live").addEventListener("click", startImouScanner);
$("qr-upload").addEventListener("click", () => $("imou-qr-file").click());
$("imou-qr-file").addEventListener("change", loadCameraQr);
$("camera-qr-reset").addEventListener("click", resetQrScanner);
$("camera-qr-form").addEventListener("submit", registerWebCamera);
window.addEventListener("pagehide", stopImouScanner);
document.addEventListener("visibilitychange", () => { if (document.hidden) stopImouScanner(); });
