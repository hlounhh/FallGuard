use crate::{identity::AccountState as State, App};
use axum::{http::StatusCode, response::{IntoResponse, Response}, routing::{get, post}, Json, Router};
use futures::{SinkExt, StreamExt};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{collections::HashMap, path::Path, sync::{Arc, Mutex}, time::{Duration, Instant}};
use tokio::{io::{AsyncReadExt, AsyncWriteExt}, net::{TcpListener, TcpStream}, sync::watch};
use tokio_tungstenite::{connect_async_tls_with_config, tungstenite::{client::IntoClientRequest, Message}, Connector};

const CERTIFICATE: &[u8] = include_bytes!("../../bridge/bridge-ca.pem");
#[derive(Clone, Serialize, Deserialize)]
pub struct Camera { pub id: String, pub name: String, pub serial: String }
impl Camera { pub fn host(&self) -> String { format!("bridge-{}", self.id) } }
#[derive(Deserialize)]
struct Connection { username: String, password: String, path: String, #[serde(default)] protocol: Option<String> }
fn local_url(port:u16, info:&Connection)->Result<String,String> {
    if !info.path.starts_with('/') {return Err(message("").into());}
    let protocol = if info.protocol.as_deref() == Some("http") { "http" } else { "rtsp" };
    let mut url=reqwest::Url::parse(&format!("{protocol}://127.0.0.1:{port}{}",info.path)).map_err(|_|message("").to_owned())?;
    if protocol == "rtsp" {
        url.set_username(&info.username).map_err(|_|message("").to_owned())?;
        url.set_password(Some(&info.password)).map_err(|_|message("").to_owned())?;
    }
    Ok(url.to_string())
}
struct Adapter { port: u16, stop: watch::Sender<bool> }
pub struct Service {
    base: String,
    client: reqwest::Client,
    tls: Arc<rustls::ClientConfig>,
    session: Mutex<String>,
    catalogue: tokio::sync::Mutex<(String, Option<Instant>, Vec<Camera>)>,
    adapters: tokio::sync::Mutex<HashMap<String, Adapter>>,
    pub(crate) settings_sync: tokio::sync::Mutex<Option<Instant>>,
    pub(crate) cameras_sync: tokio::sync::Mutex<Option<Instant>>,
    pub(crate) incidents_sync: tokio::sync::Mutex<Option<Instant>>,
}
pub fn is_remote(host: &str) -> bool { host.starts_with("bridge-") }
fn id(host: &str) -> Result<String, String> {
    let id = host.strip_prefix("bridge-").ok_or("Không tìm thấy camera.")?;
    uuid::Uuid::parse_str(id).map_err(|_| "Không tìm thấy camera.")?;
    Ok(id.to_owned())
}
pub fn message(code: &str) -> &'static str {
    match code {
        "device_password_rejected" => "Mật khẩu thiết bị chưa đúng.",
        "p2p_unavailable" | "transport_unavailable" => "Chưa kết nối được camera. Thử lại sau.",
        "camera_not_found" => "Không tìm thấy camera.",
        "too_many_attempts" => "Bạn thử quá nhiều lần. Đợi một chút nhé.",
        "bridge_at_capacity" => "Kết nối đang bận. Thử lại sau.",
        "invalid_camera" => "Thông tin camera chưa hợp lệ.",
        "unauthorized" => "Phiên đăng nhập đã hết hạn.",
        _ => "Chưa kết nối được dịch vụ camera.",
    }
}
impl Service {
    pub fn new(root: &Path) -> Arc<Self> {
        let env = std::fs::read_to_string(root.join(".env")).unwrap_or_default();
        let base = crate::read_env_value(&env, "FG_BRIDGE_URL").unwrap_or_else(|| "https://127.0.0.1:18206".into());
        let parsed = reqwest::Url::parse(&base).expect("Valid bridge URL");
        assert!(parsed.scheme() == "https" && parsed.username().is_empty() && parsed.password().is_none(), "Bridge requires HTTPS");
        let certificate = reqwest::Certificate::from_pem(CERTIFICATE).expect("Bridge certificate");
        let client = reqwest::Client::builder().add_root_certificate(certificate)
            .redirect(reqwest::redirect::Policy::none()).connect_timeout(Duration::from_secs(10))
            .timeout(Duration::from_secs(115)).build().expect("Bridge client");
        let mut roots = rustls::RootCertStore::empty();
        let pem = String::from_utf8_lossy(CERTIFICATE);
        let b64: String = pem.lines().filter(|s| !s.starts_with("---")).collect();
        use base64::Engine;
        let der = base64::engine::general_purpose::STANDARD.decode(b64).expect("Bridge DER");
        roots.add(rustls::pki_types::CertificateDer::from(der)).expect("Bridge root");
        let tls = rustls::ClientConfig::builder_with_provider(Arc::new(rustls::crypto::ring::default_provider()))
            .with_safe_default_protocol_versions().expect("TLS versions").with_root_certificates(roots).with_no_client_auth();
        Arc::new(Self { base:base.trim_end_matches('/').into(), client, tls:Arc::new(tls), session:Mutex::new(String::new()),
            catalogue:tokio::sync::Mutex::new((String::new(), None, vec![])), adapters:Default::default(), settings_sync:Default::default(), cameras_sync:Default::default(), incidents_sync:Default::default() })
    }
    pub fn set_session(&self, session: &str) { *self.session.lock().unwrap() = session.to_owned(); }
    fn token(&self) -> String { self.session.lock().unwrap().clone() }
    pub(crate) async fn stop_background(&self) -> Result<(), ()> {
        let token = self.token();
        if token.is_empty() { return Ok(()); }
        self.client.post("https://fallguard.hlounh.workers.dev/api/shared-monitor")
            .bearer_auth(token).json(&json!({"enabled":false}))
            .timeout(Duration::from_secs(6)).send().await
            .and_then(|r| r.error_for_status()).map(|_| ()).map_err(|_| ())
    }
    pub(crate) async fn shared_settings(&self, kind: &str, value: Option<&Value>) -> Result<Option<Value>, ()> {
        let token = self.token();
        if token.is_empty() { return Ok(None); }
        let endpoint = format!("https://fallguard.hlounh.workers.dev/api/shared-settings/{kind}");
        let request = if let Some(value) = value { self.client.put(endpoint).json(value) } else { self.client.get(endpoint) };
        let response = request.bearer_auth(token).timeout(Duration::from_secs(6)).send().await.map_err(|_| ())?;
        if !response.status().is_success() { return Err(()); }
        if response.headers().get("X-FG-Settings-Saved").is_none_or(|value| value != "1") { return Ok(None); }
        response.json().await.map(Some).map_err(|_| ())
    }
    pub(crate) async fn shared_cameras(&self, value: Option<&Value>) -> Result<(bool, Option<Value>), ()> {
        let token = self.token();
        if token.is_empty() { return Err(()); }
        let endpoint = "https://fallguard.hlounh.workers.dev/api/shared-cameras";
        let request = if let Some(value) = value { self.client.put(endpoint).json(value) } else { self.client.get(endpoint) };
        let response = request.bearer_auth(token).timeout(Duration::from_secs(8)).send().await.map_err(|_| ())?;
        if !response.status().is_success() { return Err(()); }
        let saved = response.headers().get("X-FG-Cameras-Saved").is_some_and(|value| value == "1");
        if !saved && value.is_none() { return Ok((false, None)); }
        response.json().await.map(|v| (saved, Some(v))).map_err(|_| ())
    }
    pub(crate) async fn shared_incidents(&self, value: Option<&Value>) -> Result<Option<Value>, ()> {
        let token = self.token();
        if token.is_empty() { return Err(()); }
        let endpoint = "https://fallguard.hlounh.workers.dev/api/shared-incidents";
        let request = if let Some(value) = value { self.client.post(endpoint).json(value) } else { self.client.get(endpoint) };
        let response = request.bearer_auth(token).timeout(Duration::from_secs(8)).send().await.map_err(|_| ())?;
        if !response.status().is_success() { return Err(()); }
        if value.is_some() { return Ok(None); }
        response.json().await.map(Some).map_err(|_| ())
    }
    pub(crate) async fn resolve_shared_incident(&self, id: &str) -> Result<(), ()> {
        let token = self.token();
        if token.is_empty() { return Err(()); }
        let response = self.client
            .post("https://fallguard.hlounh.workers.dev/api/shared-incidents/resolve")
            .bearer_auth(token)
            .json(&json!({ "id": id }))
            .timeout(Duration::from_secs(6))
            .send()
            .await
            .map_err(|_| ())?;
        if response.status().is_success() { Ok(()) } else { Err(()) }
    }
    async fn request(&self, method: reqwest::Method, path: &str, body: Option<Value>) -> Result<Value,String> {
        let short = method != reqwest::Method::POST;
        let mut request = self.client.request(method, format!("{}{path}", self.base)).bearer_auth(self.token());
        if let Some(body) = body { request=request.json(&body); }
        if short {request=request.timeout(Duration::from_secs(if path=="/v1/cameras"{8}else{10}));}
        let mut response = request.send().await.map_err(|_|message("transport_unavailable").to_owned())?;
        let ok=response.status().is_success();
        let mut bytes=Vec::new();
        while let Some(chunk)=response.chunk().await.map_err(|_|message("").to_owned())? {if bytes.len()+chunk.len()>65536{return Err(message("").into());}bytes.extend_from_slice(&chunk);}
        let value:Value=serde_json::from_slice(&bytes).map_err(|_|message("").to_owned())?;
        if !ok {return Err(message(value["error"].as_str().unwrap_or("")).into());}
        Ok(value)
    }
    pub async fn cameras(&self) -> Vec<Camera> {
        let token = self.token();
        if token.is_empty() {return vec![];}
        let mut cache=self.catalogue.lock().await;
        if cache.0 != token {
            cache.0 = token;
            cache.1 = None;
            cache.2.clear();
        } else if cache.1.is_some_and(|at|at.elapsed()<Duration::from_secs(3)) {
            return cache.2.clone();
        }
        if let Ok(value)=self.request(reqwest::Method::GET,"/v1/cameras",None).await {
            if let Ok(cameras)=serde_json::from_value(value["cameras"].clone()) {
                cache.2=cameras;
                cache.1=Some(Instant::now());
            }
        }
        cache.2.clone()
    }
    pub async fn connect(&self, serial: &str, password: &str) -> Result<Camera,String> {
        self.connect_named(serial, password, None).await
    }
    pub async fn connect_named(&self, serial: &str, password: &str, local_name: Option<&str>) -> Result<Camera,String> {
        let serial=crate::imou::qr::serial(serial)?;
        if password.is_empty() || password.len()>1024 {return Err("Nhập mật khẩu thiết bị.".into());}
        let name=self.cameras().await.into_iter().find(|camera|camera.serial.eq_ignore_ascii_case(&serial)).map(|camera|camera.name)
            .unwrap_or_else(||local_name.unwrap_or("Camera").chars().take(100).collect());
        let value=self.request(reqwest::Method::POST,"/v1/cameras",Some(json!({"serial":serial,"password":password,"name":name,"mode":"auto"}))).await?;
        let camera:Camera=serde_json::from_value(value["camera"].clone()).map_err(|_|message("").to_owned())?;
        self.catalogue.lock().await.1=None;
        Ok(camera)
    }
    pub async fn rename(&self, host:&str, name:&str) -> Result<(),String> {
        let id=id(host)?;
        self.request(reqwest::Method::PATCH,&format!("/v1/cameras/{id}"),Some(json!({"name":name}))).await?;
        self.catalogue.lock().await.1=None;
        Ok(())
    }
    pub async fn remove(&self, host:&str) -> Result<(),String> {
        let id=id(host)?;
        self.request(reqwest::Method::DELETE,&format!("/v1/cameras/{id}"),None).await?;
        if let Some(adapter)=self.adapters.lock().await.remove(&id) {let _=adapter.stop.send(true);}
        self.catalogue.lock().await.1=None;
        Ok(())
    }
    pub async fn resolve(self:&Arc<Self>, host:&str) -> Result<String,String> {
        let id=id(host)?;
        let info:Connection=serde_json::from_value(self.request(reqwest::Method::GET,&format!("/v1/cameras/{id}/connection"),None).await?)
            .map_err(|_|message("").to_owned())?;
        let mut adapters=self.adapters.lock().await;
        let port=if let Some(adapter)=adapters.get(&id) {adapter.port} else {
            let listener=TcpListener::bind("127.0.0.1:0").await.map_err(|_|message("").to_owned())?;
            let port=listener.local_addr().map_err(|_|message("").to_owned())?.port();
            let (stop,mut stopped)=watch::channel(false);
            let service=self.clone();let device=id.clone();
            tokio::spawn(async move {
                loop {tokio::select! {
                    _=stopped.changed()=>break,
                    accepted=listener.accept()=>{
                        let Ok((socket,_))=accepted else{break};
                        let service=service.clone();let device=device.clone();let mut ended=stopped.clone();
                        tokio::spawn(async move {tokio::select!{_=ended.changed()=>{},_=service.pipe(socket,&device)=>{}}});
                    }
                }}
            });
            adapters.insert(id,Adapter{port,stop});port
        };
        local_url(port,&info)
    }
    async fn pipe(&self, socket:TcpStream, device:&str) -> Result<(),()> {
        let url=format!("{}/v1/cameras/{device}/tunnel", self.base.replacen("https://","wss://",1));
        let mut request=url.into_client_request().map_err(|_|())?;
        request.headers_mut().insert("Authorization",format!("Bearer {}",self.token()).parse().map_err(|_|())?);
        let (ws,_)=tokio::time::timeout(Duration::from_secs(105),connect_async_tls_with_config(request,None,true,Some(Connector::Rustls(self.tls.clone())))).await.map_err(|_|())?.map_err(|_|())?;
        let (mut sink,mut source)=ws.split();let (mut reader,mut writer)=socket.into_split();
        let send=async {let mut buffer=vec![0;65536];loop {let n=reader.read(&mut buffer).await.map_err(|_|())?;if n==0{return Ok::<(),()>(())}sink.send(Message::Binary(buffer[..n].to_vec().into())).await.map_err(|_|())?;}};
        let receive=async {while let Some(message)=source.next().await {match message.map_err(|_|())? {Message::Binary(data)=>writer.write_all(&data).await.map_err(|_|())?,Message::Close(_)=>break,_=>{}}}Ok::<(),()>(())};
        tokio::select!{result=send=>result,result=receive=>result}
    }
}

#[derive(Deserialize)] struct Add {serial:String,password:String}
async fn connect(State(app):State<App>,Json(input):Json<Add>)->Response {
    match app.bridge.connect(&input.serial,&input.password).await {
        Ok(camera)=>Json(json!({"host":camera.host(),"name":camera.name})).into_response(),
        Err(error)=>(StatusCode::UNPROCESSABLE_ENTITY,error).into_response()
    }
}
async fn status(State(app):State<App>)->Json<Value> {Json(json!({"configured":true,"authorized":true,"imported":app.bridge.cameras().await.len()}))}
pub fn router()->Router<App> {Router::new().route("/api/bridge/connect",post(connect)).route("/api/bridge/status",get(status))}

#[cfg(test)] mod tests {
    use super::*;
    #[test] fn only_scoped_camera_ids_can_resolve() {
        assert!(id("bridge-ca0aa127-37b6-4ea6-95b5-a280ab30e598").is_ok());
        for host in ["bridge-../../account","http://127.0.0.1","bridge-a?user=b"] {assert!(id(host).is_err());}
    }
    #[test] fn errors_do_not_send_users_to_oauth() {
        for code in ["p2p_unavailable","unauthorized","invalid_camera"] {let text=message(code);assert!(!text.contains("OAuth"));assert!(!text.contains("workers.dev"));}
    }
    #[test] fn loopback_stream_keeps_allocated_port_and_escapes_password() {
        let url=local_url(18554,&Connection{username:"admin".into(),password:"fixture@password:#".into(),path:"/cam/realmonitor?channel=1&subtype=1".into(),protocol:None}).unwrap();
        let parsed=reqwest::Url::parse(&url).unwrap();
        assert_eq!(parsed.port(),Some(18554));assert_eq!(parsed.host_str(),Some("127.0.0.1"));assert_eq!(parsed.query(),Some("channel=1&subtype=1"));
        assert!(!url.contains("fixture@password:#"));
    }
    #[test] fn xav_adapter_uses_http_without_exposing_device_credentials() {
        let url=local_url(18554,&Connection{username:"admin".into(),password:"private".into(),path:"/live.ts".into(),protocol:Some("http".into())}).unwrap();
        assert_eq!(url,"http://127.0.0.1:18554/live.ts");
    }
    #[tokio::test]
    async fn session_change_invalidates_camera_cache_and_failure_never_caches_empty() {
        let root = std::env::temp_dir().join(format!("fg-bridge-cache-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&root).unwrap();
        std::fs::write(root.join(".env"), "FG_BRIDGE_URL=https://127.0.0.1:9\n").unwrap();
        let service = Service::new(&root);
        service.set_session("FGS_session_a");
        {
            let mut cache = service.catalogue.lock().await;
            cache.0 = "FGS_session_a".into();
            cache.1 = Some(Instant::now());
            cache.2 = vec![Camera {
                id: "cam-a".into(),
                name: "Cam A".into(),
                serial: "SERA".into(),
            }];
        }
        assert_eq!(service.cameras().await.len(), 1);
        service.set_session("FGS_session_b");
        assert!(service.cameras().await.is_empty());
        assert!(service.catalogue.lock().await.1.is_none());
        let _ = std::fs::remove_file(root.join(".env"));
        let _ = std::fs::remove_dir(root);
    }
    #[tokio::test(flavor="multi_thread",worker_threads=2)]
    #[ignore="Requires the deployed Bridge and an authenticated FG_BRIDGE_TEST_SESSION"]
    async fn real_adapter_reaches_camera_without_oauth() {
        let service=Service::new(std::path::Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap());
        service.set_session(&std::env::var("FG_BRIDGE_TEST_SESSION").expect("test session"));
        let camera=service.cameras().await.into_iter().next().expect("registered camera");
        let url=service.resolve(&camera.host()).await.unwrap();
        let url=reqwest::Url::parse(&url).unwrap();
        let mut socket=TcpStream::connect(("127.0.0.1",url.port().unwrap())).await.unwrap();
        socket.write_all(b"OPTIONS rtsp://127.0.0.1/cam/realmonitor RTSP/1.0\r\nCSeq: 1\r\n\r\n").await.unwrap();
        let mut buffer=[0;4096];
        let n=tokio::time::timeout(Duration::from_secs(110),socket.read(&mut buffer)).await.unwrap().unwrap();
        assert!(buffer[..n].starts_with(b"RTSP/1.0 "));
    }
}
