use crate::{identity::AccountState as State, App};
use axum::{extract::{ConnectInfo, Path}, http::{HeaderMap, StatusCode}, response::{IntoResponse, Response}, routing::get, Json, Router};
use std::net::SocketAddr;

pub fn direct(root: &std::path::Path, host: &str, active: bool) -> bool {
    let Some(state) = std::fs::read(root.join("data/logs/gpu-direct-state.json")).ok()
        .and_then(|v|serde_json::from_slice::<serde_json::Value>(&v).ok()) else {return false};
    let age = chrono::Utc::now().timestamp_millis() as f64/1000. - state["ts"].as_f64().unwrap_or(0.);
    age >= 0. && age < 5. && state[if active {"active"} else {"direct"}].as_array()
        .is_some_and(|items|items.iter().any(|v|v.as_str()==Some(host)))
}

async fn source(State(app): State<App>, ConnectInfo(peer): ConnectInfo<SocketAddr>,
                Path(host): Path<String>, headers: HeaderMap) -> Response {
    if !peer.ip().is_loopback()
        || headers.get("x-fallguard-relay").and_then(|v|v.to_str().ok()) != Some(app.relay_token.as_str()) {
        return StatusCode::FORBIDDEN.into_response();
    }
    let url = if crate::bridge::is_remote(&host) {
        match app.bridge.resolve(&host).await {
            Ok(url) => url,
            Err(_) => return StatusCode::SERVICE_UNAVAILABLE.into_response(),
        }
    } else {
        let cameras = app.cameras.lock().unwrap();
        let Some(camera) = cameras.iter().find(|camera| camera.host == host) else {
            return StatusCode::NOT_FOUND.into_response();
        };
        let (Some(user), Some(password)) = (&camera.user, &camera.pass) else {
            return StatusCode::CONFLICT.into_response();
        };
        crate::rtsp::build_stream_url(&host, user, password, camera.stream_path.as_deref().unwrap_or("/"))
    };
    let url = crate::quality::stream_url(&url, crate::quality::Quality::High.stream());
    let mut response = Json(serde_json::json!({"url":url})).into_response();
    response.headers_mut().insert("Cache-Control", "no-store".parse().unwrap());
    response
}

pub fn router() -> Router<App> {
    Router::new().route("/api/gpu-source/{host}",get(source))
}
