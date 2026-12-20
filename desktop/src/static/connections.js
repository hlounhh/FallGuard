let connectionTab='lan';
let connectionBusy=false;
let remoteGeneration=0;
let imouLogin=false;
let imouSerial='';
let qrStream=null, qrTimer=null, qrGeneration=0, qrAbort=null;

function connectionResult(message='',error=false) {
  const box=$('connection-result'); box.textContent=message; box.hidden=!message; box.dataset.state=error?'error':'success';
}
function updateCameraConnectButton() {
  const existing=cameraSources.some(camera => camera.host===selectedScanHost);
  $('add-cam-btn').textContent=connectionBusy?'Đang kiểm tra…':existing?'Kiểm tra đăng nhập':'Thêm camera';
  $('add-cam-btn').disabled=connectionBusy || !selectedScanHost;
  const remote = !existing && $('cam-enable-remote').checked;
  $('cam-remote-option').hidden=existing;
  $('cam-serial').hidden=!remote;
  $('camera-existing-note').hidden=!existing;
}
function selectScanHost(host) {
  selectedScanHost=host; connectionResult();
  document.querySelectorAll('.scan-row').forEach(row => row.classList.toggle('selected',row.dataset.host===host));
  $('selected-host-label').textContent=host?`Camera đã chọn: ${host}:554`:'Chưa chọn camera';
  updateCameraConnectButton();
}
async function addSelectedCamera() {
  if (connectionBusy) return;
  const host=selectedScanHost,user='admin',pass=$('cam-pass').value;
  if (!host || !pass) { connectionResult('Chọn camera và nhập mật khẩu / Safety Code.',true); return; }
  const existing=cameraSources.some(camera => camera.host===host);
  connectionBusy=true; connectionResult(); updateCameraConnectButton();
  try {
    const serial=$('cam-enable-remote').checked ? $('cam-serial').value.trim() : "";
    if (!existing && $('cam-enable-remote').checked && !/^[a-z0-9]{8,32}$/i.test(serial)) {
      connectionResult('Nhập đúng S/N trên nhãn camera.',true);
      return;
    }
    const result=await json(existing?'/api/cameras/check':'/api/cameras/add',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(existing?{host,user,pass}:{host,user,pass,serial}),signal:AbortSignal.timeout(existing?30000:135000)});
    if (existing) {
      connectionResult(result.matches_saved?'Đăng nhập thành công. Thông tin trùng với camera đang lưu.':'Đăng nhập thành công. Thông tin này khác với bộ đang lưu.');
      logActivity('Kiểm tra đăng nhập camera: thành công');
    } else {
      connectionBusy=false; closeScanModal(); showToast(result.message||'Đã thêm camera'); logActivity('Đã thêm camera '+host); refresh();
    }
  } catch (error) { connectionResult(error.message,true); }
  finally { connectionBusy=false; updateCameraConnectButton(); }
}
function openScanModal() {
  $('scan-modal').hidden=false;
  $('cam-pass').value=''; $('cam-enable-remote').checked=false;
  $('cam-serial').value='';
  $('scan-results').replaceChildren(); selectedScanHost=null; connectionResult();
  logActivity('Mở kết nối camera'); switchConnectionTab(connectionTab);
}
function closeScanModal() {
  if (connectionBusy) return;
  stopImouScanner();
  $('scan-modal').hidden=true; $('cam-pass').value=''; $('cam-enable-remote').checked=false; $('cam-serial').value='';
  cancelRemoteConnect(); imouLogin=false;imouSerial='';
  connectionResult();
}
function switchConnectionTab(tab) {
  if (connectionBusy) return;
  stopImouScanner();
  if(tab!=='imou') cancelRemoteConnect();
  connectionTab=tab; connectionResult();
  for (const value of ['lan','imou']) {
    $(`connection-${value}`).hidden=value!==tab;
    $(`connection-${value}-tab`).classList.toggle('active',value===tab);
    $(`connection-${value}-tab`).setAttribute('aria-selected',String(value===tab));
  }
  if (tab==='lan') { updateCameraConnectButton(); if (!$('scan-results').childElementCount) startScan(); }
  else renderImouForm();
}
async function startScan() {
  if ($('scan-btn').disabled) return;
  $('scan-btn').disabled=true; $('scan-btn').textContent='Đang quét mạng LAN…';
  $('scan-results').innerHTML='<div class="scan-status">Đang quét các thiết bị RTSP trong mạng cục bộ…</div>';
  selectedScanHost=null; updateCameraConnectButton(); connectionResult(); logActivity('Bắt đầu quét LAN');
  try {
    const hosts=(await json('/api/cameras/scan',{method:'POST',signal:AbortSignal.timeout(15000)})).filter(host=>!cameraSources.some(camera=>camera.host===host));
    $('scan-results').innerHTML=hosts.length?'<div class="field-label">Chọn camera từ danh sách:</div><div class="scan-hosts">'+hosts.map(host => `<div class="scan-row" data-host="${escapeHtml(host)}"><span>${escapeHtml(host)}:554</span><button type="button" aria-label="Chọn ${escapeHtml(host)}">Chọn</button></div>`).join('')+'</div>':'<div class="empty-state">Không tìm thấy camera nào trên mạng LAN</div>';
    selectScanHost(hosts[0] || null); logActivity(`Quét xong: tìm thấy ${hosts.length} thiết bị RTSP`);
  } catch (error) { $('scan-results').innerHTML='<div class="empty-state">Quét thất bại — thử lại</div>'; connectionResult(error.message,true); }
  finally { $('scan-btn').disabled=false; $('scan-btn').textContent='Quét lại mạng LAN'; }
}

function updateImouConnect() {}
function stopImouScanner() {
  qrGeneration++;clearTimeout(qrTimer);qrTimer=null;qrAbort?.abort();qrAbort=null;
  qrStream?.getTracks().forEach(track=>track.stop());qrStream=null;
  const preview=$('qr-preview');if(preview){preview.srcObject=null;preview.hidden=true;}
  $('qr-viewport')?.classList.remove('scanning','starting');
}
function chooseImouQr(capture=false) {
  if(connectionBusy)return;stopImouScanner();const input=$('imou-qr-file');if(!input)return;
  if(capture)input.setAttribute('capture','environment');else input.removeAttribute('capture');input.click();
}
function applyImouIdentity(identity) {
  if(!/^[a-z0-9]{8,32}$/i.test(identity.device_id||''))throw new Error('Chưa đọc được QR camera.');
  imouSerial=identity.device_id;stopImouScanner();imouLogin=true;connectionResult();
}
async function advanceImouIdentity() {
  renderImouForm();
}
async function decodeImouUpload(file) {
  if(connectionBusy)return;
  if(file.size>8*1024*1024){connectionResult('Ảnh tối đa 8 MB.',true);return;}
  const generation=qrGeneration;let decoded=false;connectionBusy=true;connectionResult();
  try {
    const identity=await json('/api/cameras/qr/decode',{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:file,signal:AbortSignal.timeout(10000)});
    if(generation===qrGeneration){applyImouIdentity(identity);decoded=true;}
  }catch(error){if(generation===qrGeneration)connectionResult(error.message,true);}
  finally{connectionBusy=false;}
  if(decoded)await advanceImouIdentity();
}
async function startImouScanner() {
  if(connectionBusy)return;stopImouScanner();connectionResult();
  if(!window.isSecureContext){connectionResult('Mở trang bằng HTTPS để bật camera.',true);return;}
  if(!navigator.mediaDevices?.getUserMedia){connectionResult('Thiết bị không có camera. Tải ảnh lên.',true);return;}
  $('qr-viewport')?.classList.add('starting');
  const generation=qrGeneration;
  try {
    const stream=await navigator.mediaDevices.getUserMedia({video:{facingMode:{ideal:'environment'},width:{ideal:960},height:{ideal:720}},audio:false});
    if(generation!==qrGeneration){stream.getTracks().forEach(track=>track.stop());return;}
    qrStream=stream;$('qr-viewport')?.classList.remove('starting');const video=$('qr-preview');video.hidden=false;video.srcObject=stream;$('qr-viewport').classList.add('scanning');await video.play();
    if(generation!==qrGeneration)return;const canvas=document.createElement('canvas');
    const sample=async()=>{
      if(generation!==qrGeneration)return;
      try {
        if(video.readyState>=2&&video.videoWidth){
          const ratio=Math.min(1,960/video.videoWidth);canvas.width=Math.round(video.videoWidth*ratio);canvas.height=Math.round(video.videoHeight*ratio);canvas.getContext('2d').drawImage(video,0,0,canvas.width,canvas.height);
          const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/jpeg',.85));if(generation!==qrGeneration)return;
          if(blob){const controller=new AbortController();qrAbort=controller;const timeout=setTimeout(()=>controller.abort(),5000);
            try {const identity=await json('/api/cameras/qr/decode',{method:'POST',headers:{'Content-Type':'image/jpeg'},body:blob,signal:controller.signal});if(generation===qrGeneration){applyImouIdentity(identity);await advanceImouIdentity();}}
            catch(error){if(generation===qrGeneration&&!/QR|nhãn|JPG|PNG|ảnh|camera/i.test(error.message)&&error.name!=='AbortError'){stopImouScanner();connectionResult(error.message,true);}}
            finally{clearTimeout(timeout);if(qrAbort===controller)qrAbort=null;}
          }
        }
      }catch(_){if(generation===qrGeneration){stopImouScanner();connectionResult('Chưa đọc được camera.',true);}}
      if(generation===qrGeneration)qrTimer=setTimeout(sample,800);
    };sample();
  }catch(error){if(generation!==qrGeneration)return;stopImouScanner();connectionResult(error.name==='NotAllowedError'?'Cho phép camera hoặc tải ảnh.':error.name==='NotFoundError'?'Không tìm thấy camera. Tải ảnh lên.':'Camera đang bận hoặc chưa mở được.',true);}
}
const imouHeading=title=>'<div class="imou-auth-heading"><img src="/static/fallguard-mark.svg" alt=""><span>FALLGUARD</span>'+(title?'<h3>'+title+'</h3>':'')+'</div>';
function renderImouForm() {
  stopImouScanner();const panel=$('connection-imou');panel.className='qr-screen';
  if(imouLogin){
    panel.innerHTML=imouHeading('')+'<form class="remote-password-form" id="remote-password-form"><div class="remote-password-glass"><input id="remote-password" type="password" placeholder="Mật khẩu thiết bị" aria-label="Mật khẩu thiết bị" autocomplete="current-password" maxlength="256" required><button type="submit" id="remote-connect">Kết nối</button></div></form><button class="imou-text-action" onclick="cancelRemoteConnect();imouLogin=false;imouSerial=\'\';renderImouForm()">Quét lại</button>';
    $('remote-password-form').onsubmit=event=>{event.preventDefault();connectRemoteCamera();};
    $('remote-password').focus();return;
  }
  panel.innerHTML='<div class="qr-viewport" id="qr-viewport"><video id="qr-preview" playsinline muted autoplay hidden></video><button type="button" id="qr-live" class="qr-camera-start" aria-label="Mở camera quét QR" onclick="startImouScanner()"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.2" aria-hidden="true"><rect x="3" y="6" width="18" height="14" rx="4"/><path d="m8 6 2-3h4l2 3"/><circle cx="12" cy="13" r="4"/></svg></button><div class="qr-guides" aria-hidden="true"><i></i><i></i><i></i><i></i><b></b></div></div><button class="imou-glass-action qr-upload" onclick="chooseImouQr()"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="4"/><path d="m3 16 5-5 5 6 4-3 4 4"/><circle cx="16" cy="8" r="1.5"/></svg>Tải ảnh lên</button><input type="file" id="imou-qr-file" accept="image/jpeg,image/png" hidden>';
  $('imou-qr-file').onchange=event=>{const file=event.target.files[0];event.target.value='';if(file)decodeImouUpload(file);};
  if(!$('scan-modal').hidden)startImouScanner();
}
function cancelRemoteConnect() {
  remoteGeneration++;
  connectionBusy=false;
  const password=$('remote-password');if(password)password.value='';
}
async function connectRemoteCamera() {
  if(connectionBusy||!imouSerial)return;
  const input=$('remote-password'),password=input?.value;
  if(!password){input?.focus();return;}
  const generation=++remoteGeneration;
  connectionBusy=true;connectionResult();input.disabled=true;
  const button=$('remote-connect');button.disabled=true;button.innerHTML='<span class="imou-wait" aria-label="Đang kết nối"></span>';
  try {
    const camera=await json('/api/bridge/connect',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({serial:imouSerial,password}),signal:AbortSignal.timeout(120000)});
    if(generation!==remoteGeneration)return;
    pendingSourceSelection=camera.host;input.value='';imouSerial='';imouLogin=false;connectionBusy=false;
    closeScanModal();showToast('Đã kết nối camera');await refresh();
  }catch(error){
    if(generation===remoteGeneration){connectionResult(error.message,true);input.disabled=false;button.disabled=false;button.textContent='Kết nối';input.focus();}
  }finally{if(generation===remoteGeneration)connectionBusy=false;}
}
window.addEventListener('pagehide',stopImouScanner);
document.addEventListener('visibilitychange',()=>{if(document.hidden)stopImouScanner();});
function initConnections() {
  $('scan-results').onclick=event=>{const row=event.target.closest('.scan-row');if(row)selectScanHost(row.dataset.host);};
  $('cam-pass').addEventListener('input',()=>connectionResult());
}
