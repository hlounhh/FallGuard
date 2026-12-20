use crate::App;
use axum::{
    body::{to_bytes, Body},
    extract::{FromRequestParts, Request, State},
    http::{request::Parts, HeaderMap, StatusCode},
    middleware::Next,
    response::{IntoResponse, Response},
    routing::get,
    Json, Router,
};
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use hmac::{Hmac, Mac};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    path::PathBuf,
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};

pub struct AccountState<T>(pub T);
impl FromRequestParts<App> for AccountState<App> {
    type Rejection = Response;
    async fn from_request_parts(parts: &mut Parts, _: &App) -> Result<Self, Response> {
        parts
            .extensions
            .get::<App>()
            .cloned()
            .map(Self)
            .ok_or_else(unauthorized)
    }
}
#[derive(Clone, Deserialize, Serialize)]
pub struct Account {
    pub account_id: String,
    pub key_hint: String,
    pub expires_at: String,
}
pub struct Identity {
    template: App,
    client: reqwest::Client,
    endpoint: String,
    native_cap: String,
    public_origin: Option<String>,
    apps: tokio::sync::Mutex<HashMap<String, App>>,
    cache: Mutex<HashMap<String, (Instant, Account)>>,
    owner_lock: Mutex<()>,
    refresh_lock: tokio::sync::Mutex<()>,
}
fn unauthorized() -> Response {
    (
        StatusCode::UNAUTHORIZED,
        Json(json!({"error":"Vui lòng đăng nhập bằng Access Key."})),
    )
        .into_response()
}

fn guarded_stream<F>(body: axum::body::BodyDataStream, refresh: F, early: Duration, deadline: Duration)
    -> impl futures::Stream<Item=Result<bytes::Bytes,axum::Error>>
where F: Fn()->futures::future::BoxFuture<'static,bool>+Send+Sync+'static {
    use futures::StreamExt;
    let refresh=Arc::new(refresh);
    futures::stream::unfold((body,refresh,Instant::now(),None::<futures::future::BoxFuture<'static,bool>>),
        move|(mut body,refresh,mut checked,mut pending)|async move {
            loop {
                if pending.is_none() && checked.elapsed()>=early {pending=Some(refresh());}
                if checked.elapsed()>=deadline {
                    if !pending.take().unwrap_or_else(||refresh()).await {return None;}
                    checked=Instant::now();
                    continue;
                }
                if let Some(check)=pending.as_mut() {
                    tokio::select! {
                        biased;
                        valid=check=>{if !valid {return None;}pending=None;checked=Instant::now();}
                        _=tokio::time::sleep(deadline.saturating_sub(checked.elapsed()))=>{}
                        chunk=body.next()=>return chunk.map(|c|(c,(body,refresh,checked,pending))),
                    }
                } else {
                    tokio::select! {
                        chunk=body.next()=>return chunk.map(|c|(c,(body,refresh,checked,pending))),
                        _=tokio::time::sleep(early.saturating_sub(checked.elapsed()))=>{}
                    }
                }
            }
        })
}
pub fn random() -> String {
    URL_SAFE_NO_PAD.encode(
        uuid::Uuid::new_v4()
            .as_bytes()
            .iter()
            .chain(uuid::Uuid::new_v4().as_bytes().iter())
            .copied()
            .collect::<Vec<_>>(),
    )
}
fn hash(s: &str) -> String {
    format!("{:x}", Sha256::digest(s.as_bytes()))
}
fn csrf(session: &str) -> String {
    let mut h = Hmac::<Sha256>::new_from_slice(session.as_bytes()).unwrap();
    h.update(b"fallguard-browser-csrf-v1");
    URL_SAFE_NO_PAD.encode(h.finalize().into_bytes())
}
fn token(h: &HeaderMap) -> Option<(String, bool)> {
    if let Some(s) = h
        .get("authorization")
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.strip_prefix("Bearer "))
    {
        return Some((s.to_owned(), true));
    }
    h.get("cookie")?.to_str().ok()?.split(';').find_map(|s| {
        s.trim()
            .strip_prefix("fg_session=")
            .map(|v| (v.to_owned(), false))
    })
}
fn safe_origin(headers: &HeaderMap, public: Option<&str>) -> bool {
    let Some(origin) = headers.get("origin").and_then(|v| v.to_str().ok()) else {
        return false;
    };
    if let Some(public) = public {
        if public.starts_with("https://") && origin == public.trim_end_matches('/') {
            return true;
        }
    }
    let host = headers
        .get("host")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    matches!(host, "127.0.0.1:8080" | "localhost:8080") && origin == format!("http://{host}")
}
impl Identity {
    pub fn new(template: App) -> Result<Arc<Self>, String> {
        let file = template.source_root.join("data/logs/native-auth-cap.bin");
        let cap = if let Ok(b) = std::fs::read(&file) {
            String::from_utf8(crate::imou::vault(&b, true)?)
                .map_err(|_| "Không đọc được phiên máy này.")?
        } else {
            let cap = random();
            let b = crate::imou::vault(cap.as_bytes(), false)?;
            std::fs::write(&file, b).map_err(|_| "Không lưu được thông tin máy này.")?;
            cap
        };
        let env = std::fs::read_to_string(template.source_root.join(".env")).unwrap_or_default();
        let url = crate::read_env_value(&env, "SUPABASE_URL").ok_or("Thiếu cấu hình Supabase.")?;
        let public_origin = std::env::var("FALLGUARD_PUBLIC_ORIGIN")
            .ok()
            .or_else(|| crate::read_env_value(&env, "FALLGUARD_PUBLIC_ORIGIN"));
        Ok(Arc::new(Self {
            template,
            client: reqwest::Client::builder()
                .timeout(Duration::from_secs(12))
                .redirect(reqwest::redirect::Policy::none())
                .build()
                .unwrap(),
            endpoint: format!(
                "{}/functions/v1/fallguard-identity",
                url.trim_end_matches('/')
            ),
            native_cap: cap,
            public_origin,
            apps: Default::default(),
            cache: Default::default(),
            owner_lock: Default::default(),
            refresh_lock: Default::default(),
        }))
    }
    fn native(&self, req: &Request) -> bool {
        let local = req
            .extensions()
            .get::<axum::extract::ConnectInfo<std::net::SocketAddr>>()
            .is_some_and(|p| p.ip().is_loopback());
        local
            && !req.headers().contains_key("origin")
            && req
                .headers()
                .get("x-fallguard-native")
                .and_then(|v| v.to_str().ok())
                .is_some_and(|s| constant_eq(s, &self.native_cap))
    }
    async fn rpc(&self, action: &str, input: Value) -> Result<Value, Response> {
        let mut body = input;
        body["action"] = json!(action);
        let r = self
            .client
            .post(&self.endpoint)
            .json(&body)
            .send()
            .await
            .map_err(|_| {
                (
                    StatusCode::SERVICE_UNAVAILABLE,
                    Json(json!({"error":"Chưa kết nối được dịch vụ đăng nhập. Hãy thử lại."})),
                )
                    .into_response()
            })?;
        let status = r.status();
        let data: Value = r
            .json()
            .await
            .unwrap_or(json!({"error":"service_unavailable"}));
        if !status.is_success() {
            let message = match data["error"].as_str() {
                Some("invalid_key" | "unauthorized") => "Access Key không đúng hoặc đã bị thu hồi.",
                Some("rate_limited") => "Bạn thử quá nhiều lần. Vui lòng đợi 10 phút.",
                _ => "Dịch vụ đăng nhập tạm thời chưa sẵn sàng.",
            };
            return Err((status, Json(json!({"error":message}))).into_response());
        }
        Ok(data)
    }
    async fn validate(&self, session: &str) -> Result<Account, Response> {
        if !session.starts_with("FGS_") || session.len() != 47 {
            return Err(unauthorized());
        }
        let key = hash(session);
        if let Some((at, a)) = self.cache.lock().unwrap().get(&key) {
            if at.elapsed() < Duration::from_secs(3) {
                return Ok(a.clone());
            }
        }
        self.validate_uncached(session).await
    }
    async fn validate_uncached(&self, session: &str) -> Result<Account, Response> {
        let key=hash(session);
        let data = self.rpc("session", json!({"session":session})).await?;
        let a: Account = serde_json::from_value(data).map_err(|_| unauthorized())?;
        uuid::Uuid::parse_str(&a.account_id).map_err(|_| unauthorized())?;
        let mut c = self.cache.lock().unwrap();
        if c.len() > 2048 {
            c.retain(|_, (at, _)| at.elapsed() < Duration::from_secs(3));
        }
        c.insert(key, (Instant::now(), a.clone()));
        Ok(a)
    }
    async fn refresh_stream(&self, session: &str) -> bool {
        let _guard=self.refresh_lock.lock().await;
        let fresh=self.cache.lock().unwrap().get(&hash(session))
            .is_some_and(|(at,_)|at.elapsed()<Duration::from_secs(1));
        fresh || self.validate_uncached(session).await.is_ok()
    }
    fn root_for(&self, id: &str, claim: bool) -> Result<PathBuf, Response> {
        let _lock = self.owner_lock.lock().unwrap();
        let ownerfile = self
            .template
            .source_root
            .join("data/logs/identity-owner.json");
        let mut owner = std::fs::read_to_string(&ownerfile)
            .ok()
            .and_then(|s| serde_json::from_str::<Value>(&s).ok())
            .and_then(|v| v["account_id"].as_str().map(str::to_owned));
        if claim && owner.is_none() {
            let bytes = serde_json::to_vec(&json!({"account_id":id})).unwrap();
            use std::io::Write;
            let mut f = std::fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&ownerfile)
                .map_err(|_| {
                    (
                        StatusCode::INTERNAL_SERVER_ERROR,
                        "Không giữ được dữ liệu cũ.",
                    )
                        .into_response()
                })?;
            f.write_all(&bytes).map_err(|_| {
                (
                    StatusCode::INTERNAL_SERVER_ERROR,
                    "Không lưu được tài khoản máy này.",
                )
                    .into_response()
            })?;
            owner = Some(id.to_owned());
        }
        Ok(if owner.as_deref() == Some(id) {
            self.template.source_root.clone()
        } else {
            self.template.source_root.join("data/accounts").join(id)
        })
    }
    async fn account_app(&self, id: &str) -> Result<App, Response> {
        let mut apps = self.apps.lock().await;
        if let Some(app) = apps.get(id) {
            return Ok(app.clone());
        }
        let root = self.root_for(id, false)?;
        let app = crate::account_app(&self.template, root, id.to_owned())
            .await
            .map_err(|_| {
                (
                    StatusCode::SERVICE_UNAVAILABLE,
                    "Không mở được dữ liệu tài khoản.",
                )
                    .into_response()
            })?;
        apps.insert(id.to_owned(), app.clone());
        Ok(app)
    }
}
fn constant_eq(a: &str, b: &str) -> bool {
    let mut mac = Hmac::<Sha256>::new_from_slice(b.as_bytes()).unwrap();
    mac.update(b"check");
    let expected = mac.finalize().into_bytes();
    let mut mac = Hmac::<Sha256>::new_from_slice(a.as_bytes()).unwrap();
    mac.update(b"check");
    mac.verify_slice(&expected).is_ok()
}

pub async fn gate(State(identity): State<Arc<Identity>>, mut req: Request, next: Next) -> Response {
    let path = req.uri().path().to_owned();
    if path == "/auth"
        || path.starts_with("/static/")
        || path.starts_with("/branding/")
        || path.starts_with("/api/auth/")
        || matches!(
            path.as_str(),
            "/favicon.ico" | "/apple-touch-icon.png" | "/site.webmanifest"
        )
    {
        return next.run(req).await;
    }
    
    if let Some(cap) = req
        .headers()
        .get("x-fallguard-relay")
        .and_then(|v| v.to_str().ok())
    {
        let local = req
            .extensions()
            .get::<axum::extract::ConnectInfo<std::net::SocketAddr>>()
            .is_some_and(|p| p.ip().is_loopback());
        if local
            && req.method() == "GET"
            && (path == "/api/cameras" || path.starts_with("/api/latest/")
                || path.starts_with("/api/gpu-source/"))
        {
            let apps = identity.apps.lock().await;
            if let Some(app) = apps.values().find(|a| constant_eq(cap, &a.relay_token)) {
                req.extensions_mut().insert(app.clone());
                req.headers_mut()
                    .insert("x-fallguard-authenticated", "1".parse().unwrap());
                drop(apps);
                return next.run(req).await;
            }
        }
        return unauthorized();
    }
    let Some((session, bearer)) = token(req.headers()) else {
        return if path == "/" {
            axum::response::Redirect::to("/auth").into_response()
        } else {
            unauthorized()
        };
    };
    let account = match identity.validate(&session).await {
        Ok(a) => a,
        Err(r) => return r,
    };
    if !bearer && !matches!(req.method().as_str(), "GET" | "HEAD" | "OPTIONS") {
        if !safe_origin(req.headers(), identity.public_origin.as_deref())
            || !req
                .headers()
                .get("x-fg-csrf")
                .and_then(|v| v.to_str().ok())
                .is_some_and(|v| constant_eq(v, &csrf(&session)))
        {
            return (StatusCode::FORBIDDEN, "Phiên xác thực không hợp lệ.").into_response();
        }
    }
    let app = match identity.account_app(&account.account_id).await {
        Ok(a) => a,
        Err(r) => return r,
    };
    app.bridge.set_session(&session);
    req.extensions_mut().insert(app);
    req.headers_mut()
        .insert("x-fallguard-authenticated", "1".parse().unwrap());
    let mut response = next.run(req).await;
    response
        .headers_mut()
        .insert("cache-control", "private, no-store".parse().unwrap());
    response
        .headers_mut()
        .insert("referrer-policy", "no-referrer".parse().unwrap());
    
    let status = response.status();
    let headers = response.headers().clone();
    let body = response.into_body().into_data_stream();
    let stream=guarded_stream(body,move||{
        let identity=identity.clone();
        let session=session.clone();
        Box::pin(async move {identity.refresh_stream(&session).await})
    },Duration::from_secs(2),Duration::from_secs(3));
    let mut r = Response::new(Body::from_stream(stream));
    *r.status_mut() = status;
    *r.headers_mut() = headers;
    r
}

pub fn router(identity: Arc<Identity>) -> Router {
    Router::new()
        .route(
            "/auth",
            get(|| async { axum::response::Html(include_str!("static/auth.html")) }),
        )
        .route("/api/auth/{action}", get(auth).post(auth))
        .with_state(identity)
}
async fn auth(State(identity): State<Arc<Identity>>, req: Request) -> Response {
    let action = req.uri().path().rsplit('/').next().unwrap_or("").to_owned();
    let native = identity.native(&req);
    let headers = req.headers().clone();
    let method = req.method().clone();
    if !["register", "login", "session", "logout", "revoke"].contains(&action.as_str()) {
        return StatusCode::NOT_FOUND.into_response();
    }
    if action == "session" && method != "GET" || action != "session" && method != "POST" {
        return StatusCode::METHOD_NOT_ALLOWED.into_response();
    }
    if action != "session" && !native && !safe_origin(&headers, identity.public_origin.as_deref()) {
        return StatusCode::FORBIDDEN.into_response();
    }
    let mut account = None;
    let mut sid = None;
    if !["register", "login"].contains(&action.as_str()) {
        let Some((s, bearer)) = token(&headers) else {
            return unauthorized();
        };
        match identity.validate(&s).await {
            Ok(a) => account = Some(a),
            Err(r) => return r,
        }
        if action != "session"
            && !bearer
            && !headers
                .get("x-fg-csrf")
                .and_then(|v| v.to_str().ok())
                .is_some_and(|v| constant_eq(v, &csrf(&s)))
        {
            return StatusCode::FORBIDDEN.into_response();
        }
        sid = Some(s);
    }
    if action == "session" {
        let a = account.unwrap();
        let mut data = json!({"account_id":a.account_id,"key_hint":a.key_hint,"expires_at":a.expires_at,"csrf":csrf(sid.as_ref().unwrap())});
        if native {
            match identity.root_for(&a.account_id, false) {
                Ok(p) => data["data_root"] = json!(p),
                Err(r) => return r,
            }
        }
        return Json(data).into_response();
    }
    let input = if action == "login" {
        let bytes = match to_bytes(req.into_body(), 2048).await {
            Ok(b) => b,
            Err(_) => return StatusCode::PAYLOAD_TOO_LARGE.into_response(),
        };
        let value: Value = serde_json::from_slice(&bytes).unwrap_or(Value::Null);
        json!({"key":value["key"].as_str().unwrap_or("").trim()})
    } else if let Some(s) = &sid {
        json!({"session":s})
    } else {
        json!({})
    };
    let mut data = match identity.rpc(&action, input).await {
        Ok(v) => v,
        Err(r) => return r,
    };
    let mut cookie = None;
    if action == "register" || action == "login" {
        let s = data["session"].as_str().unwrap_or("").to_owned();
        let id = data["account_id"].as_str().unwrap_or("");
        if uuid::Uuid::parse_str(id).is_err() {
            return StatusCode::BAD_GATEWAY.into_response();
        }
        match identity.root_for(id, native && action == "register") {
            Ok(p) => {
                if native {
                    data["data_root"] = json!(p)
                }
            }
            Err(r) => return r,
        }
        data["csrf"] = json!(csrf(&s));
        if !native {
            data.as_object_mut().unwrap().remove("session");
            cookie = Some(format!(
                "fg_session={s}; HttpOnly; SameSite=Strict; Path=/; Max-Age=604800{}",
                if headers
                    .get("origin")
                    .and_then(|v| v.to_str().ok())
                    .is_some_and(|v| v.starts_with("https://"))
                {
                    "; Secure"
                } else {
                    ""
                }
            ));
        }
    } else {
        
        let aid = account.unwrap().account_id;
        identity
            .cache
            .lock()
            .unwrap()
            .retain(|_, (_, a)| a.account_id != aid);
        cookie = Some("fg_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0".to_owned());
    }
    let mut r = Json(data).into_response();
    r.headers_mut()
        .insert("cache-control", "no-store".parse().unwrap());
    if let Some(c) = cookie {
        r.headers_mut().insert("set-cookie", c.parse().unwrap());
    }
    r
}

pub async fn security(req: Request, next: Next) -> Response {
    let mut r = next.run(req).await;
    for (k,v) in [
        ("cache-control","private, no-store"),("referrer-policy","no-referrer"),
        ("x-content-type-options","nosniff"),("x-frame-options","DENY"),
        ("content-security-policy","default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
    ] {r.headers_mut().insert(k,v.parse().unwrap());}
    r
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn stream_refresh_keeps_frames_flowing_then_closes_on_revocation() {
        use futures::StreamExt;
        let (body_tx,body_rx)=tokio::sync::mpsc::channel(4);
        let (check_tx,check_rx)=tokio::sync::oneshot::channel::<bool>();
        let check=Arc::new(Mutex::new(Some(check_rx)));
        let body=Body::from_stream(tokio_stream::wrappers::ReceiverStream::new(body_rx));
        let stream=guarded_stream(body.into_data_stream(),move||{
            let receiver=check.lock().unwrap().take();
            Box::pin(async move {match receiver {Some(receiver)=>receiver.await.unwrap_or(false),None=>std::future::pending().await}})
        },Duration::ZERO,Duration::from_secs(3));
        futures::pin_mut!(stream);
        body_tx.send(Ok::<_,std::io::Error>(bytes::Bytes::from_static(b"frame"))).await.unwrap();
        assert_eq!(stream.next().await.unwrap().unwrap(),"frame");
        check_tx.send(false).unwrap();
        body_tx.send(Ok(bytes::Bytes::from_static(b"revoked"))).await.unwrap();
        assert!(stream.next().await.is_none());
    }
    #[tokio::test]
    async fn unresolved_validation_never_streams_past_the_existing_deadline() {
        use futures::StreamExt;
        let (body_tx,body_rx)=tokio::sync::mpsc::channel(1);
        body_tx.send(Ok::<_,std::io::Error>(bytes::Bytes::from_static(b"private"))).await.unwrap();
        let body=Body::from_stream(tokio_stream::wrappers::ReceiverStream::new(body_rx));
        let stream=guarded_stream(body.into_data_stream(),||Box::pin(std::future::pending()),Duration::ZERO,Duration::ZERO);
        futures::pin_mut!(stream);
        assert!(tokio::time::timeout(Duration::from_millis(30),stream.next()).await.is_err());
    }
    #[test]
    fn csrf_is_bound_to_session_and_origin_is_exact() {
        assert_ne!(csrf("one"), csrf("two"));
        assert!(constant_eq(&csrf("one"), &csrf("one")));
        assert!(!constant_eq(&csrf("one"), &csrf("two")));
        let mut h = HeaderMap::new();
        h.insert("host", "localhost:8080".parse().unwrap());
        h.insert("origin", "http://localhost:8080".parse().unwrap());
        assert!(safe_origin(&h, None));
        h.insert(
            "origin",
            "http://localhost:8080.attacker.example".parse().unwrap(),
        );
        assert!(!safe_origin(&h, None));
        h.insert("origin", "https://fallguard.example".parse().unwrap());
        assert!(safe_origin(&h, Some("https://fallguard.example")));
    }
    #[test]
    fn public_accounts_never_claim_legacy_data_and_extractor_never_falls_back() {
        let root = std::env::temp_dir().join(format!("fg-identity-test-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&root).unwrap();
        std::fs::write(
            root.join(".env"),
            "SUPABASE_URL=https://example.supabase.co\n",
        )
        .unwrap();
        let runtime = tokio::runtime::Runtime::new().unwrap();
        let template = runtime.block_on(crate::build_app(
            root.clone(),
            root.clone(),
            None,
            8082,
            "fixture-relay".into(),
        ));
        let id = Identity::new(template.clone()).unwrap();
        let a = uuid::Uuid::new_v4().to_string();
        let b = uuid::Uuid::new_v4().to_string();
        assert_eq!(
            id.root_for(&a, false).unwrap(),
            root.join("data/accounts").join(&a)
        );
        assert!(!root.join("data/logs/identity-owner.json").exists());
        assert_eq!(id.root_for(&a, true).unwrap(), root);
        assert_ne!(id.root_for(&b, true).unwrap(), root);
        assert_eq!(id.root_for(&a, false).unwrap(), root);
        let (mut parts, _) = Request::new(Body::empty()).into_parts();
        assert!(runtime
            .block_on(AccountState::<App>::from_request_parts(
                &mut parts, &template
            ))
            .is_err());
        parts.extensions.insert(template.clone());
        assert!(runtime
            .block_on(AccountState::<App>::from_request_parts(
                &mut parts, &template
            ))
            .is_ok());
        let first = crate::account_relay_identity(&root, false).unwrap();
        assert_eq!(first, crate::account_relay_identity(&root, false).unwrap());
        assert_eq!(first.1.len(), 43);
        drop(id);
        drop(template);
        drop(runtime);
        
        for name in [
            "native-auth-cap.bin",
            "identity-owner.json",
            "gpu-identity.bin",
            "incidents.sqlite3",
            "incidents.sqlite3-shm",
            "incidents.sqlite3-wal",
        ] {
            let _ = std::fs::remove_file(root.join("data/logs").join(name));
        }
        let _ = std::fs::remove_file(root.join(".env"));
        for directory in ["data/logs", "data", ""] {
            let _ = std::fs::remove_dir(root.join(directory));
        }
    }
}
