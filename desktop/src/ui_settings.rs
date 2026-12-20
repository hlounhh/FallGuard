use crate::identity::AccountState as State;
use crate::{native::preferences::LocalSettings, App};
use axum::{
    extract::ConnectInfo,
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::get,
    Json, Router,
};
use serde_json::{json, Value};
use std::{net::SocketAddr, path::Path, time::{Duration, Instant}};

pub fn router() -> Router<App> {
    Router::new()
        .route("/api/ui-settings", get(read).put(save))
        .route("/api/ai-settings", get(read_ai).put(save_ai))
        .route("/api/storage-usage", get(storage))
}
async fn read(
    State(app): State<App>,
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    headers: HeaderMap,
) -> Response {
    if let Err(response) = crate::imou::routes::guard(peer, &headers, false) {
        return response;
    }
    schedule_sync(&app);
    Json(LocalSettings::load(&app.root).unwrap_or_default()).into_response()
}

fn schedule_sync(app: &App) {
    let Ok(mut attempt) = app.bridge.settings_sync.try_lock() else { return; };
    if attempt.is_some_and(|at| at.elapsed() < Duration::from_secs(15)) { return; }
    *attempt = Some(Instant::now());
    let app = app.clone();
    tokio::spawn(async move {
        let _guard = app.bridge.settings_sync.lock().await;
        let (ui, ai) = tokio::join!(pull(&app, "ui"), pull(&app, "ai"));
        if let Some(value) = ui {
            if let Ok(mut incoming) = serde_json::from_value::<LocalSettings>(value) {
                let local = LocalSettings::load(&app.root).unwrap_or_default();
                incoming.storage = local.storage.clone();
                if validate(&incoming).is_ok()
                    && (incoming.quality != local.quality || incoming.alerts != local.alerts ||
                        json!(incoming.notifications) != json!(local.notifications))
                    && incoming.save(&app.root).is_ok() {
                    app.streams.set_quality(incoming.quality);
                }
            }
        }
        if let Some(value) = ai {
            if let Some(settings) = value.get("settings").filter(|value| value.is_object()) {
                if local_ai(&app, None).await.is_ok_and(|local| local["settings"] != *settings) {
                    let _ = local_ai(&app, Some(settings)).await;
                }
            }
        }
    });
}

fn pending_file(app: &App, kind: &str) -> std::path::PathBuf {
    app.root.join("data/logs").join(format!("pending-shared-{kind}.json"))
}

async fn pull(app: &App, kind: &str) -> Option<Value> {
    let path = pending_file(app, kind);
    if let Ok(bytes) = std::fs::read(&path) {
        if let Ok(pending) = serde_json::from_slice::<Value>(&bytes) {
            if app.bridge.shared_settings(kind, Some(&pending)).await.is_ok_and(|value| value.is_some()) {
                let _ = std::fs::remove_file(path);
            }
        }
        return None;
    }
    app.bridge.shared_settings(kind, None).await.ok().flatten()
}

async fn share_or_queue(app: &App, kind: &str, value: &Value) -> bool {
    let path = pending_file(app, kind);
    match app.bridge.shared_settings(kind, Some(value)).await {
        Ok(Some(_)) => {
            let _ = std::fs::remove_file(path);
            true
        }
        Ok(None) => true,
        Err(()) => {
            let temporary = path.with_extension(format!("{}.tmp", uuid::Uuid::new_v4()));
            if std::fs::write(&temporary, value.to_string()).is_ok() {
                let _ = std::fs::rename(&temporary, path);
            }
            false
        }
    }
}

async fn local_ai(app: &App, value: Option<&Value>) -> Result<Value, StatusCode> {
    let client = reqwest::Client::new();
    let endpoint = format!("http://127.0.0.1:{}/ai-settings", app.relay_port);
    let request = if let Some(value) = value { client.put(endpoint).json(value) } else { client.get(endpoint) };
    let response = request.query(&[("token", &app.relay_token)]).timeout(Duration::from_secs(4))
        .send().await.map_err(|_| StatusCode::BAD_GATEWAY)?;
    if !response.status().is_success() { return Err(response.status()); }
    response.json().await.map_err(|_| StatusCode::BAD_GATEWAY)
}

async fn read_ai(State(app): State<App>, ConnectInfo(peer): ConnectInfo<SocketAddr>, headers: HeaderMap) -> Response {
    if let Err(response) = crate::imou::routes::guard(peer, &headers, false) { return response; }
    schedule_sync(&app);
    match local_ai(&app, None).await {
        Ok(value) => Json(value).into_response(),
        Err(status) => (status, "Chưa đọc được cấu hình AI.").into_response(),
    }
}

async fn save_ai(State(app): State<App>, ConnectInfo(peer): ConnectInfo<SocketAddr>, headers: HeaderMap, Json(value): Json<Value>) -> Response {
    if let Err(response) = crate::imou::routes::guard(peer, &headers, true) { return response; }
    let _guard = app.bridge.settings_sync.lock().await;
    match local_ai(&app, Some(&value)).await {
        Ok(mut result) => {
            let synced = share_or_queue(&app, "ai", &result["settings"]).await;
            result["shared_synced"] = json!(synced);
            Json(result).into_response()
        }
        Err(status) => (status, "Chưa lưu được cấu hình AI.").into_response(),
    }
}
fn validate(settings: &LocalSettings) -> Result<(), String> {
    if ![3, 5, 10].contains(&settings.storage.pre_seconds)
        || ![5, 10, 20].contains(&settings.storage.post_seconds)
        || ![0, 7, 14, 30].contains(&settings.storage.cleanup_days)
    {
        return Err("Cấu hình lưu trữ chưa hợp lệ.".into());
    }
    if settings.alerts.contacts.len() > 64
        || settings.alerts.contacts.iter().any(|contact| {
            contact.name.trim().is_empty()
                || contact.name.len() > 256
                || contact.phone.trim().is_empty()
                || contact.phone.len() > 64
        })
    {
        return Err("Kiểm tra họ tên và số điện thoại liên hệ.".into());
    }
    Ok(())
}
async fn save(
    State(app): State<App>,
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    headers: HeaderMap,
    Json(settings): Json<LocalSettings>,
) -> Response {
    if let Err(response) = crate::imou::routes::guard(peer, &headers, true) {
        return response;
    }
    if let Err(error) = validate(&settings) {
        return (StatusCode::UNPROCESSABLE_ENTITY, error).into_response();
    }
    let _guard = app.bridge.settings_sync.lock().await;
    match settings.save(&app.root) {
        Ok(()) => {
            app.streams.set_quality(settings.quality);
            let value = json!({"quality":settings.quality,"alerts":settings.alerts,
                "notifications":settings.notifications.clone().unwrap_or_default()});
            let synced = share_or_queue(&app, "ui", &value).await;
            let mut result = serde_json::to_value(settings).unwrap_or(Value::Null);
            result["shared_synced"] = json!(synced);
            Json(result).into_response()
        },
        Err(error) => (StatusCode::INTERNAL_SERVER_ERROR, error).into_response(),
    }
}
pub fn usage(root: &Path) -> [u64; 3] {
    fn walk(path: &Path, counts: &mut [u64; 3]) {
        if let Ok(entries) = std::fs::read_dir(path) {
            for entry in entries.flatten() {
                let Ok(info) = entry.path().symlink_metadata() else {
                    continue;
                };
                if info.file_type().is_symlink() {
                    continue;
                }
                if info.is_dir() {
                    walk(&entry.path(), counts);
                } else {
                    let extension = entry
                        .path()
                        .extension()
                        .unwrap_or_default()
                        .to_string_lossy()
                        .to_ascii_lowercase();
                    let index = if matches!(
                        extension.as_str(),
                        "mp4" | "m4v" | "mov" | "mkv" | "avi" | "webm"
                    ) {
                        0
                    } else if matches!(extension.as_str(), "png" | "jpg" | "jpeg") {
                        1
                    } else {
                        2
                    };
                    counts[index] += info.len();
                }
            }
        }
    }
    let mut counts = [0; 3];
    for directory in ["data/videos", "data/events", "data/logs"] {
        walk(&root.join(directory), &mut counts);
    }
    counts
}
async fn storage(
    State(app): State<App>,
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    headers: HeaderMap,
) -> Response {
    if let Err(response) = crate::imou::routes::guard(peer, &headers, false) {
        return response;
    }
    let counts = tokio::task::spawn_blocking(move || usage(&app.root))
        .await
        .unwrap_or([0; 3]);
    Json(serde_json::json!({"videos":counts[0],"images":counts[1],"logs":counts[2]}))
        .into_response()
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn invalid_storage_and_contacts_cannot_replace_saved_preferences() {
        let mut settings = LocalSettings::default();
        assert!(validate(&settings).is_ok());
        settings.storage.pre_seconds = 999;
        assert!(validate(&settings).is_err());
        settings.storage.pre_seconds = 5;
        settings
            .alerts
            .contacts
            .push(crate::native::preferences::Contact {
                name: "".into(),
                phone: "0123".into(),
            });
        assert!(validate(&settings).is_err());
    }
}
