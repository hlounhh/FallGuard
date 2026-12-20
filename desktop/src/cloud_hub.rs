use crate::identity::AccountState as State;
use crate::App;
use axum::{
    extract::{ConnectInfo, DefaultBodyLimit, Path as RoutePath, Query},
    http::HeaderMap,
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use reqwest::blocking::Client;
use serde::Deserialize;
use serde_json::{json, Value};
use std::{net::SocketAddr, path::Path, time::Duration};

#[derive(Clone)]
pub struct Hub {
    base: String,
    token: String,
    client: Client,
    account: Option<String>,
}
impl Hub {
    pub fn with_account(mut self, account: Option<String>) -> Self {
        self.account = account;
        self
    }
    #[cfg(test)]
    pub(crate) fn fixture(base: String) -> Self {
        Self {
            base,
            token: "fixture-owner-token".into(),
            account: None,
            client: Client::builder()
                .redirect(reqwest::redirect::Policy::none())
                .timeout(Duration::from_secs(3))
                .build()
                .unwrap(),
        }
    }
    pub fn public_url(&self) -> &str {
        &self.base
    }
    pub fn load(root: &Path) -> Option<Result<Self, String>> {
        let file = std::fs::read_to_string(root.join(".env")).unwrap_or_default();
        let value = |key| {
            std::env::var(key)
                .ok()
                .filter(|s| !s.trim().is_empty())
                .or_else(|| crate::read_env_value(&file, key))
        };
        let base = value("FALLGUARD_HUB_URL")?;
        Some((|| {
            let url = reqwest::Url::parse(&base).map_err(|_| "Địa chỉ Cloudflare chưa hợp lệ.")?;
            if url.scheme() != "https"
                || url.host_str().is_none()
                || !url.username().is_empty()
                || url.password().is_some()
                || url.query().is_some()
                || url.fragment().is_some()
                || url.path() != "/"
            {
                return Err("Dịch vụ Cloudflare cần địa chỉ gốc HTTPS hợp lệ.".into());
            }
            let token = value("FALLGUARD_HUB_TOKEN")
                .filter(|s| s.len() >= 32)
                .ok_or("Thiếu thông tin xác thực dịch vụ Cloudflare.")?;
            let client = Client::builder()
                .timeout(Duration::from_secs(20))
                .redirect(reqwest::redirect::Policy::none())
                .user_agent("FallGuard-Desktop/0.1")
                .build()
                .map_err(|_| "Không khởi tạo được kết nối Cloudflare.")?;
            Ok(Self {
                base: base.trim_end_matches('/').into(),
                token,
                client,
                account: None,
            })
        })())
    }
    pub fn request(&self, method: &str, path: &str, body: Option<&Value>) -> Result<Value, String> {
        let method = method
            .parse::<reqwest::Method>()
            .map_err(|_| "Thao tác Cloudflare chưa hợp lệ.")?;
        let mut request = self
            .client
            .request(method, format!("{}{}", self.base, path))
            .bearer_auth(&self.token);
        if let Some(account) = &self.account {
            request = request.header("X-FallGuard-Account", account);
        }
        if path == "/api/status" {
            request = request.timeout(Duration::from_secs(6));
        }
        if path == "/api/zalo/pair" {
            request = request.timeout(Duration::from_secs(10));
        }
        if let Some(body) = body {
            request = request.json(body);
        }
        let response = request
            .send()
            .map_err(|_| "Chưa kết nối được Cloudflare. Kiểm tra Internet rồi thử lại.")?;
        let status = response.status();
        let value: Value = response
            .json()
            .map_err(|_| "Cloudflare trả dữ liệu chưa hợp lệ.")?;
        if !status.is_success() {
            return Err(value["error"]
                .as_str()
                .filter(|s| s.len() <= 512)
                .unwrap_or("Cloudflare chưa chấp nhận yêu cầu.")
                .into());
        }
        Ok(value)
    }
}
pub fn router() -> Router<App> {
    Router::new()
        .route("/api/integrations/status", get(status))
        .route("/api/integrations/events", get(events))
        .route("/api/integrations/config", axum::routing::put(config))
        .route("/api/integrations/zalo/register", post(register))
        .route(
            "/api/integrations/zalo/{action}",
            get(zalo_get).post(zalo_post),
        )
        .layer(DefaultBodyLimit::max(16 * 1024))
}
async fn call(
    app: App,
    peer: SocketAddr,
    headers: HeaderMap,
    method: &'static str,
    path: String,
    body: Option<Value>,
) -> Response {
    if let Err(response) = crate::imou::routes::guard(peer, &headers, method != "GET") {
        return response;
    }
    let remote_cameras = if path == "/api/zalo/test" { app.bridge.cameras().await } else { vec![] };
    let result: Result<Value, String> = tokio::task::spawn_blocking(move || {
        let hub = Hub::load(&app.source_root)
            .ok_or("Chưa cấu hình dịch vụ Cloudflare cho ứng dụng.")??
            .with_account(app.account_id.clone());
        let mut value = if path == "/api/zalo/test" {
            let test_photo = alerts::test_photo(&app, &remote_cameras);
            alerts::send(
                &app.source_root,
                &hub,
                &json!({"test":true}),
                test_photo.as_deref(),
            )?
        } else {
            hub.request(method, &path, body.as_ref())?
        };
        if let Some(url) = value["qr_url"].as_str() {
            value["qr_matrix"] = json!(qr_matrix(url)?);
        }
        Ok(value)
    })
    .await
    .unwrap_or_else(|_| Err("Kết nối Cloudflare bị gián đoạn.".into()));
    match result {
        Ok(value) => Json(value).into_response(),
        Err(error) => (
            axum::http::StatusCode::BAD_GATEWAY,
            Json(json!({"error":error})),
        )
            .into_response(),
    }
}
pub fn qr_matrix(url: &str) -> Result<Vec<String>, String> {
    let code = qrcode::QrCode::new(url).map_err(|_| "Không tạo được QR.".to_string())?;
    let width = code.width();
    Ok((0..width)
        .map(|y| {
            (0..width)
                .map(|x| {
                    if code[(x, y)] == qrcode::Color::Dark {
                        '1'
                    } else {
                        '0'
                    }
                })
                .collect()
        })
        .collect())
}
#[derive(Deserialize)]
struct PairQuery {
    code: Option<String>,
}
async fn zalo_get(
    State(app): State<App>,
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    headers: HeaderMap,
    RoutePath(action): RoutePath<String>,
    Query(query): Query<PairQuery>,
) -> Response {
    let path = match action.as_str() {
        "links" => "/api/zalo/links".to_string(),
        "pair" => {
            let code = query.code.unwrap_or_default();
            if code.len() > 32 || !code.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-') {
                return axum::http::StatusCode::BAD_REQUEST.into_response();
            }
            format!("/api/zalo/pair?code={code}")
        }
        _ => return axum::http::StatusCode::NOT_FOUND.into_response(),
    };
    call(app, peer, headers, "GET", path, None).await
}
async fn zalo_post(
    State(app): State<App>,
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    headers: HeaderMap,
    RoutePath(action): RoutePath<String>,
    Json(body): Json<Value>,
) -> Response {
    if !["pair", "unlink", "test"].contains(&action.as_str()) {
        return axum::http::StatusCode::NOT_FOUND.into_response();
    }
    call(
        app,
        peer,
        headers,
        "POST",
        format!("/api/zalo/{action}"),
        Some(body),
    )
    .await
}
async fn status(
    State(app): State<App>,
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    headers: HeaderMap,
) -> Response {
    call(app, peer, headers, "GET", "/api/status".into(), None).await
}
#[derive(Deserialize)]
struct Cursor {
    #[serde(default)]
    after: u64,
}
async fn events(
    State(app): State<App>,
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    headers: HeaderMap,
    Query(cursor): Query<Cursor>,
) -> Response {
    call(
        app,
        peer,
        headers,
        "GET",
        format!("/api/events?after={}", cursor.after),
        None,
    )
    .await
}
async fn config(
    State(app): State<App>,
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Response {
    call(app, peer, headers, "PUT", "/api/config".into(), Some(body)).await
}
async fn register(
    State(app): State<App>,
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    headers: HeaderMap,
) -> Response {
    call(
        app,
        peer,
        headers,
        "POST",
        "/api/zalo/register".into(),
        None,
    )
    .await
}

mod alerts;
pub fn start_account_dispatcher(app: App) {
    alerts::start(app);
}
