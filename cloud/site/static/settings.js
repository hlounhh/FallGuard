const DEFAULT_AI_SETTINGS={verify_seconds:1.5,alert_on_lying:false,overlay_skeleton:true,overlay_bbox:true,overlay_confidence:false};
const DEFAULT_UI_SETTINGS={quality:'balanced',alerts:{contacts:[]},storage:{record:true,pre_seconds:5,post_seconds:10,snapshot:true,cleanup_days:14},notifications:{sound:true,notices:true}};
const copySettings=value=>JSON.parse(JSON.stringify(value));
const contactIcon='<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><circle cx="9" cy="7" r="4"/><path d="M2 21v-2a6 6 0 0 1 12 0v2M19 8v6M16 11h6"/></svg>';
let uiPreferences=copySettings(DEFAULT_UI_SETTINGS);
let settingsDraft=copySettings(DEFAULT_UI_SETTINGS);
let initialAiSettings=null;
let aiSettingsReady=false,uiSettingsReady=false,aiSettingsSaving=false,aiSettingsRequest=0,activeSettingsTab='ai';

function normalizedPreferences(value) {
  return {quality:['low','balanced','high'].includes(value?.quality)?value.quality:'balanced',alerts:{contacts:Array.isArray(value?.alerts?.contacts)?value.alerts.contacts:[]},storage:{...DEFAULT_UI_SETTINGS.storage,...value?.storage},notifications:{...DEFAULT_UI_SETTINGS.notifications,...value?.notifications}};
}
async function loadUiPreferences() {
  try {
    uiPreferences=normalizedPreferences(await json('/api/ui-settings',{signal:AbortSignal.timeout(6000)}));
    syncRemoteViews();
  }
  catch (_) {    }
}
function settingsStatus(message='',error=false) {
  const box=$('settings-status'); box.textContent=message; box.hidden=!message; box.dataset.state=error?'error':'info';
  $('ai-settings-status').hidden=true;
}
function syncSettingsControls() {
  for (const name of ['ai','alerts','storage']) {
    const disabled=aiSettingsSaving || !uiSettingsReady || (name==='ai' && !aiSettingsReady);
    document.querySelectorAll(`#pane-${name} input,#pane-${name} button,#pane-${name} select`).forEach(element=>element.disabled=disabled);
  }
  const disabled=aiSettingsSaving || !uiSettingsReady || (activeSettingsTab==='ai' && !aiSettingsReady);
  $('settings-save-btn').disabled=disabled; $('settings-reset-btn').disabled=disabled;
  $('settings-save-label').textContent=aiSettingsSaving?'Đang lưu…':'Lưu cài đặt';
  document.querySelectorAll('#settings-modal .modal-close,#settings-modal .btn-secondary').forEach(button=>button.disabled=aiSettingsSaving);
}
function applyAiSettingsForm(settings) {
  $('verify-time-slider').value=settings.verify_seconds;
  $('alert-on-lying').checked=settings.alert_on_lying===true;
  $('overlay-skeleton').checked=settings.overlay_skeleton;
  $('overlay-bbox').checked=settings.overlay_bbox;
  $('overlay-conf').checked=settings.overlay_confidence;
  updateVerifyTime(settings.verify_seconds);
}
function readAiSettingsForm() {
  return {verify_seconds:Number($('verify-time-slider').value),alert_on_lying:$('alert-on-lying').checked,overlay_skeleton:$('overlay-skeleton').checked,overlay_bbox:$('overlay-bbox').checked,overlay_confidence:$('overlay-conf').checked};
}
function qualityProfile() {
  return {low:{width:480,fps:30},balanced:{width:640,fps:30},high:{width:960,fps:30}}[uiPreferences.quality] || {width:640,fps:30};
}
function syncQualityButtons() {
  document.querySelectorAll('[data-quality]').forEach(button=>{
    const active=button.dataset.quality===settingsDraft.quality;
    button.classList.toggle('active',active);button.setAttribute('aria-pressed',String(active));
  });
}
function chooseQuality(value) {
  if (!uiSettingsReady || aiSettingsSaving || !['low','balanced','high'].includes(value)) return;
  settingsDraft.quality=value;syncQualityButtons();
}
function applyLocalSettingsForm() {
  const {notifications}=settingsDraft;
  $('notification-sound').checked=notifications.sound; $('notification-notices').checked=notifications.notices;
  syncQualityButtons(); renderContacts();
}
function readLocalSettingsForm() {
  return {quality:settingsDraft.quality,alerts:{contacts:copySettings(settingsDraft.alerts.contacts)},storage:copySettings(settingsDraft.storage),notifications:{sound:$('notification-sound').checked,notices:$('notification-notices').checked}};
}
async function openSettingsModal() {
  if (aiSettingsSaving) return;
  $('settings-modal').hidden=false; switchSettingsTab('ai'); logActivity('Mở cài đặt hệ thống');
  const request=++aiSettingsRequest;
  aiSettingsReady=false; uiSettingsReady=false; initialAiSettings=null;
  settingsStatus('Đang tải cài đặt…'); syncSettingsControls();
  const [ai,local]=await Promise.allSettled([json('/api/ai-settings',{signal:AbortSignal.timeout(6000)}),json('/api/ui-settings',{signal:AbortSignal.timeout(6000)})]);
  if (request!==aiSettingsRequest || $('settings-modal').hidden) return;
  if (local.status==='fulfilled') {
    uiPreferences=normalizedPreferences(local.value); settingsDraft=copySettings(uiPreferences); applyLocalSettingsForm(); uiSettingsReady=true;
  }
  if (ai.status==='fulfilled') { initialAiSettings=copySettings(ai.value.settings); applyAiSettingsForm(initialAiSettings); aiSettingsReady=true; }
  settingsStatus(local.status==='rejected'?'Không tải được cài đặt chung. Hãy thử lại.':ai.status==='rejected'?'Không tải được cấu hình AI. Các bảng cài đặt khác vẫn có thể sử dụng.':'',local.status==='rejected' || ai.status==='rejected');
  syncSettingsControls();
}
function closeSettingsModal(force=false) {
  if (aiSettingsSaving && !force) return;
  closeZaloLink(); ++aiSettingsRequest; $('settings-modal').hidden=true; uiSettingsReady=false; aiSettingsReady=false;
  document.querySelectorAll('.custom-select.open').forEach(select=>select.classList.remove('open'));
}
function switchSettingsTab(name) {
  activeSettingsTab=name;
  document.querySelectorAll('.settings-tab-btn').forEach(button=>{button.classList.toggle('active',button.dataset.tab===name);button.setAttribute('aria-selected',String(button.dataset.tab===name));});
  document.querySelectorAll('.settings-pane').forEach(pane=>pane.classList.toggle('active',pane.id===`pane-${name}`));
  syncSettingsControls();
  $('settings-save-btn').hidden=name==='links'; $('settings-reset-btn').hidden=name==='links';
  if(name==='links')loadZaloSummary();
}
function updateVerifyTime(value) {
  const seconds=Number(value); $('verify-time-display').textContent=seconds===0?'Báo ngay':`${seconds.toFixed(1)} giây`;
  $('verify-time-slider').style.setProperty('--progress',`${seconds/2.5*100}%`);
  document.querySelectorAll('[data-verify]').forEach(button=>button.classList.toggle('active',Number(button.dataset.verify)===seconds));
}
function setVerifyPreset(value) { if (aiSettingsReady && !aiSettingsSaving) { $('verify-time-slider').value=value; updateVerifyTime(value); } }
function renderContacts() {
  const contacts=settingsDraft.alerts.contacts;
  $('contact-list').innerHTML=contacts.length?contacts.map((contact,index)=>`<div class="contact-card"><div class="contact-avatar" aria-hidden="true">${contactIcon}</div><div class="contact-details"><div class="contact-name">${escapeHtml(contact.name)}</div><div class="contact-sub">${escapeHtml(contact.phone)}</div></div><button type="button" class="btn-icon-danger" data-contact="${index}" aria-label="Xóa liên hệ ${escapeHtml(contact.name)}">×</button></div>`).join(''):`<div class="contact-empty">${contactIcon}<span>Chưa có liên hệ khẩn cấp nào</span></div>`;
}
function addContact() {
  if (!uiSettingsReady || aiSettingsSaving) return;
  const name=$('new-contact-name').value.trim(),phone=$('new-contact-phone').value.trim();
  if (!name || !phone) { settingsStatus('Nhập họ tên và số điện thoại để thêm liên hệ.',true); return; }
  settingsDraft.alerts.contacts.push({name,phone}); renderContacts();
  $('new-contact-name').value=''; $('new-contact-phone').value=''; settingsStatus();
}
function resetDefaultSettings() {
  if (aiSettingsSaving || !uiSettingsReady) return;
  if (activeSettingsTab==='ai') { if (!aiSettingsReady) return; applyAiSettingsForm(DEFAULT_AI_SETTINGS); }
  else {
    settingsDraft=readLocalSettingsForm();
    if (activeSettingsTab==='alerts') { settingsDraft.alerts=copySettings(DEFAULT_UI_SETTINGS.alerts); settingsDraft.notifications=copySettings(DEFAULT_UI_SETTINGS.notifications); }
    else settingsDraft.quality=DEFAULT_UI_SETTINGS.quality;
    applyLocalSettingsForm();
  }
  settingsStatus('Đã đưa về mặc định. Bấm Lưu cài đặt để áp dụng.');
}
async function saveSettingsUI() {
  if (aiSettingsSaving || !uiSettingsReady || (activeSettingsTab==='ai' && !aiSettingsReady)) return;
  const local=readLocalSettingsForm();
  aiSettingsSaving=true; settingsStatus(); syncSettingsControls(); let localSaved=false;
  try {
    const savedLocal=await json('/api/ui-settings',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(local),signal:AbortSignal.timeout(8000)});
    uiPreferences=normalizedPreferences(savedLocal); localSaved=true;
    syncRemoteViews();
    if (!uiPreferences.notifications.notices) $('toast').style.opacity='0';
    const ai=aiSettingsReady?readAiSettingsForm():null;
    const changed=ai && JSON.stringify(ai)!==JSON.stringify(initialAiSettings);
    if (changed) await json('/api/ai-settings',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(ai),signal:AbortSignal.timeout(8000)});
    closeSettingsModal(true);
    const message=changed?'Đã lưu cấu hình AI cho web':'Đã lưu cài đặt';
    logActivity(message); showToast(message);
  } catch (error) { settingsStatus((localSaved?'Đã lưu cài đặt chung; cấu hình AI chưa được xác nhận. ':'Chưa lưu được cài đặt. ')+error.message,true); }
  finally { aiSettingsSaving=false; syncSettingsControls(); }
}
function bytesLabel(value) {
  value=Number(value)||0; if (value<1024) return value+' B';
  const units=['KB','MB','GB','TB']; let index=-1;
  do {value/=1024;index++;} while (value>=1024 && index<units.length-1);
  return value.toFixed(1)+' '+units[index];
}
function initCustomSelects() {
  document.querySelectorAll('.custom-select').forEach(select=>{
    const trigger=select.querySelector('.custom-select-trigger');
    trigger.onclick=event=>{
      event.stopPropagation(); const open=!select.classList.contains('open');
      document.querySelectorAll('.custom-select.open').forEach(other=>{other.classList.remove('open');other.querySelector('button')?.setAttribute('aria-expanded','false');});
      select.classList.toggle('open',open);trigger.setAttribute('aria-expanded',String(open));
      if (open) { const bounds=select.closest('.settings-content').getBoundingClientRect();const rect=trigger.getBoundingClientRect();select.classList.toggle('open-up',rect.bottom+select.querySelector('.custom-select-dropdown').scrollHeight>bounds.bottom); }
    };
    select.querySelectorAll('.custom-select-option').forEach(option=>option.onclick=event=>{event.stopPropagation();setCustomSelectValue(select.id,option.dataset.value);select.classList.remove('open');trigger.setAttribute('aria-expanded','false');});
  });
  document.addEventListener('click',()=>document.querySelectorAll('.custom-select.open').forEach(select=>{select.classList.remove('open');select.querySelector('button')?.setAttribute('aria-expanded','false');}));
  $('contact-list').onclick=event=>{const button=event.target.closest('[data-contact]');if (button && uiSettingsReady && !aiSettingsSaving) {settingsDraft.alerts.contacts.splice(Number(button.dataset.contact),1);renderContacts();}};
  for (const id of ['new-contact-name','new-contact-phone']) $(id).addEventListener('keydown',event=>{if(event.key==='Enter') {event.preventDefault();addContact();}});
}
function setCustomSelectValue(id,value) {
  const select=$(id),option=[...select.querySelectorAll('.custom-select-option')].find(option=>option.dataset.value===String(value));
  if (!option) return;
  select.dataset.value=String(value);select.querySelector('input').value=String(value);
  select.querySelector('.custom-select-label').textContent=option.querySelector('span')?.textContent || option.textContent.trim();
  select.querySelectorAll('.custom-select-option').forEach(row=>{const selected=row===option;row.classList.toggle('selected',selected);row.setAttribute('aria-selected',String(selected));});
}

let zaloRequest=0,zaloTimer=null,zaloPair=null,zaloReturnFocus=null,zaloRecipients=[];
async function loadZaloSummary() {
  try { const value=await json('/api/integrations/zalo/links',{signal:AbortSignal.timeout(15000)}); $('zalo-link-summary').textContent=value.recipients.length?`Đã liên kết · ${value.recipients.length} tài khoản`:'Liên kết tài khoản'; }
  catch { $('zalo-link-summary').textContent='Chưa kết nối được'; }
}
function closeZaloLink() {
  ++zaloRequest;clearTimeout(zaloTimer);zaloTimer=null;zaloPair=null;
  $('zalo-link-modal').hidden=true;zaloReturnFocus?.focus();
}
async function zaloCall(action,body={}) {return json('/api/integrations/zalo/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:AbortSignal.timeout(25000)});}
function qrSvg(matrix) {
  if(!Array.isArray(matrix) || !matrix.length || matrix.length>177 || !matrix.every(row=>typeof row==='string'&&row.length===matrix.length&&/^[01]+$/.test(row)))throw new Error('QR không hợp lệ.');
  const n=matrix.length+8,path=matrix.map((row,y)=>[...row].map((v,x)=>v==='1'?`M${x+4} ${y+4}h1v1h-1z`:'').join('')).join('');
  return `<svg viewBox="0 0 ${n} ${n}" role="img" aria-label="QR liên kết Zalo" shape-rendering="crispEdges"><rect width="${n}" height="${n}" fill="white"/><path d="${path}" fill="black"/></svg>`;
}
function renderZalo(value) {
  const recipients=value.recipients||[];
  zaloRecipients=recipients;
  const rows=recipients.map(r=>`<div class="linked-recipient"><strong>${escapeHtml(r.name)}</strong><button type="button" class="btn-secondary" data-unlink="${escapeHtml(r.id)}">Hủy liên kết</button></div>`).join('');
  let body=rows;
  const actions=[];
  if(recipients.length)actions.push('<button type="button" class="btn-secondary zalo-test">Gửi tin thử</button>');
  if(zaloPair && value.state!=='linked') {
    body+=`<div class="zalo-qr">${qrSvg(zaloPair.qr_matrix)}</div>`;
    if(value.state==='expired')actions.push('<button type="button" class="btn-secondary zalo-new">Tạo QR mới</button>');
    else actions.push(`<a class="btn-secondary zalo-open" href="/link/zalo#${encodeURIComponent(zaloPair.code)}" target="_blank" rel="noopener noreferrer">Mở Zalo</a>`);
  } else actions.push('<button type="button" class="btn-secondary zalo-new">'+(recipients.length?'Liên kết thêm':'Hiện QR')+'</button>');
  if(actions.length)body+=`<div class="zalo-actions">${actions.join('')}</div>`;
  $('zalo-link-body').innerHTML=body;
  $('zalo-link-body').querySelectorAll('[data-unlink]').forEach(button=>button.onclick=()=>zaloAction('unlink',{id:button.dataset.unlink}));
  $('zalo-link-body').querySelector('.zalo-new')?.addEventListener('click',newZaloPair);
  $('zalo-link-body').querySelector('.zalo-test')?.addEventListener('click',()=>zaloAction('test'));
}
async function openZaloLink() {
  closeZaloLink();zaloReturnFocus=document.activeElement;const request=++zaloRequest;
  $('zalo-link-modal').hidden=false;$('zalo-link-body').innerHTML='<div class="zalo-loading" aria-label="Đang tạo QR"><span class="link-spinner"></span></div>';$('zalo-link-status').textContent='';
  document.querySelector('#zalo-link-modal .modal-close').focus();
  try {
    const links=await json('/api/integrations/zalo/links',{signal:AbortSignal.timeout(10000)});
    if(request!==zaloRequest)return;
    renderZalo(links);
    if(!links.recipients.length)await newZaloPair();
  } catch(error) {
    if(request===zaloRequest){renderZalo({recipients:[]});$('zalo-link-status').textContent=error.message;}
  }
}
async function newZaloPair() {
  const request=zaloRequest;clearTimeout(zaloTimer);$('zalo-link-status').textContent='Đang tạo QR…';
  try { const pair=await zaloCall('pair');if(request!==zaloRequest)return;zaloPair=pair;renderZalo({state:'pending',recipients:zaloRecipients});$('zalo-link-status').textContent='Chờ xác nhận';zaloTimer=setTimeout(()=>pollZalo(request),3000); }
  catch(error){if(request===zaloRequest){zaloPair=null;renderZalo({recipients:zaloRecipients});$('zalo-link-status').textContent=error.message;}}
}
async function pollZalo(request) {
  if(request!==zaloRequest || !zaloPair)return;
  try {const value=await json('/api/integrations/zalo/pair?code='+encodeURIComponent(zaloPair.code),{signal:AbortSignal.timeout(15000)});if(request!==zaloRequest)return;
    renderZalo(value);if(value.state==='linked'){$('zalo-link-status').textContent='Đã liên kết Zalo';loadZaloSummary();return;}
    if(value.state==='expired'){$('zalo-link-status').textContent='Tạo QR mới để tiếp tục.';return;}
  }catch(error){if(request!==zaloRequest)return;$('zalo-link-status').textContent='Kết nối gián đoạn. Đang thử lại…';}
  zaloTimer=setTimeout(()=>pollZalo(request),3000);
}
async function zaloAction(action,body={}) {
  const request=zaloRequest;const buttons=[...$('zalo-link-body').querySelectorAll('button')];buttons.forEach(b=>b.disabled=true);
  try {const result=await zaloCall(action,body);if(request!==zaloRequest)return;
    if(action==='test')$('zalo-link-status').textContent=result.failed?'Có tin chưa gửi được. Kiểm tra hạn mức hoặc thử lại sau.':!result.sent?'Chưa có tài khoản nhận tin.':result.photo_failed?'Đã gửi tin thử; ảnh chưa gửi được.':result.photo_sent?'Đã gửi tin thử kèm ảnh.':'Đã gửi tin thử; chưa có ảnh camera trực tiếp.';
    else {++zaloRequest;zaloPair=null;clearTimeout(zaloTimer);renderZalo(result);loadZaloSummary();$('zalo-link-status').textContent='Đã hủy liên kết.';}
  }catch(error){if(request===zaloRequest)$('zalo-link-status').textContent=error.message;}
  finally{if(request===zaloRequest)buttons.forEach(b=>b.disabled=false);}
}
document.addEventListener('keydown',event=>{
  if($('zalo-link-modal').hidden)return;
  if(event.key==='Escape'){event.stopImmediatePropagation();event.preventDefault();closeZaloLink();return;}
  if(event.key==='Tab'){const controls=[...$('zalo-link-modal').querySelectorAll('button:not(:disabled),a[href]')];const first=controls[0],last=controls.at(-1);if(event.shiftKey&&document.activeElement===first){event.preventDefault();last?.focus();}else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first?.focus();}}
},true);
