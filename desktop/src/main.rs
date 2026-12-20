#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod branding;
mod bridge;
mod camera_check;
mod cloud_hub;
mod gpu_source;
mod identity;
mod imou;
mod native;
mod process_job;
mod quality;
mod rtsp;
mod streams;
mod ui_settings;

use axum::{
    body::Body,
    extract::{DefaultBodyLimit, Path, Query, Request},
    http::{header, StatusCode},
    response::{Html, IntoResponse, Response},
    routing::{any, get, post},
    Json, Router,
};
use bytes::Bytes;
use chrono::Utc;
use rusqlite::{params, Connection};
use serde::{Deserialize, Serialize};
use std::{
    net::{SocketAddr, TcpStream, UdpSocket},
    path::PathBuf,
    process::Stdio,
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};
use tokio::process::{Child, Command};

use identity::AccountState as State;
use streams::StreamManager;

const STREAM_CAMERA_PY: &str = include_str!("stream_camera.py");
const STREAM_BOUNDARY: &str = "fgframe";

#[derive(Clone)]
struct App {
    root: PathBuf,
    source_root: PathBuf,
    account_id: Option<String>,
    relay_port: u16,
    relay_token: String,
    relay_child: Arc<Mutex<Option<Child>>>,
    #[cfg(windows)]
    relay_job: Arc<Mutex<Option<process_job::ChildJob>>>,
    db: PathBuf,
    cameras: Arc<Mutex<Vec<Camera>>>,
    streams: StreamManager,
    python: Option<PathBuf>,
    cloud: Option<Cloud>,
    engine: Arc<Mutex<Option<Child>>>,
    bridge: Arc<bridge::Service>,
    shared_incidents: Arc<Mutex<Vec<Incident>>>,
    auth_checks: Arc<Mutex<std::collections::HashMap<String, Instant>>>,
}

#[derive(Clone)]
struct Cloud {
    client: reqwest::Client,
    url: String,
    key: String,
}

#[derive(Clone, Serialize)]
struct Incident {
    id: String,
    event_id: String,
    created_at: String,
    observation: String,
    acknowledged_at: Option<String>,
    resolved_at: Option<String>,
    source_timestamp: f64,
    #[serde(skip_serializing_if = "Option::is_none")]
    camera: Option<String>,
}

#[derive(Clone, Serialize)]
struct Camera {
    name: String,
    host: String,
    role: String,
    #[serde(skip_serializing)]
    user: Option<String>,
    #[serde(skip_serializing)]
    pass: Option<String>,
    #[serde(skip_serializing)]
    stream_path: Option<String>,
    #[serde(skip_serializing)]
    bridge_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    status: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
struct SharedCamera {
    host: String,
    name: String,
    role: String,
    #[serde(default)]
    user: Option<String>,
    #[serde(default)]
    pass: Option<String>,
    #[serde(default)]
    stream_path: Option<String>,
    #[serde(default)]
    bridge_id: Option<String>,
}

impl From<&Camera> for SharedCamera {
    fn from(c: &Camera) -> Self {
        Self {
            host: c.host.clone(),
            name: c.name.clone(),
            role: c.role.clone(),
            user: c.user.clone(),
            pass: c.pass.clone(),
            stream_path: c.stream_path.clone(),
            bridge_id: c.bridge_id.clone(),
        }
    }
}

impl From<SharedCamera> for Camera {
    fn from(c: SharedCamera) -> Self {
        Self {
            name: c.name,
            host: c.host,
            role: c.role,
            user: c.user,
            pass: c.pass,
            stream_path: c.stream_path,
            bridge_id: c.bridge_id,
            status: None,
        }
    }
}

#[derive(Serialize)]
struct Health {
    state: String,
    age_seconds: f64,
    healthy: bool,
    note: String,
}

fn resolve_root() -> PathBuf {
    let mut candidates = vec![];
    if let Some(path) = std::env::var_os("FG_ROOT") {
        candidates.push(PathBuf::from(path));
    }
    if let Ok(path) = std::env::current_dir() {
        candidates.extend(path.ancestors().map(|p| p.to_path_buf()));
    }
    if let Ok(path) = std::env::current_exe() {
        candidates.extend(path.ancestors().skip(1).map(|p| p.to_path_buf()));
    }
    for root in candidates {
        if root.join("main.py").is_file() && root.join("cloud_relay.py").is_file() {
            return root.canonicalize().unwrap_or(root);
        }
    }
    PathBuf::from(".")
}

fn read_env_value(env: &str, key: &str) -> Option<String> {
    env.lines().find_map(|line| {
        let line = line.trim();
        line.strip_prefix(&format!("{key}="))
            .map(|v| v.trim_matches('"').to_string())
    })
}

fn local_ipv4() -> Option<String> {
    let socket = UdpSocket::bind("0.0.0.0:0").ok()?;
    socket.connect("8.8.8.8:80").ok()?;
    Some(socket.local_addr().ok()?.ip().to_string())
}

fn scan_rtsp(subnet: &str) -> Vec<String> {
    let handles: Vec<_> = (1..=254u16)
        .map(|i| {
            let ip = format!("{subnet}{i}");
            std::thread::spawn(move || {
                let addr = format!("{ip}:554");
                match addr.parse::<std::net::SocketAddr>() {
                    Ok(target)
                        if TcpStream::connect_timeout(&target, Duration::from_millis(400))
                            .is_ok() =>
                    {
                        Some(ip)
                    }
                    _ => None,
                }
            })
        })
        .collect();
    handles
        .into_iter()
        .filter_map(|h| h.join().ok().flatten())
        .collect()
}

fn open_db(db: &PathBuf) -> Option<Connection> {
    let conn = Connection::open(db).ok()?;
    conn.busy_timeout(Duration::from_secs(2)).ok();
    Some(conn)
}

fn ensure_camera_table(conn: &Connection) -> bool {
    let ok = conn
        .execute_batch(
            "CREATE TABLE IF NOT EXISTS cameras (
                host TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                user TEXT,
                pass TEXT,
                stream_path TEXT,
                position INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )",
        )
        .is_ok();
    let _ = conn.execute("ALTER TABLE cameras ADD COLUMN stream_path TEXT", []);
    let _ = conn.execute("ALTER TABLE cameras ADD COLUMN bridge_id TEXT", []);
    ok
}

fn load_cameras_db(db: &PathBuf) -> Vec<Camera> {
    let Some(conn) = open_db(db) else {
        return vec![];
    };
    if !ensure_camera_table(&conn) {
        return vec![];
    }
    let Ok(mut stmt) = conn
        .prepare("SELECT host, name, user, pass, stream_path, bridge_id FROM cameras ORDER BY position ASC")
    else {
        return vec![];
    };
    let rows = stmt.query_map([], |row| {
        Ok((
            row.get::<_, String>(0)?,
            row.get::<_, String>(1)?,
            row.get::<_, Option<String>>(2)?,
            row.get::<_, Option<String>>(3)?,
            row.get::<_, Option<String>>(4)?,
            row.get::<_, Option<String>>(5)?,
        ))
    });
    let mut out = vec![];
    if let Ok(rows) = rows {
        for (host, name, user, pass, stream_path, bridge_id) in rows.flatten() {
            let role = if out.is_empty() { "main" } else { "secondary" };
            out.push(Camera {
                name,
                host,
                role: role.into(),
                user,
                pass,
                stream_path,
                bridge_id,
                status: None,
            });
        }
    }
    out
}

fn save_cameras_db(db: &PathBuf, cams: &[Camera]) {
    let Some(mut conn) = open_db(db) else { return };
    if !ensure_camera_table(&conn) {
        return;
    }
    let now = Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true);
    let Ok(transaction) = conn.transaction() else { return };
    if transaction.execute("DELETE FROM cameras", []).is_err() { return; }
    for (i, cam) in cams.iter().enumerate() {
        if transaction.execute(
            "INSERT INTO cameras (host, name, user, pass, stream_path, bridge_id, position, created_at) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)",
            params![cam.host, cam.name, cam.user, cam.pass, cam.stream_path, cam.bridge_id, i as i64, now],
        ).is_err() { return; }
    }
    let _ = transaction.commit();
}

fn resolve_python(root: &PathBuf) -> Option<PathBuf> {
    if let Ok(p) = std::env::var("FG_PYTHON") {
        let path = PathBuf::from(p);
        if path.exists() {
            return Some(path);
        }
    }
    for candidate in [
        root.join(".venv/Scripts/python.exe"),
        root.join(".venv/bin/python"),
    ] {
        if candidate.exists() {
            return Some(candidate);
        }
    }
    None
}

impl Cloud {
    fn rest_url(&self) -> String {
        format!("{}/rest/v1/cameras", self.url)
    }

    fn auth_headers(&self) -> [(reqwest::header::HeaderName, String); 2] {
        [
            (
                reqwest::header::HeaderName::from_static("apikey"),
                self.key.clone(),
            ),
            (
                reqwest::header::AUTHORIZATION,
                format!("Bearer {}", self.key),
            ),
        ]
    }

    async fn upsert(&self, cam: &Camera, position: usize) -> Result<(), String> {
        let body = serde_json::json!([{
            "host": cam.host,
            "name": cam.name,
            "user": cam.user,
            "pass": cam.pass,
            "stream_path": cam.stream_path,
            "position": position,
        }]);
        let mut req = self
            .client
            .post(self.rest_url())
            .header("Prefer", "resolution=merge-duplicates,return=minimal");
        for (name, value) in self.auth_headers() {
            req = req.header(name, value);
        }
        let resp = req
            .json(&body)
            .send()
            .await
            .map_err(|e| format!("không kết nối được Supabase ({e})"))?;
        Self::check(resp, "ghi camera").await
    }

    async fn rename(&self, host: &str, name: &str) -> Result<(), String> {
        let mut req = self
            .client
            .patch(self.rest_url())
            .query(&[("host", format!("eq.{host}"))]);
        for (name_hdr, value) in self.auth_headers() {
            req = req.header(name_hdr, value);
        }
        let resp = req
            .json(&serde_json::json!({ "name": name }))
            .send()
            .await
            .map_err(|e| format!("không kết nối được Supabase ({e})"))?;
        Self::check(resp, "đổi tên camera").await
    }

    async fn remove(&self, host: &str) -> Result<(), String> {
        let mut req = self
            .client
            .delete(self.rest_url())
            .header("Prefer", "return=minimal")
            .query(&[("host", format!("eq.{host}"))]);
        for (name, value) in self.auth_headers() {
            req = req.header(name, value);
        }
        let resp = req
            .send()
            .await
            .map_err(|e| format!("không kết nối được Supabase ({e})"))?;
        Self::check(resp, "xóa camera").await
    }

    async fn check(resp: reqwest::Response, what: &str) -> Result<(), String> {
        if resp.status().is_success() {
            return Ok(());
        }
        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();
        Err(format!("{what} lỗi {status}: {body}"))
    }
}

fn list_incidents_rows(db: &PathBuf, include_resolved: bool) -> Vec<Incident> {
    let Some(conn) = open_db(db) else {
        return vec![];
    };
    let filter = if include_resolved { "" } else { "WHERE resolved_at IS NULL " };
    let sql = format!(
        "SELECT id, event_id, created_at, observation, acknowledged_at, resolved_at, source_timestamp, source_id
         FROM incidents {filter}ORDER BY created_at DESC LIMIT 100"
    );
    let Ok(mut stmt) = conn.prepare(&sql) else {
        return vec![];
    };
    stmt.query_map([], |row| {
        Ok(Incident {
            id: row.get(0)?,
            event_id: row.get(1)?,
            created_at: row.get(2)?,
            observation: row.get(3)?,
            acknowledged_at: row.get(4)?,
            resolved_at: row.get(5)?,
            source_timestamp: row.get(6)?,
            camera: row.get::<_, Option<String>>(7)?,
        })
    })
    .map(|rows| rows.filter_map(|r| r.ok()).collect())
    .unwrap_or_default()
}

fn list_incidents(db: &PathBuf) -> Vec<Incident> {
    list_incidents_rows(db, false)
}

fn mark_local_incident_resolved(db: &PathBuf, id: &str, at: &str) -> bool {
    let Some(conn) = open_db(db) else {
        return false;
    };
    conn.execute(
        "UPDATE incidents SET resolved_at=?1, updated_at=?1 WHERE id=?2 AND resolved_at IS NULL",
        params![at, id],
    )
    .map(|n| n > 0)
    .unwrap_or(false)
}

#[derive(Deserialize)]
struct CloudIncident {
    id: String,
    event_id: String,
    created_at: String,
    camera: Option<String>,
    state: String,
    #[serde(default)]
    confidence: f64,
    acknowledged_at: Option<String>,
    resolved_at: Option<String>,
}

async fn fetch_cloud_incidents(app: &App) -> Vec<CloudIncident> {
    let Some(cloud) = &app.cloud else {
        return vec![];
    };
    let req = cloud
        .client
        .get(format!("{}/rest/v1/cloud_incidents", cloud.url))
        .header("apikey", &cloud.key)
        .header("Authorization", format!("Bearer {}", cloud.key))
        .query(&[
            (
                "select",
                "id,event_id,created_at,camera,state,confidence,acknowledged_at,resolved_at",
            ),
            ("order", "created_at.desc"),
            ("limit", "60"),
        ]);
    let resp = tokio::time::timeout(Duration::from_secs(3), req.send()).await;
    match resp {
        Ok(Ok(resp)) if resp.status().is_success() => resp.json().await.unwrap_or_default(),
        _ => vec![],
    }
}

async fn cloud_stamp(cloud: &Cloud, id: &str, column: &str) -> bool {
    let now = Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true);
    let resp = cloud
        .client
        .patch(format!("{}/rest/v1/cloud_incidents", cloud.url))
        .header("apikey", &cloud.key)
        .header("Authorization", format!("Bearer {}", cloud.key))
        .query(&[("id", format!("eq.{id}"))])
        .json(&serde_json::json!({ column: now }))
        .send()
        .await;
    matches!(resp, Ok(r) if r.status().is_success())
}

async fn latest_frame(
    State(app): State<App>,
    Path(host): Path<String>,
    axum::extract::ConnectInfo(_peer): axum::extract::ConnectInfo<SocketAddr>,
    headers: axum::http::HeaderMap,
    Query(_params): Query<std::collections::HashMap<String, String>>,
) -> Response {
    app.streams.note_demand(&host);
    if let Some(sequence) = app.streams.sequence_for(&host) {
        if headers.get(header::IF_NONE_MATCH).and_then(|v|v.to_str().ok()) == Some(format!("\"raw-{sequence}\"").as_str()) {
            return StatusCode::NOT_MODIFIED.into_response();
        }
    }
    match app.streams.latest_for(&host) {
        Some((sequence, bytes)) => Response::builder()
            .header(header::CONTENT_TYPE, "image/jpeg")
            .header(header::CACHE_CONTROL, "no-store")
            .header("X-Frame-Seq", sequence.to_string())
            .header(header::ETAG, format!("\"raw-{sequence}\""))
            .body(Body::from(bytes))
            .unwrap(),
        None => (StatusCode::SERVICE_UNAVAILABLE, "no frame").into_response(),
    }
}

fn relay_client() -> reqwest::Client {
    static CLIENT: std::sync::OnceLock<reqwest::Client> = std::sync::OnceLock::new();
    CLIENT.get_or_init(|| reqwest::Client::builder()
        .timeout(Duration::from_secs(3)).build().unwrap()).clone()
}

async fn cloud_status(State(app): State<App>) -> Json<serde_json::Value> {
    let result = relay_client()
        .get(format!("http://127.0.0.1:{}/status", app.relay_port))
        .query(&[("token", app.relay_token.clone())])
        .send()
        .await;
    if let Ok(response) = result {
        if response.status().is_success() {
            if let Ok(mut status) = response.json::<serde_json::Value>().await {
                status["reachable"] = serde_json::json!(true);
                return Json(status);
            }
        }
    }
    Json(serde_json::json!({"reachable": false, "active": false,
        "connected": false, "enabled": false, "cameras": []}))
}

#[derive(Deserialize)]
struct CloudToggle {
    enabled: bool,
}

async fn cloud_toggle(State(app): State<App>, Json(payload): Json<CloudToggle>) -> Response {
    let bridge = app.bridge.clone();
    let stop = tokio::spawn(async move { bridge.stop_background().await });
    let response = relay_client()
        .post(format!("http://127.0.0.1:{}/control", app.relay_port))
        .query(&[("token", app.relay_token.clone())])
        .json(&serde_json::json!({"enabled": payload.enabled}))
        .send()
        .await;
    match response {
        Ok(r) if r.status().is_success() => {
            if !matches!(stop.await, Ok(Ok(()))) && !payload.enabled {
                return (StatusCode::BAD_GATEWAY, "Chưa xác nhận dừng AI trên máy chủ.").into_response();
            }
            Json(serde_json::json!({"enabled": payload.enabled})).into_response()
        }
        _ => (StatusCode::BAD_GATEWAY, "Khong ket noi duoc GPU relay.").into_response(),
    }
}

async fn video_api(
    State(app): State<App>,
    Query(mut query): Query<std::collections::HashMap<String, String>>,
    request: Request,
) -> Response {
    let (parts, body) = request.into_parts();
    let path = parts.uri.path().strip_prefix("/api").unwrap_or("");
    let client = reqwest::Client::builder()
        .connect_timeout(Duration::from_secs(5))
        .build()
        .unwrap();
    query.insert("token".into(), app.relay_token.clone());
    let mut upstream = client
        .request(
            parts.method.clone(),
            format!("http://127.0.0.1:{}{path}", app.relay_port),
        )
        .query(&query);
    for key in ["content-type", "range", "if-range", "if-none-match"] {
        if let Some(value) = parts.headers.get(key) {
            upstream = upstream.header(key, value);
        }
    }
    if parts.method != axum::http::Method::GET && parts.method != axum::http::Method::HEAD {
        upstream = upstream.body(reqwest::Body::wrap_stream(body.into_data_stream()));
    }
    let response = match upstream.send().await {
        Ok(response) => response,
        Err(_) => {
            return (StatusCode::BAD_GATEWAY, "Khong ket noi duoc dich vu video.").into_response()
        }
    };
    let mut result = Response::builder().status(response.status());
    for key in [
        "content-type",
        "content-length",
        "content-range",
        "accept-ranges",
        "cache-control",
        "etag",
        "last-modified",
    ] {
        if let Some(value) = response.headers().get(key) {
            result = result.header(key, value);
        }
    }
    let stream = futures::stream::unfold(response, |mut response| async move {
        match response.chunk().await {
            Ok(Some(chunk)) => Some((Ok::<Bytes, std::io::Error>(chunk), response)),
            _ => None,
        }
    });
    result.body(Body::from_stream(stream)).unwrap()
}

async fn gpu_events(State(app): State<App>) -> Response {
    let client = reqwest::Client::builder()
        .connect_timeout(Duration::from_secs(3))
        .build()
        .unwrap();
    let response = match client
        .get(format!("http://127.0.0.1:{}/events", app.relay_port))
        .query(&[("token", app.relay_token.clone())])
        .send()
        .await
    {
        Ok(r) if r.status().is_success() => r,
        _ => return (StatusCode::BAD_GATEWAY, "GPU events unavailable").into_response(),
    };
    let stream = futures::stream::unfold(response, |mut response| async move {
        match response.chunk().await {
            Ok(Some(chunk)) => Some((Ok::<Bytes, std::io::Error>(chunk), response)),
            _ => None,
        }
    });
    Response::builder()
        .header(header::CONTENT_TYPE, "text/event-stream")
        .header(header::CACHE_CONTROL, "no-store")
        .header("X-Accel-Buffering", "no")
        .body(Body::from_stream(stream))
        .unwrap()
}

fn stamp_response(db: &PathBuf, id: &str, column: &str) -> Response {
    let Some(conn) = open_db(db) else {
        return (StatusCode::SERVICE_UNAVAILABLE, "database unavailable").into_response();
    };
    let now = Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true);
    let updated = conn
        .execute(
            &format!(
                "UPDATE incidents SET {column}=?1, updated_at=?1 WHERE id=?2 AND {column} IS NULL"
            ),
            params![now, id],
        )
        .map(|n| n == 1);
    match updated {
        Ok(true) => "ok".into_response(),
        Ok(false) => (StatusCode::NOT_FOUND, "unknown incident or already stamped").into_response(),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("update failed: {e}"),
        )
            .into_response(),
    }
}

fn read_health(db: &PathBuf) -> Health {
    let Some(conn) = open_db(db) else {
        return Health {
            state: "NO_DB".into(),
            age_seconds: -1.0,
            healthy: false,
            note: "incident db chưa có".into(),
        };
    };
    let row = conn
        .query_row(
            "SELECT state, heartbeat_at FROM monitoring_sessions ORDER BY started_at DESC LIMIT 1",
            [],
            |row| Ok((row.get::<_, String>(0)?, row.get::<_, f64>(1)?)),
        )
        .ok();
    match row {
        Some((state, heartbeat)) => {
            let age = Utc::now().timestamp_millis() as f64 / 1000.0 - heartbeat;
            Health {
                healthy: age >= 0.0 && age <= 10.0 && state == "ANALYZING",
                state: state.clone(),
                age_seconds: (age * 10.0).round() / 10.0,
                note: String::new(),
            }
        }
        None => Health {
            state: "NO_SESSION".into(),
            age_seconds: -1.0,
            healthy: false,
            note: "chưa có phiên giám sát".into(),
        },
    }
}

async fn index() -> Response {
    (
        [(header::CACHE_CONTROL, "no-store")],
        Html(include_str!("static/index.html")),
    )
        .into_response()
}

async fn style_css() -> Response {
    (
        [
            (header::CONTENT_TYPE, "text/css; charset=utf-8"),
            (header::CACHE_CONTROL, "no-store"),
        ],
        include_str!("static/style.css"),
    )
        .into_response()
}

async fn app_js() -> Response {
    (
        [
            (
                header::CONTENT_TYPE,
                "application/javascript; charset=utf-8",
            ),
            (header::CACHE_CONTROL, "no-store"),
        ],
        include_str!("static/app.js"),
    )
        .into_response()
}
async fn web_media_js() -> Response {
    (
        [
            (
                header::CONTENT_TYPE,
                "application/javascript; charset=utf-8",
            ),
            (header::CACHE_CONTROL, "no-store"),
        ],
        include_str!("static/media.js"),
    )
        .into_response()
}
async fn web_connections_js() -> Response {
    (
        [
            (
                header::CONTENT_TYPE,
                "application/javascript; charset=utf-8",
            ),
            (header::CACHE_CONTROL, "no-store"),
        ],
        include_str!("static/connections.js"),
    )
        .into_response()
}
async fn web_settings_js() -> Response {
    (
        [
            (
                header::CONTENT_TYPE,
                "application/javascript; charset=utf-8",
            ),
            (header::CACHE_CONTROL, "no-store"),
        ],
        include_str!("static/settings.js"),
    )
        .into_response()
}
async fn pc_parity_css() -> Response {
    (
        [
            (header::CONTENT_TYPE, "text/css; charset=utf-8"),
            (header::CACHE_CONTROL, "no-store"),
        ],
        include_str!("static/pc-parity.css"),
    )
        .into_response()
}

fn apply_shared_incidents(app: &App, value: &serde_json::Value) -> Vec<Incident> {
    let Some(items) = value["incidents"].as_array() else {
        return vec![];
    };
    let gpu_db = app.root.join("data/logs/gpu-incidents.sqlite3");
    let local_hosts: std::collections::HashSet<String> = app
        .cameras
        .lock()
        .unwrap()
        .iter()
        .map(|c| c.host.clone())
        .collect();
    let mut cloud_state: std::collections::HashMap<String, Option<String>> =
        std::collections::HashMap::new();
    let mut unresolved = Vec::new();
    for item in items {
        let Some(id) = item["id"].as_str().map(str::trim).filter(|s| !s.is_empty()) else {
            continue;
        };
        let resolved_at = item["resolved_at"]
            .as_str()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(str::to_owned);
        cloud_state.insert(id.to_owned(), resolved_at.clone());
        if let Some(ts) = resolved_at.as_deref() {
            mark_local_incident_resolved(&app.db, id, ts);
            mark_local_incident_resolved(&gpu_db, id, ts);
            continue;
        }
        let host = item["host"].as_str().map(str::trim).filter(|s| !s.is_empty());
        let camera_name = item["camera"].as_str().map(str::trim).filter(|s| !s.is_empty());
        let camera = match host {
            Some(h) if local_hosts.contains(h) => Some(h.to_owned()),
            _ => camera_name.or(host).map(str::to_owned),
        };
        unresolved.push(Incident {
            id: id.to_owned(),
            event_id: item["event_id"].as_str().unwrap_or(id).to_owned(),
            created_at: item["created_at"].as_str().unwrap_or_default().to_owned(),
            observation: item["observation"].as_str().unwrap_or("fall_detected").to_owned(),
            acknowledged_at: None,
            resolved_at: None,
            source_timestamp: 0.0,
            camera,
        });
    }
    *app.shared_incidents.lock().unwrap() = unresolved;

    let mut local = list_incidents_rows(&app.db, true);
    local.extend(list_incidents_rows(&gpu_db, true));
    local.sort_by(|a, b| b.created_at.cmp(&a.created_at));
    let mut seen = std::collections::HashSet::new();
    local
        .into_iter()
        .filter(|inc| seen.insert(inc.id.clone()))
        .filter(|inc| match cloud_state.get(&inc.id) {
            None => inc.resolved_at.is_none(),
            Some(None) => inc.resolved_at.is_some(),
            Some(Some(_)) => false,
        })
        .take(50)
        .collect()
}

async fn sync_shared_incidents(app: &App, force: bool) {
    let mut attempt = match app.bridge.incidents_sync.try_lock() {
        Ok(guard) => guard,
        Err(_) => return,
    };
    if !force && attempt.is_some_and(|at| at.elapsed() < Duration::from_secs(3)) {
        return;
    }
    let Ok(Some(value)) = app.bridge.shared_incidents(None).await else {
        return;
    };
    let to_push = apply_shared_incidents(app, &value);
    if !to_push.is_empty() {
        let mut names: std::collections::HashMap<String, String> = app
            .cameras
            .lock()
            .unwrap()
            .iter()
            .map(|c| (c.host.clone(), c.name.clone()))
            .collect();
        for remote in app.bridge.cameras().await {
            names.entry(remote.host()).or_insert(remote.name);
        }
        let payload_items: Vec<serde_json::Value> = to_push
            .iter()
            .map(|inc| {
                let host = inc.camera.as_deref().unwrap_or("");
                let name = names
                    .get(host)
                    .map(String::as_str)
                    .filter(|s| !s.trim().is_empty())
                    .or_else(|| if host.is_empty() { None } else { Some(host) })
                    .unwrap_or("Camera");
                serde_json::json!({
                    "id": inc.id,
                    "event_id": inc.event_id,
                    "created_at": inc.created_at,
                    "resolved_at": inc.resolved_at,
                    "observation": inc.observation,
                    "camera": name,
                    "host": if host.is_empty() { serde_json::Value::Null } else { serde_json::Value::String(host.to_owned()) },
                })
            })
            .collect();
        let _ = app
            .bridge
            .shared_incidents(Some(&serde_json::json!({ "incidents": payload_items })))
            .await;
    }
    *attempt = Some(Instant::now());
}

async fn incidents(State(app): State<App>) -> Json<Vec<Incident>> {
    let first_sync = app
        .bridge
        .incidents_sync
        .try_lock()
        .is_ok_and(|guard| guard.is_none());
    if first_sync {
        sync_shared_incidents(&app, true).await;
    } else {
        let bg = app.clone();
        tokio::spawn(async move {
            sync_shared_incidents(&bg, false).await;
        });
    }
    let mut merged: Vec<Incident> = list_incidents(&app.db);
    merged.extend(list_incidents(
        &app.root.join("data/logs/gpu-incidents.sqlite3"),
    ));
    merged.extend(app.shared_incidents.lock().unwrap().clone());
    for c in fetch_cloud_incidents(&app).await {
        merged.push(Incident {
            id: c.id,
            event_id: c.event_id,
            created_at: c.created_at,
            observation: if c.state == "CONFIRMED_FALL" {
                "fall_detected".into()
            } else {
                c.state.clone()
            },
            acknowledged_at: c.acknowledged_at,
            resolved_at: c.resolved_at,
            source_timestamp: c.confidence,
            camera: c.camera,
        });
    }
    let mut seen = std::collections::HashSet::new();
    merged.retain(|item| item.resolved_at.is_none() && seen.insert(item.id.clone()));
    merged.sort_by(|a, b| b.created_at.cmp(&a.created_at));
    merged.truncate(100);
    Json(merged)
}

async fn ack(State(app): State<App>, Path(id): Path<String>) -> Response {
    let resp = stamp_response(&app.db, &id, "acknowledged_at");
    if resp.status() == StatusCode::NOT_FOUND {
        let gpu = stamp_response(
            &app.root.join("data/logs/gpu-incidents.sqlite3"),
            &id,
            "acknowledged_at",
        );
        if gpu.status() != StatusCode::NOT_FOUND {
            return gpu;
        }
        if let Some(cloud) = &app.cloud {
            if cloud_stamp(cloud, &id, "acknowledged_at").await {
                return "ok".into_response();
            }
        }
    }
    resp
}

async fn resolve(State(app): State<App>, Path(id): Path<String>) -> Response {
    let resp = stamp_response(&app.db, &id, "resolved_at");
    let gpu = if resp.status() == StatusCode::NOT_FOUND {
        stamp_response(
            &app.root.join("data/logs/gpu-incidents.sqlite3"),
            &id,
            "resolved_at",
        )
    } else {
        StatusCode::NOT_FOUND.into_response()
    };
    app.shared_incidents
        .lock()
        .unwrap()
        .retain(|item| item.id != id);
    let shared_ok = app.bridge.resolve_shared_incident(&id).await.is_ok();
    if resp.status().is_success() {
        return resp;
    }
    if gpu.status().is_success() {
        return gpu;
    }
    if shared_ok {
        return "ok".into_response();
    }
    if let Some(cloud) = &app.cloud {
        if cloud_stamp(cloud, &id, "resolved_at").await {
            return "ok".into_response();
        }
    }
    if resp.status() == StatusCode::NOT_FOUND {
        gpu
    } else {
        resp
    }
}

async fn health(State(app): State<App>) -> Json<Health> {
    Json(read_health(&app.db))
}

fn pending_cameras_file(app: &App) -> PathBuf {
    app.root.join("data/logs/pending-shared-cameras.json")
}

fn shared_camera_payload(cams: &[Camera]) -> serde_json::Value {
    let list: Vec<SharedCamera> = cams.iter().map(SharedCamera::from).collect();
    serde_json::json!({ "cameras": list })
}

fn apply_shared_cameras(app: &App, value: &serde_json::Value) {
    let Ok(incoming) = serde_json::from_value::<Vec<SharedCamera>>(value["cameras"].clone()) else {
        return;
    };
    let next_cams: Vec<Camera> = incoming.into_iter().map(Camera::from).collect();
    let (changed, removed_hosts) = {
        let mut guard = app.cameras.lock().unwrap();
        let current_shared: Vec<SharedCamera> = guard.iter().map(SharedCamera::from).collect();
        let next_shared: Vec<SharedCamera> = next_cams.iter().map(SharedCamera::from).collect();
        if current_shared == next_shared {
            (false, vec![])
        } else {
            let next_hosts: std::collections::HashSet<&str> =
                next_cams.iter().map(|c| c.host.as_str()).collect();
            let removed: Vec<String> = guard
                .iter()
                .filter(|c| !next_hosts.contains(c.host.as_str()))
                .map(|c| c.host.clone())
                .collect();
            *guard = next_cams.clone();
            (true, removed)
        }
    };
    if changed {
        for host in removed_hosts {
            app.streams.stop(&host);
        }
        save_cameras_db(&app.db, &next_cams);
    }
}

async fn push_shared_cameras(app: &App) {
    let _guard = app.bridge.cameras_sync.lock().await;
    let payload = {
        let list = app.cameras.lock().unwrap();
        shared_camera_payload(&list)
    };
    let path = pending_cameras_file(app);
    match app.bridge.shared_cameras(Some(&payload)).await {
        Ok(_) => {
            let _ = std::fs::remove_file(path);
        }
        Err(()) => {
            let tmp = path.with_extension(format!("{}.tmp", uuid::Uuid::new_v4()));
            if std::fs::write(&tmp, payload.to_string()).is_ok() {
                let _ = std::fs::rename(&tmp, path);
            }
        }
    }
}

async fn sync_shared_cameras(app: &App, force: bool) {
    let mut attempt = match app.bridge.cameras_sync.try_lock() {
        Ok(guard) => guard,
        Err(_) => return,
    };
    if !force && attempt.is_some_and(|at| at.elapsed() < Duration::from_secs(15)) {
        return;
    }
    let path = pending_cameras_file(app);
    if let Ok(bytes) = std::fs::read(&path) {
        if let Ok(pending) = serde_json::from_slice::<serde_json::Value>(&bytes) {
            if app.bridge.shared_cameras(Some(&pending)).await.is_ok() {
                let _ = std::fs::remove_file(path);
                *attempt = Some(Instant::now());
            }
        }
        return;
    }
    match app.bridge.shared_cameras(None).await {
        Ok((true, Some(value))) => {
            apply_shared_cameras(app, &value);
            *attempt = Some(Instant::now());
        }
        Ok((false, _)) => {
            let payload = {
                let list = app.cameras.lock().unwrap();
                if list.is_empty() { None } else { Some(shared_camera_payload(&list)) }
            };
            if let Some(payload) = payload {
                if app.bridge.shared_cameras(Some(&payload)).await.is_ok() {
                    *attempt = Some(Instant::now());
                }
            } else {
                *attempt = Some(Instant::now());
            }
        }
        _ => {}
    }
}

async fn cameras(State(app): State<App>) -> Json<Vec<serde_json::Value>> {
    let first_sync = app
        .bridge
        .cameras_sync
        .try_lock()
        .is_ok_and(|guard| guard.is_none());
    if first_sync {
        sync_shared_cameras(&app, true).await;
    } else {
        let bg = app.clone();
        tokio::spawn(async move {
            sync_shared_cameras(&bg, false).await;
        });
    }
    let mut list = app.cameras.lock().unwrap().clone();
    for cam in list.iter_mut() {
        cam.status = Some(if gpu_source::direct(&app.root,&cam.host,true) {"live".to_owned()}
                          else {app.streams.state_for(&cam.host).as_str().to_string()});
    }
    let remote = app.bridge.cameras().await;
    let own_ip = local_ipv4().and_then(|ip| ip.parse::<std::net::Ipv4Addr>().ok());
    let preferred_lan: std::collections::HashSet<_> = list.iter()
        .filter(|camera| {
            let nearby = own_ip.zip(camera.host.parse::<std::net::Ipv4Addr>().ok()).is_some_and(|(own,device)|
                own.octets()[..3] == device.octets()[..3]);
            camera.status.as_deref() == Some("live") || (nearby && camera.status.as_deref() != Some("down"))
        })
        .filter_map(|camera| camera.bridge_id.clone()).collect();
    let mut values: Vec<serde_json::Value> = list
        .into_iter()
        .filter(|local| local.bridge_id.as_ref().is_none_or(|id|
            preferred_lan.contains(id) || !remote.iter().any(|camera| &camera.id == id)))
        .map(|camera| serde_json::to_value(camera).unwrap())
        .collect();
    for camera in remote.into_iter().filter(|camera| !preferred_lan.contains(&camera.id)) {
        let host=camera.host();
        values.push(serde_json::json!({"name":camera.name,"host":host,"role":"remote","provider":"bridge","status":if gpu_source::direct(&app.root,&host,true) {"live"} else {app.streams.state_for(&host).as_str()}}));
    }
    Json(values)
}

#[derive(Deserialize)]
struct AddCamera {
    host: String,
    name: Option<String>,
    user: Option<String>,
    pass: Option<String>,
    serial: Option<String>,
}

async fn scan_cameras(State(app): State<App>) -> Json<Vec<String>> {
    let subnet = tokio::task::spawn_blocking(local_ipv4)
        .await
        .ok()
        .flatten()
        .and_then(|ip| {
            let parts: Vec<&str> = ip.split('.').collect();
            (parts.len() == 4).then(|| format!("{}.{}.{}.", parts[0], parts[1], parts[2]))
        });
    match subnet {
        Some(subnet) => {
            let found = tokio::task::spawn_blocking(move || scan_rtsp(&subnet)).await.unwrap_or_default();
            let cameras = app.cameras.lock().unwrap();
            Json(found.into_iter().filter(|host| !cameras.iter().any(|camera| &camera.host == host)).collect())
        },
        None => Json(vec![]),
    }
}

#[derive(Deserialize)]
struct RenameCamera {
    host: String,
    name: String,
}

#[derive(Deserialize)]
struct DeleteCamera {
    host: String,
}

async fn stream_view(
    State(app): State<App>,
    Path(host): Path<String>,
    axum::extract::ConnectInfo(_peer): axum::extract::ConnectInfo<SocketAddr>,
    _headers: axum::http::HeaderMap,
) -> Response {
    let Some(python) = app.python.clone() else {
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            "Thiếu Python runtime (.venv) để mở luồng camera.",
        )
            .into_response();
    };
    let (url, found) = if bridge::is_remote(&host) {
        match app.bridge.resolve(&host).await {Ok(url)=>(url,true),Err(error)=>return (StatusCode::UNPROCESSABLE_ENTITY,error).into_response()}
    } else {
        let list = app.cameras.lock().unwrap();
        match list.iter().find(|c| c.host == host) {
            Some(cam) => {
                let (Some(user), Some(pass)) = (cam.user.clone(), cam.pass.clone()) else {
                    return (
                        StatusCode::CONFLICT,
                        "Camera chưa có thông tin đăng nhập — kết nối lại.",
                    )
                        .into_response();
                };
                let path = cam.stream_path.clone().unwrap_or_else(|| "/".to_string());
                (rtsp::build_stream_url(&host, &user, &pass, &path), true)
            }
            None => (String::new(), false),
        }
    };
    if !found {
        return (StatusCode::NOT_FOUND, "Không tìm thấy camera.").into_response();
    }
    let script = std::env::temp_dir().join("fallguard_stream_camera.py");
    let Some(rx) = app.streams.subscribe(&host, &url, &python, &script) else {
        return (
            StatusCode::INTERNAL_SERVER_ERROR,
            "Không khởi động được luồng.",
        )
            .into_response();
    };
    let frames = futures::stream::unfold((rx, true), |(mut rx, is_first)| async move {
        let deadline = tokio::time::Instant::now() + Duration::from_secs(if is_first { 24 } else { 16 });
        loop {
            match tokio::time::timeout_at(deadline, rx.recv()).await {
                Ok(Ok(mut frame)) => {
                     
                    for _ in 0..4 {
                        match rx.try_recv() {
                            Ok(newest) => frame = newest,
                            Err(tokio::sync::broadcast::error::TryRecvError::Lagged(_)) => continue,
                            Err(_) => break,
                        }
                    }
                    let sep = if is_first { "" } else { "\r\n" };
                    let head = format!(
                        "{sep}--{STREAM_BOUNDARY}\r\nContent-Type: image/jpeg\r\nContent-Length: {}\r\n\r\n",
                        frame.len()
                    );
                    let mut out = head.into_bytes();
                    out.extend_from_slice(&frame);
                    return Some((Ok::<Bytes, std::io::Error>(Bytes::from(out)), (rx, false)));
                }
                Ok(Err(tokio::sync::broadcast::error::RecvError::Lagged(_))) => continue,
                _ => return None,
            }
        }
    });
    let body = frames;
    Response::builder()
        .header(
            header::CONTENT_TYPE,
            format!("multipart/x-mixed-replace; boundary={STREAM_BOUNDARY}"),
        )
        .header(header::CACHE_CONTROL, "no-store")
        .body(Body::from_stream(body))
        .unwrap()
}

async fn add_camera(State(app): State<App>, Json(payload): Json<AddCamera>) -> Response {
    let host = payload.host.trim().to_string();
    if host.is_empty() {
        return (StatusCode::BAD_REQUEST, "Thiếu địa chỉ IP camera.").into_response();
    }
    let serial = match payload.serial.as_deref().map(str::trim).filter(|s| !s.is_empty()).map(imou::qr::serial).transpose() {
        Ok(serial) => serial,
        Err(error) => return (StatusCode::BAD_REQUEST,error).into_response(),
    };
    let user = payload
        .user
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    let pass = payload
        .pass
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    let (Some(user), Some(pass)) = (user, pass) else {
        return (
            StatusCode::BAD_REQUEST,
            "Cần tên đăng nhập và mật khẩu camera để kết nối.",
        )
            .into_response();
    };
    let duplicate = {
        let list = app.cameras.lock().unwrap();
        list.iter().any(|c| c.host == host)
    };
    if duplicate {
        return (StatusCode::CONFLICT, "Camera này đã có trong danh sách.").into_response();
    }
    let probe_host = host.clone();
    let probe_user = user.clone();
    let probe_pass = pass.clone();
    let probe = tokio::task::spawn_blocking(move || {
        rtsp::probe_camera(&probe_host, &probe_user, &probe_pass)
    })
    .await
    .unwrap_or(rtsp::ProbeOutcome::Unreachable);
    let stream_path = match probe {
        rtsp::ProbeOutcome::Ok(path) => path,
        rtsp::ProbeOutcome::AuthFailed => {
            return (
                StatusCode::UNAUTHORIZED,
                "Sai tên đăng nhập hoặc mật khẩu camera.",
            )
                .into_response();
        }
        rtsp::ProbeOutcome::Unreachable => {
            return (
                StatusCode::BAD_GATEWAY,
                "Không kết nối được camera — kiểm tra IP và đảm bảo cùng mạng LAN.".to_string(),
            )
                .into_response();
        }
        rtsp::ProbeOutcome::NoStream => {
            return (
                StatusCode::UNPROCESSABLE_ENTITY,
                "Kết nối được camera nhưng không tìm thấy luồng RTSP.",
            )
                .into_response();
        }
    };
    let position = app.cameras.lock().unwrap().len();
    let name = payload
        .name
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| format!("Camera {}", position + 1));
    let role = if position == 0 { "main" } else { "secondary" }.to_string();
    let cam = Camera {
        name: name.clone(),
        host: host.clone(),
        role,
        user: Some(user.clone()),
        pass: Some(pass.clone()),
        stream_path: Some(stream_path),
        bridge_id: None,
        status: None,
    };
    if let Some(cloud) = &app.cloud {
        if let Err(e) = cloud.upsert(&cam, position).await {
            return (StatusCode::BAD_GATEWAY, format!("Lưu camera thất bại: {e}")).into_response();
        }
    }
    let list = {
        let mut list = app.cameras.lock().unwrap();
        if list.iter().any(|camera| camera.host == host) {
            return (StatusCode::CONFLICT, "Camera này đã có trong danh sách.").into_response();
        }
        list.push(cam);
        list.clone()
    };
    save_cameras_db(&app.db, &list);
    let remote = if let Some(serial) = serial {
        match app.bridge.connect_named(&serial, &pass, Some(&name)).await {
            Ok(camera) => {
                let mut list = app.cameras.lock().unwrap();
                if let Some(local) = list.iter_mut().find(|local| local.host == host) {
                    local.bridge_id = Some(camera.id);
                    save_cameras_db(&app.db, &list);
                }
                "Đã thêm camera LAN và kích hoạt xem từ xa"
            }
            Err(_) => "Đã thêm camera LAN. Kiểm tra P2P hoặc mật khẩu để kích hoạt xem từ xa.",
        }
    } else {
        "Đã thêm camera LAN"
    };
    push_shared_cameras(&app).await;
    Json(serde_json::json!({"message":remote})).into_response()
}

async fn rename_camera(State(app): State<App>, Json(payload): Json<RenameCamera>) -> Response {
    let host = payload.host.trim().to_string();
    let name = payload.name.trim().to_string();
    if name.is_empty() {
        return (StatusCode::BAD_REQUEST, "Tên camera không được để trống.").into_response();
    }
    if bridge::is_remote(&host) {
        return match app.bridge.rename(&host, &name).await {
            Ok(()) => {
                if let Some(target_id) = host.strip_prefix("bridge-") {
                    let updated = {
                        let mut list = app.cameras.lock().unwrap();
                        if let Some(cam) = list.iter_mut().find(|c| c.bridge_id.as_deref() == Some(target_id)) {
                            cam.name = name;
                            Some(list.clone())
                        } else {
                            None
                        }
                    };
                    if let Some(list) = updated {
                        save_cameras_db(&app.db, &list);
                        push_shared_cameras(&app).await;
                    }
                }
                Json(serde_json::json!({"ok":true})).into_response()
            }
            Err(error) => (StatusCode::UNPROCESSABLE_ENTITY, error).into_response(),
        };
    }
    let exists = {
        let list = app.cameras.lock().unwrap();
        list.iter().any(|c| c.host == host)
    };
    if !exists {
        return (StatusCode::NOT_FOUND, "Không tìm thấy camera.").into_response();
    }
    if let Some(cloud) = &app.cloud {
        if let Err(e) = cloud.rename(&host, &name).await {
            return (StatusCode::BAD_GATEWAY, format!("Đổi tên thất bại: {e}")).into_response();
        }
    }
    let list = {
        let mut list = app.cameras.lock().unwrap();
        if let Some(cam) = list.iter_mut().find(|c| c.host == host) {
            cam.name = name;
        }
        list.clone()
    };
    save_cameras_db(&app.db, &list);
    push_shared_cameras(&app).await;
    Json(list).into_response()
}

async fn delete_camera(State(app): State<App>, Json(payload): Json<DeleteCamera>) -> Response {
    let host = payload.host.trim().to_string();
    if bridge::is_remote(&host) {
        app.streams.stop(&host);
        return match app.bridge.remove(&host).await {
            Ok(()) => {
                if let Some(target_id) = host.strip_prefix("bridge-") {
                    let removed = {
                        let mut list = app.cameras.lock().unwrap();
                        let before = list.len();
                        list.retain(|c| c.bridge_id.as_deref() != Some(target_id));
                        if list.len() != before {
                            if let Some(first) = list.first_mut() {
                                first.role = "main".to_string();
                            }
                            Some(list.clone())
                        } else {
                            None
                        }
                    };
                    if let Some(list) = removed {
                        save_cameras_db(&app.db, &list);
                        push_shared_cameras(&app).await;
                    }
                }
                Json(serde_json::json!({"ok":true})).into_response()
            }
            Err(error) => (StatusCode::UNPROCESSABLE_ENTITY, error).into_response(),
        };
    }
    let exists = {
        let list = app.cameras.lock().unwrap();
        list.iter().any(|c| c.host == host)
    };
    if !exists {
        return (StatusCode::NOT_FOUND, "Không tìm thấy camera.").into_response();
    }
    if let Some(cloud) = &app.cloud {
        if let Err(e) = cloud.remove(&host).await {
            return (StatusCode::BAD_GATEWAY, format!("Xóa camera thất bại: {e}")).into_response();
        }
    }
    app.streams.stop(&host);
    let list = {
        let mut list = app.cameras.lock().unwrap();
        list.retain(|c| c.host != host);
        if let Some(first) = list.first_mut() {
            first.role = "main".to_string();
        }
        list.clone()
    };
    save_cameras_db(&app.db, &list);
    push_shared_cameras(&app).await;
    Json(list).into_response()
}

fn update_env_file(path: &PathBuf, key: &str, value: &str) {
    let Ok(content) = std::fs::read_to_string(path) else {
        return;
    };
    let mut lines: Vec<String> = content.lines().map(|s| s.to_string()).collect();
    let mut found = false;
    let prefix = format!("{key}=");
    for line in lines.iter_mut() {
        if line.trim().starts_with(&prefix) {
            *line = format!("{key}={value}");
            found = true;
        }
    }
    if !found {
        lines.push(format!("{key}={value}"));
    }
    let _ = std::fs::write(path, lines.join("\n") + "\n");
}

fn engine_running(app: &App) -> bool {
    let mut guard = app.engine.lock().unwrap();
    match guard.as_mut() {
        Some(child) => match child.try_wait() {
            Ok(Some(_)) => {
                *guard = None;
                false
            }
            Ok(None) => true,
            Err(_) => {
                *guard = None;
                false
            }
        },
        None => false,
    }
}

async fn engine_status(State(app): State<App>) -> Json<serde_json::Value> {
    Json(serde_json::json!({ "running": engine_running(&app) }))
}

#[derive(Deserialize)]
struct EngineStart {
    video: Option<String>,
}

async fn engine_start(State(app): State<App>, payload: Option<Json<EngineStart>>) -> Response {
    if engine_running(&app) {
        return (StatusCode::CONFLICT, "AI đang chạy rồi.").into_response();
    }
    let Some(python) = app.python.clone() else {
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            "Thiếu Python runtime (.venv).",
        )
            .into_response();
    };
    let video = payload
        .and_then(|Json(p)| p.video)
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    let mut args = vec![
        app.source_root
            .join("main.py")
            .to_string_lossy()
            .to_string(),
        "--ai".to_string(),
        "--record-events".to_string(),
        "--headless".to_string(),
        "--preview-out".to_string(),
        app.root
            .join("data/logs/preview.jpg")
            .to_string_lossy()
            .to_string(),
        "--event-dir".to_string(),
        app.root.join("data/events").to_string_lossy().to_string(),
    ];
    let mut envs: Vec<(String, String)> = Vec::new();
    let source_label;
    if let Some(video) = &video {
        let path = app.root.join(video).canonicalize().ok();
        let allowed = app.root.join("data/videos").canonicalize().ok();
        if !matches!((&path,&allowed),(Some(p),Some(a)) if p.starts_with(a) && p.is_file()) {
            return (
                StatusCode::BAD_REQUEST,
                format!("Không tìm thấy video: {video}"),
            )
                .into_response();
        }
        args.push("--video".to_string());
        args.push(path.unwrap().to_string_lossy().to_string());
        source_label = format!("video {video}");
    } else {
        let cam = {
            let list = app.cameras.lock().unwrap();
            list.first().cloned()
        };
        let Some(cam) = cam else {
            return (StatusCode::BAD_REQUEST, "Kết nối camera trước khi bật AI.").into_response();
        };
        let (Some(user), Some(pass)) = (cam.user.clone(), cam.pass.clone()) else {
            return (
                StatusCode::CONFLICT,
                "Camera chưa có thông tin đăng nhập — kết nối lại.",
            )
                .into_response();
        };
        let health = read_health(&app.db);
        if health.state == "ANALYZING" && health.healthy {
            return (
                StatusCode::CONFLICT,
                "AI đang chạy từ một phiên khác (terminal). Dừng phiên đó trước.",
            )
                .into_response();
        }
        update_env_file(&app.root.join(".env"), "CAMERA_HOST", &cam.host);
        envs = vec![
            ("CAMERA_HOST".to_string(), cam.host.clone()),
            ("CAMERA_PORT".to_string(), "554".to_string()),
            ("CAMERA_USER".to_string(), user),
            ("CAMERA_PASSWORD".to_string(), pass),
            ("CAMERA_CHANNEL".to_string(), "1".to_string()),
            ("CAMERA_SUBTYPE".to_string(), "0".to_string()),
            ("RTSP_TRANSPORT".to_string(), "tcp".to_string()),
        ];
        source_label = format!("camera {}", cam.host);
    }
    let _ = std::fs::create_dir_all(app.root.join("data/logs"));
    let log_open = || {
        std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(app.root.join("data/logs/engine.log"))
    };
    let (Ok(out_file), Ok(err_file)) = (log_open(), log_open()) else {
        return (
            StatusCode::INTERNAL_SERVER_ERROR,
            "Không mở được log engine.",
        )
            .into_response();
    };
    let mut cmd = Command::new(&python);
    cmd.current_dir(&app.source_root)
        .args(&args)
        .env("LOG_DIR", app.root.join("data/logs"));
    for (key, value) in &envs {
        cmd.env(key, value);
    }
    cmd.stdout(Stdio::from(out_file))
        .stderr(Stdio::from(err_file))
        .kill_on_drop(true)
        .creation_flags(0x0800_0000);
    match cmd.spawn() {
        Ok(child) => {
            let pid = child
                .id()
                .map(|p| p.to_string())
                .unwrap_or_else(|| "?".into());
            println!("AI engine khởi động cho {source_label} (pid {pid})");
            *app.engine.lock().unwrap() = Some(child);
            "AI đã bật — đang khởi động mô hình…".into_response()
        }
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("Không khởi động được AI: {e}"),
        )
            .into_response(),
    }
}

async fn engine_stop(State(app): State<App>) -> Response {
    let child = app.engine.lock().unwrap().take();
    match child {
        Some(mut child) => {
            let _ = child.kill().await;
            println!("AI engine đã dừng qua dashboard");
            "AI đã dừng.".into_response()
        }
        None => (StatusCode::CONFLICT, "AI không chạy từ dashboard.").into_response(),
    }
}

fn tcp_open(host: &str, port: u16, timeout: Duration) -> bool {
    match format!("{host}:{port}").parse::<SocketAddr>() {
        Ok(addr) => TcpStream::connect_timeout(&addr, timeout).is_ok(),
        Err(_) => false,
    }
}

async fn engine_preview(State(app): State<App>) -> Response {
    let path = app.root.join("data/logs/preview.jpg");
    let fresh = std::fs::metadata(&path)
        .ok()
        .and_then(|meta| meta.modified().ok())
        .and_then(|modified| modified.elapsed().ok())
        .map(|age| age <= Duration::from_secs(8))
        .unwrap_or(false);
    if !fresh {
        return (StatusCode::NOT_FOUND, "Chưa có frame AI.").into_response();
    }
    match std::fs::read(&path) {
        Ok(bytes) => (
            [
                (header::CONTENT_TYPE, "image/jpeg"),
                (header::CACHE_CONTROL, "no-store"),
            ],
            bytes,
        )
            .into_response(),
        Err(_) => (StatusCode::NOT_FOUND, "Chưa có frame AI.").into_response(),
    }
}

async fn engine_preview_stream(State(app): State<App>) -> Response {
    let path = app.root.join("data/logs/preview.jpg");
    let stream = futures::stream::unfold(
        (path, None::<std::time::SystemTime>),
        |(path, last)| async move {
            loop {
                tokio::time::sleep(Duration::from_millis(60)).await;
                let Ok(meta) = std::fs::metadata(&path) else {
                    continue;
                };
                let Ok(modified) = meta.modified() else {
                    continue;
                };
                if modified.elapsed().unwrap_or(Duration::from_secs(999)) > Duration::from_secs(10)
                {
                    return None;
                }
                if last == Some(modified) {
                    continue;
                }
                let Ok(bytes) = std::fs::read(&path) else {
                    continue;
                };
                if bytes.len() < 512 {
                    continue;
                }
                let head = format!(
                "\r\n--{STREAM_BOUNDARY}\r\nContent-Type: image/jpeg\r\nContent-Length: {}\r\n\r\n",
                bytes.len()
            );
                let mut chunk = head.into_bytes();
                chunk.extend_from_slice(&bytes);
                return Some((
                    Ok::<Bytes, std::io::Error>(Bytes::from(chunk)),
                    (path.clone(), Some(modified)),
                ));
            }
        },
    );
    Response::builder()
        .header(
            header::CONTENT_TYPE,
            format!("multipart/x-mixed-replace; boundary={STREAM_BOUNDARY}"),
        )
        .header(header::CACHE_CONTROL, "no-store")
        .body(Body::from_stream(stream))
        .unwrap()
}

async fn relay_annotated_cam(State(app): State<App>, Path(host): Path<String>) -> Response {
    static CLIENT: std::sync::OnceLock<reqwest::Client> = std::sync::OnceLock::new();
    let client = CLIENT.get_or_init(|| reqwest::Client::builder()
        .connect_timeout(Duration::from_secs(2))
        .read_timeout(Duration::from_secs(12))
        .build().unwrap());
    let upstream = client
        .get(format!("http://127.0.0.1:{}/annotated.mjpeg", app.relay_port))
        .query(&[("token", &app.relay_token), ("camera", &host)])
        .send().await;
    let Ok(upstream) = upstream else { return StatusCode::SERVICE_UNAVAILABLE.into_response(); };
    if !upstream.status().is_success() {
        return upstream.status().into_response();
    }
    Response::builder()
        .header(header::CONTENT_TYPE, format!("multipart/x-mixed-replace; boundary={STREAM_BOUNDARY}"))
        .header(header::CACHE_CONTROL, "no-store")
        .header("X-Accel-Buffering", "no")
        .body(Body::from_stream(upstream.bytes_stream()))
        .unwrap()
}

fn main() {
    native::launch();
}

async fn run_server(root: PathBuf, ready: std::sync::mpsc::Sender<Result<(), String>>) {
    let _ = std::fs::create_dir_all(root.join("data/logs"));
    let app = build_app(root.clone(), root.clone(), None, 8082, identity::random()).await;
    let identity = match identity::Identity::new(app.clone()) {
        Ok(value) => value,
        Err(error) => {
            let _ = ready.send(Err(error));
            return;
        }
    };
    let listener = match tokio::net::TcpListener::bind(SocketAddr::from(([0, 0, 0, 0], 8080))).await
    {
        Ok(listener) => listener,
        Err(error) => {
            let _ = ready.send(Err(format!("Không mở được dịch vụ FallGuard: {error}")));
            return;
        }
    };
    println!("FallGuard desktop → http://localhost:8080");
    println!("incidents db: {}", app.db.display());
    let router = Router::new()
        .route("/", get(index))
        .route(
            "/static/auth.css",
            get(|| async {
                (
                    [(header::CONTENT_TYPE, "text/css; charset=utf-8")],
                    include_str!("static/auth.css"),
                )
            }),
        )
        .route(
            "/static/auth.js",
            get(|| async {
                (
                    [(
                        header::CONTENT_TYPE,
                        "application/javascript; charset=utf-8",
                    )],
                    include_str!("static/auth.js"),
                )
            }),
        )
        .route("/static/style.css", get(style_css))
        .route("/static/app.js", get(app_js))
        .route("/static/media.js", get(web_media_js))
        .route("/static/connections.js", get(web_connections_js))
        .route("/static/settings.js", get(web_settings_js))
        .route("/static/pc-parity.css", get(pc_parity_css))
        .merge(branding::router())
        .merge(cloud_hub::router())
        .merge(gpu_source::router())
        .route("/api/incidents", get(incidents))
        .route("/api/health", get(health))
        .route("/api/cameras", get(cameras))
        .route("/api/cameras/scan", post(scan_cameras))
        .route("/api/cameras/add", post(add_camera))
        .route("/api/cameras/check", post(camera_check::check))
        .route("/api/cameras/rename", post(rename_camera))
        .route("/api/cameras/delete", post(delete_camera))
        .route("/api/stream/{host}", get(stream_view))
        .route("/api/engine/start", post(engine_start))
        .route("/api/engine/stop", post(engine_stop))
        .route("/api/engine/status", get(engine_status))
        .route("/api/engine-preview", get(engine_preview))
        .route("/api/engine-preview.mjpeg", get(engine_preview_stream))
        .route("/api/cloud-status", get(cloud_status))
        .route("/api/cloud-toggle", post(cloud_toggle))
        .route(
            "/api/videos",
            any(video_api).layer(DefaultBodyLimit::disable()),
        )
        .route(
            "/api/videos/{id}",
            any(video_api).layer(DefaultBodyLimit::disable()),
        )
        .route("/api/videos/{id}/content", any(video_api))
        .route("/api/gpu-events", get(gpu_events))
        .route("/api/latest/{host}", get(latest_frame))
        .route("/api/annotated/{host}", get(annotated_frame))
        .route("/api/relay-annotated/{host}", get(relay_annotated_cam))
        .route("/api/incidents/{id}/ack", post(ack))
        .route("/api/incidents/{id}/resolve", post(resolve))
        .merge(imou::routes::router())
        .merge(bridge::router())
        .merge(ui_settings::router())
        .with_state(app)
        .merge(identity::router(identity.clone()))
        .layer(axum::middleware::from_fn_with_state(
            identity,
            identity::gate,
        ))
        .layer(axum::middleware::from_fn(identity::security));
    let _ = ready.send(Ok(()));
    if let Err(error) = axum::serve(
        listener,
        router.into_make_service_with_connect_info::<SocketAddr>(),
    )
    .await
    {
        eprintln!("FallGuard server: {error}");
    }
}

async fn build_app(
    root: PathBuf,
    source_root: PathBuf,
    account_id: Option<String>,
    relay_port: u16,
    relay_token: String,
) -> App {
    let _ = std::fs::create_dir_all(root.join("data/logs"));
    let db = root.join("data/logs/incidents.sqlite3");
    let local = load_cameras_db(&db);
    let python = resolve_python(&source_root);
    let bridge=bridge::Service::new(&source_root);
    App {
        root,
        source_root,
        account_id,
        relay_port,
        relay_token,
        relay_child: Arc::new(Mutex::new(None)),
        #[cfg(windows)]
        relay_job: Default::default(),
        db,
        cameras: Arc::new(Mutex::new(local)),
        streams: StreamManager::new(),
        python,
        cloud: None,
        engine: Arc::new(Mutex::new(None)),
        bridge,
        shared_incidents: Default::default(),
        auth_checks: Default::default(),
    }
}
async fn account_app(template: &App, root: PathBuf, id: String) -> Result<App, String> {
    let (port, relay_secret) = account_relay_identity(&root, root == template.source_root)?;
    let app = build_app(
        root,
        template.source_root.clone(),
        Some(id),
        port,
        relay_secret,
    )
    .await;
    let script = std::env::temp_dir().join("fallguard_stream_camera.py");
    std::fs::write(script, STREAM_CAMERA_PY).map_err(|_| "Cannot prepare camera reader")?;
    if let Some(python) = &app.python {
        let log = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(app.root.join("data/logs/native-relay.log"))
            .map_err(|_| "Cannot open relay log")?;
        let mut cmd = Command::new(python);
        cmd.arg("-u")
            .arg(app.source_root.join("cloud_relay.py"))
            .current_dir(&app.source_root)
            .env("FG_DATA_ROOT", &app.root)
            .env("RELAY_PORT", port.to_string())
            .env("RELAY_TOKEN", &app.relay_token)
            .stdout(log.try_clone().map_err(|_| "Cannot clone relay log")?)
            .stderr(log)
            .kill_on_drop(true);
        #[cfg(windows)]
        cmd.creation_flags(0x0800_0000);
        let child = cmd.spawn().map_err(|_| "Cannot start relay")?;
        #[cfg(windows)]
        if let Some(raw) = child.raw_handle() {
            *app.relay_job.lock().unwrap() = process_job::ChildJob::attach(raw);
        }
        *app.relay_child.lock().unwrap() = Some(child);
    }
    if app.root == app.source_root {
        let source = app.source_root.clone();
        let id = app.account_id.clone().unwrap();
        tokio::task::spawn_blocking(move || {
            if let Some(Ok(hub)) = cloud_hub::Hub::load(&source) {
                hub.request(
                    "POST",
                    "/api/accounts/adopt",
                    Some(&serde_json::json!({"account_id":id})),
                )
                .map(|_| ())
            } else {
                Ok(())
            }
        })
        .await
        .map_err(|_| "Cannot restore integrations")?
        .map_err(|_| "Cannot restore integrations")?;
    }
    start_background(app.clone());
    Ok(app)
}
fn account_relay_identity(root: &std::path::Path, legacy: bool) -> Result<(u16, String), String> {
    let directory = root.join("data/logs");
    std::fs::create_dir_all(&directory).map_err(|_| "Cannot create account data")?;
    let file = directory.join("gpu-identity.bin");
    if let Ok(bytes) = std::fs::read(&file) {
        let decoded = imou::vault(&bytes, true)?;
        let saved: (u16, String) =
            serde_json::from_slice(&decoded).map_err(|_| "Invalid account relay configuration")?;
        if saved.0 < 1024 || saved.1.len() != 43 {
            return Err("Invalid account relay configuration".into());
        }
        return Ok(saved);
    }
    let listener = std::net::TcpListener::bind(if legacy {
        "127.0.0.1:8082"
    } else {
        "127.0.0.1:0"
    })
    .map_err(|_| "Account relay port is already in use")?;
    let saved = (
        listener
            .local_addr()
            .map_err(|_| "No account relay port")?
            .port(),
        identity::random(),
    );
    let bytes = imou::vault(
        &serde_json::to_vec(&saved).map_err(|_| "Cannot save relay configuration")?,
        false,
    )?;
    std::fs::write(file, bytes).map_err(|_| "Cannot save relay configuration")?;
    Ok(saved)
}
fn start_background(app: App) {
    cloud_hub::start_account_dispatcher(app.clone());
    {
        let mgr = app.streams.clone();
        tokio::spawn(async move {
            let mut ticker = tokio::time::interval(Duration::from_secs(10));
            ticker.tick().await;
            loop {
                ticker.tick().await;
                mgr.sweep();
            }
        });
    }
    {
        let heal = app.clone();
        tokio::spawn(async move {
            let mut last_scan: Option<Instant> = None;
            loop {
                tokio::time::sleep(Duration::from_secs(10)).await;
                let cams: Vec<_> = heal
                    .cameras
                    .lock()
                    .unwrap()
                    .iter()
                    .filter(|c| c.user.is_some() && c.pass.is_some())
                    .cloned()
                    .collect();
                if cams.is_empty() {
                    continue;
                }
                let mut stale = vec![];
                for cam in &cams {
                    let host = cam.host.clone();
                    let ok = tokio::task::spawn_blocking(move || {
                        tcp_open(&host, 554, Duration::from_millis(800))
                    })
                    .await
                    .unwrap_or(false);
                    if !ok {
                        stale.push(cam.clone());
                    }
                }
                if stale.is_empty() {
                    last_scan = None;
                    continue;
                }
                if let Some(t) = last_scan {
                    if t.elapsed() < Duration::from_secs(45) {
                        continue;
                    }
                }
                last_scan = Some(Instant::now());
                println!("Tự heal: {} camera mất kết nối — quét LAN…", stale.len());
                let known: Vec<String> = cams.iter().map(|c| c.host.clone()).collect();
                let subnet = tokio::task::spawn_blocking(|| {
                    local_ipv4().and_then(|ip| {
                        let parts: Vec<&str> = ip.split('.').collect();
                        (parts.len() == 4)
                            .then(|| format!("{}.{}.{}.", parts[0], parts[1], parts[2]))
                    })
                })
                .await
                .ok()
                .flatten();
                let Some(subnet) = subnet else { continue };
                let candidates: Vec<String> = tokio::task::spawn_blocking(move || {
                    scan_rtsp(&subnet)
                        .into_iter()
                        .filter(|h| !known.contains(h))
                        .collect()
                })
                .await
                .unwrap_or_default();
                if candidates.is_empty() {
                    println!("Tự heal: không thấy thiết bị RTSP mới trên LAN.");
                    continue;
                }
                for cam in stale {
                    let mut rebound: Option<String> = None;
                    for cand in &candidates {
                        let (Some(user), Some(pass)) = (cam.user.clone(), cam.pass.clone()) else {
                            continue;
                        };
                        let path = cam.stream_path.clone().unwrap_or_else(|| "/".to_string());
                        let cand_host = cand.clone();
                        let ok = tokio::task::spawn_blocking(move || {
                            rtsp::check_path(&cand_host, &path, &user, &pass)
                        })
                        .await
                        .unwrap_or(false);
                        if ok {
                            rebound = Some(cand.clone());
                            break;
                        }
                    }
                    let Some(new_host) = rebound else { continue };
                    let (position, list) = {
                        let mut guard = heal.cameras.lock().unwrap();
                        if let Some(c) = guard.iter_mut().find(|c| c.host == cam.host) {
                            c.host = new_host.clone();
                        }
                        let pos = guard.iter().position(|c| c.host == new_host).unwrap_or(0);
                        (pos, guard.clone())
                    };
                    save_cameras_db(&heal.db, &list);
                    if let Some(cloud) = &heal.cloud {
                        if let Some(updated) = list.get(position).cloned() {
                            let _ = cloud.upsert(&updated, position).await;
                        }
                    }
                    if position == 0 {
                        update_env_file(&heal.root.join(".env"), "CAMERA_HOST", &new_host);
                    }
                    println!("Tự heal: camera {} → {} ✓", cam.host, new_host);
                }
            }
        });
    }
    {
        let keeper = app.clone();
        tokio::spawn(async move {
            let script = std::env::temp_dir().join("fallguard_stream_camera.py");
            let mut held: std::collections::HashMap<
                String,
                (String, tokio::sync::broadcast::Receiver<Vec<u8>>),
            > = std::collections::HashMap::new();
            loop {
                tokio::time::sleep(Duration::from_secs(2)).await;
                keeper.streams.set_quality(native::preferences::LocalSettings::load(&keeper.root).unwrap_or_default().quality);
                let Some(python) = keeper.python.clone() else {
                    tokio::time::sleep(Duration::from_secs(5)).await;
                    continue;
                };
                let mut targets: Vec<(String, String)> = {
                    let list = keeper.cameras.lock().unwrap();
                    list.iter()
                        .filter_map(|cam| {
                            let (Some(user), Some(pass)) = (cam.user.clone(), cam.pass.clone())
                            else {
                                return None;
                            };
                            let path = cam.stream_path.clone().unwrap_or_else(|| "/".to_string());
                            Some((
                                cam.host.clone(),
                                rtsp::build_stream_url(&cam.host, &user, &pass, &path),
                            ))
                        })
                        .collect()
                };
                for device in keeper.bridge.cameras().await {
                    let host=device.host();
                    if gpu_source::direct(&keeper.root,&host,false)
                        || !keeper.streams.preview_needed(&host,held.contains_key(&host)) {continue;}
                    if let Ok(url)=keeper.bridge.resolve(&host).await {targets.push((host,url));}
                }
                targets.retain(|(host,_)|!gpu_source::direct(&keeper.root,host,false)
                    && keeper.streams.preview_needed(host,held.contains_key(host)));
                let target_map: std::collections::HashMap<String, String> =
                    targets.iter().cloned().collect();
                held.retain(|host, (url, rx)| {
                    let keep =
                        !rx.is_closed() && target_map.get(host).map(|u| u == url).unwrap_or(false);
                    if !keep {
                        keeper.streams.stop(host);
                        println!("keeper drop stream {}", host);
                    }
                    keep
                });
                for (host, url) in &targets {
                    if held.contains_key(host) {
                        continue;
                    }
                    let Some(rx) = keeper.streams.subscribe(host, url, &python, &script) else {
                        continue;
                    };
                    println!("keeper giu stream cho {}", host);
                    held.insert(host.clone(), (url.clone(), rx));
                }
            }
        });
    }
}

async fn annotated_frame(State(app): State<App>, Path(host): Path<String>, headers: axum::http::HeaderMap) -> Response {
    match relay_client()
        .get(format!("http://127.0.0.1:{}/annotated.jpg", app.relay_port))
        .query(&[("camera", host), ("token", app.relay_token)])
        .header(header::IF_NONE_MATCH, headers.get(header::IF_NONE_MATCH).cloned().unwrap_or_else(|| "".parse().unwrap()))
        .send()
        .await
    {
        Ok(r) if r.status() == StatusCode::NOT_MODIFIED => StatusCode::NOT_MODIFIED.into_response(),
        Ok(r) if r.status().is_success() => {
            let seq = r.headers().get("x-ann-seq").cloned();
            match r.bytes().await {
                Ok(b) => {
                    let mut out = Response::new(Body::from(b));
                    out.headers_mut()
                        .insert(header::CONTENT_TYPE, "image/jpeg".parse().unwrap());
                    if let Some(seq) = seq {
                        if let Ok(value) = format!("\"ann-{}\"", seq.to_str().unwrap_or("0")).parse() {out.headers_mut().insert(header::ETAG, value);}
                        out.headers_mut().insert("x-ann-seq", seq);
                    }
                    out
                }
                Err(_) => StatusCode::BAD_GATEWAY.into_response(),
            }
        }
        _ => StatusCode::SERVICE_UNAVAILABLE.into_response(),
    }
}

#[cfg(test)]
mod sync_tests {
    use super::*;

    #[tokio::test]
    async fn apply_shared_cameras_persists_to_sqlite_and_stops_removed_hosts() {
        let root = std::env::temp_dir().join(format!("fg-sync-cams-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(root.join("data/logs")).unwrap();
        let app = build_app(root.clone(), root.clone(), Some("acc-1".into()), 8089, "tok".into()).await;
        *app.cameras.lock().unwrap() = vec![Camera {
            name: "Old Cam".into(),
            host: "192.168.1.10".into(),
            role: "main".into(),
            user: Some("admin".into()),
            pass: Some("p1".into()),
            stream_path: Some("/cam/1".into()),
            bridge_id: None,
            status: None,
        }];
        save_cameras_db(&app.db, &app.cameras.lock().unwrap());

        let incoming = serde_json::json!({
            "cameras": [
                {
                    "host": "192.168.1.68",
                    "name": "Sân nhà",
                    "role": "main",
                    "user": "admin",
                    "pass": "secret123",
                    "stream_path": "/cam/realmonitor?channel=1&subtype=1",
                    "bridge_id": "11111111-1111-4111-8111-111111111111"
                }
            ]
        });
        apply_shared_cameras(&app, &incoming);

        let loaded = load_cameras_db(&app.db);
        assert_eq!(loaded.len(), 1);
        assert_eq!(loaded[0].host, "192.168.1.68");
        assert_eq!(loaded[0].name, "Sân nhà");
        assert_eq!(loaded[0].pass.as_deref(), Some("secret123"));
        assert_eq!(
            loaded[0].bridge_id.as_deref(),
            Some("11111111-1111-4111-8111-111111111111")
        );

        drop(app);
        for name in ["incidents.sqlite3", "incidents.sqlite3-shm", "incidents.sqlite3-wal"] {
            let _ = std::fs::remove_file(root.join("data/logs").join(name));
        }
        for dir in ["data/logs", "data", ""] {
            let _ = std::fs::remove_dir(root.join(dir));
        }
    }

    #[tokio::test]
    async fn apply_shared_incidents_syncs_unresolved_and_resolves_local_sqlite() {
        let root = std::env::temp_dir().join(format!("fg-sync-inc-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(root.join("data/logs")).unwrap();
        let app = build_app(root.clone(), root.clone(), Some("acc-1".into()), 8091, "tok".into()).await;
        let conn = open_db(&app.db).unwrap();
        conn.execute_batch(
            "CREATE TABLE IF NOT EXISTS incidents (
                id TEXT PRIMARY KEY,
                source_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                event_id TEXT NOT NULL,
                track_id INTEGER NOT NULL,
                source_timestamp REAL NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                observation TEXT NOT NULL,
                acknowledged_at TEXT,
                resolved_at TEXT
            );",
        ).unwrap();
        conn.execute(
            "INSERT INTO incidents VALUES ('inc-local-new','192.168.1.68','s1','e1',1,1.0,'2026-11-27T10:00:00Z','2026-11-27T10:00:00Z','fall_detected',NULL,NULL)",
            [],
        ).unwrap();
        conn.execute(
            "INSERT INTO incidents VALUES ('inc-local-resolved-remotely','192.168.1.68','s1','e2',2,2.0,'2026-11-27T10:01:00Z','2026-11-27T10:01:00Z','fall_detected',NULL,NULL)",
            [],
        ).unwrap();
        drop(conn);

        let incoming = serde_json::json!({
            "incidents": [
                {
                    "id": "inc-from-other-device",
                    "event_id": "inc-from-other-device",
                    "created_at": "2026-11-27T10:02:00Z",
                    "resolved_at": null,
                    "camera": "Phòng ngủ",
                    "host": "192.168.1.97",
                    "observation": "fall_detected"
                },
                {
                    "id": "inc-local-resolved-remotely",
                    "event_id": "e2",
                    "created_at": "2026-11-27T10:01:00Z",
                    "resolved_at": "2026-11-27T10:03:00Z",
                    "camera": "Sân nhà",
                    "host": "192.168.1.68",
                    "observation": "fall_detected"
                }
            ]
        });

        let to_push = apply_shared_incidents(&app, &incoming);
        assert_eq!(to_push.len(), 1);
        assert_eq!(to_push[0].id, "inc-local-new");
        assert_eq!(to_push[0].camera.as_deref(), Some("192.168.1.68"));

        let shared = app.shared_incidents.lock().unwrap().clone();
        assert_eq!(shared.len(), 1);
        assert_eq!(shared[0].id, "inc-from-other-device");
        assert_eq!(shared[0].camera.as_deref(), Some("Phòng ngủ"));

        let local_unresolved = list_incidents(&app.db);
        assert_eq!(local_unresolved.len(), 1);
        assert_eq!(local_unresolved[0].id, "inc-local-new");

        drop(app);
        for name in ["incidents.sqlite3", "incidents.sqlite3-shm", "incidents.sqlite3-wal"] {
            let _ = std::fs::remove_file(root.join("data/logs").join(name));
        }
        for dir in ["data/logs", "data", ""] {
            let _ = std::fs::remove_dir(root.join(dir));
        }
    }
}
