"use strict";
let fgCsrf = "";
const fgStarted = performance.now();
const fgWait = ms => new Promise(r => setTimeout(r, ms));
async function fgAuth(action, body) {
  const r = await fetch("/api/auth/" + action, {method: action === "session" ? "GET" : "POST", cache:"no-store", signal:AbortSignal.timeout(10000), headers:{"Content-Type":"application/json","X-FG-CSRF":fgCsrf}, ...(body ? {body:JSON.stringify(body)}:{})});
  const data = await r.json().catch(() => ({}));
  if(!r.ok) throw Object.assign(new Error(data.error || "Chưa hoàn tất được thao tác. Hãy thử lại."),{status:r.status});
  if(data.csrf) fgCsrf = data.csrf;
  return data;
}
async function fgEndSplash(minimum = 5000) {
  await fgWait(Math.max(0, minimum - (performance.now()-fgStarted)));
  const el = document.getElementById("splash"); if(!el)return;
  el.style.opacity="0"; await fgWait(350); el.hidden=true;
}
function fgLock() {if(typeof stopTestVideoAi==="function")stopTestVideoAi();if(typeof lockVideoLibrary==="function")lockVideoLibrary();if(typeof stopImouScanner==='function')stopImouScanner();if(typeof cancelRemoteConnect==='function')cancelRemoteConnect();document.body.style.visibility="hidden"; location.replace("/auth");}
async function fgSession() {
  try {return await fgAuth("session");} catch(error) {if(error.status===401)fgLock();throw error;}
}
window.addEventListener("pageshow", async event => {
  if (!event.persisted) return;
  if (!document.body.dataset.tab) { location.reload(); return; }
  try {
    const session = await fgSession();
    if (session.account_id !== videoAccount) { location.reload(); return; }
    document.body.style.visibility = "";
    syncRemoteViews();
  } catch {    }
});
window.addEventListener("pagehide",()=>{if(document.body.dataset.tab)document.body.style.visibility="hidden";});
if(document.body.classList.contains("auth-page")) {
  let mode="login",rawKey="",busy=false;
  const el=id=>document.getElementById(id);
  const status=text=>{el("auth-status").textContent=text;};
  function setMode(next) {mode=next;status("");el("login-form").hidden=next!=="login";el("register-panel").hidden=next!=="register";el("created-panel").hidden=next!=="created";el("switch-mode").hidden=next==="created";el("auth-title").textContent=next==="login"?"Chào mừng trở lại.":next==="register"?"Tài khoản của riêng bạn.":"Access Key của bạn.";el("switch-mode").innerHTML=next==="login"?'Chưa có key? <b>Đăng ký</b>':'Đã có key? <b>Đăng nhập</b>';}
  async function submit(action,body) {if(busy)return;busy=true;status("Đang kết nối…");el("login-btn").disabled=el("create-key").disabled=true;try{const d=await fgAuth(action,body);if(action==="register"){rawKey=d.key;el("created-key").value=rawKey;el("saved-key").checked=false;el("continue-btn").disabled=true;setMode("created");}else{el("access-key").value="";location.replace("/");}}catch(e){status(e.message);}finally{busy=false;el("login-btn").disabled=el("create-key").disabled=false;}}
  el("login-form").addEventListener("submit",e=>{e.preventDefault();submit("login",{key:el("access-key").value.trim()});});
  el("create-key").onclick=()=>submit("register");
  el("switch-mode").onclick=()=>{if(!busy)setMode(mode==="login"?"register":"login");};

  el("copy-key").onclick=async()=>{try{await navigator.clipboard.writeText(rawKey);status("Đã sao chép Access Key.");}catch{status("Hãy chọn và sao chép key ở trên.");}};
  el("saved-key").onchange=()=>{el("continue-btn").disabled=!el("saved-key").checked;};
  el("created-panel").addEventListener("submit", async e => {
    e.preventDefault();
    if (!el("saved-key").checked || busy || !rawKey) return;
    busy = true;
    el("continue-btn").disabled = true;
    try {
      await fgAuth("activate", {saved:true});
      rawKey = "";
      el("created-key").value = "";
      location.replace("/");
    } catch (error) {
      status(error.message);
    } finally {
      busy = false;
      el("continue-btn").disabled = !el("saved-key").checked;
    }
  });
  (async()=>{try{await fgAuth("session");location.replace("/");return;}catch(e){if(e.status!==401)status(e.message);}el("auth-card").hidden=false;await fgEndSplash();})();
}
async function fgInitializeAccount() {
  const account = await fgSession();
  const button=document.getElementById("account-button"), menu=document.getElementById("account-menu");
  document.getElementById("account-key-hint").textContent=account.key_hint;
  const confirmation=document.getElementById("account-confirm"), message=document.getElementById("account-message");
  const close=()=>{menu.hidden=true;confirmation.hidden=true;button.setAttribute("aria-expanded","false");};
  button.onclick=()=>{if(!menu.hidden){close();return;}menu.hidden=false;confirmation.hidden=true;message.textContent="";button.setAttribute("aria-expanded","true");};
  document.addEventListener("click",e=>{if(!menu.contains(e.target)&&!button.contains(e.target))close();});
  document.addEventListener("keydown",e=>{if(e.key==="Escape"&&!menu.hidden){close();button.focus();}});
  async function endSession(action){
    message.textContent="";const controls=[...menu.querySelectorAll("button")];controls.forEach(b=>b.disabled=true);
    try{await fgAuth(action);fgLock();}catch(e){message.textContent=e.message;}finally{controls.forEach(b=>b.disabled=false);}
  }
  document.getElementById("account-logout").onclick=()=>endSession("logout");
  document.getElementById("account-revoke").onclick=()=>{confirmation.hidden=false;message.textContent="";};
  document.getElementById("account-cancel").onclick=()=>{confirmation.hidden=true;};
  document.getElementById("account-confirm-revoke").onclick=()=>endSession("revoke");
  return account;
}
