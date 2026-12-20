use crate::App;
use axum::{
    http::header,
    response::{IntoResponse, Response},
    routing::get,
    Router,
};

fn asset(kind: &'static str, bytes: &'static [u8]) -> Response {
    (
        [
            (header::CONTENT_TYPE, kind),
            (header::CACHE_CONTROL, "no-store"),
        ],
        bytes,
    )
        .into_response()
}
pub fn router() -> Router<App> {
    Router::new()
        .route(
            "/static/integrations/zalo.svg",
            get(async || {
                asset(
                    "image/svg+xml",
                    include_bytes!("../assets/integrations/zalo.svg"),
                )
            }),
        )
        .route(
            "/static/integrations/sms.svg",
            get(async || {
                asset(
                    "image/svg+xml",
                    include_bytes!("../assets/integrations/sms.svg"),
                )
            }),
        )
        .route(
            "/static/integrations/messenger.svg",
            get(async || {
                asset(
                    "image/svg+xml",
                    include_bytes!("../assets/integrations/messenger.svg"),
                )
            }),
        )
        .route(
            "/favicon.ico",
            get(async || {
                asset(
                    "image/vnd.microsoft.icon",
                    include_bytes!("../assets/fallguard.ico"),
                )
            }),
        )
        .route(
            "/static/fallguard-icon.svg",
            get(async || {
                asset(
                    "image/svg+xml",
                    include_bytes!("../assets/fallguard-logo.svg"),
                )
            }),
        )
        .route(
            "/static/fallguard-mark.svg",
            get(async || {
                asset(
                    "image/svg+xml",
                    include_bytes!("../assets/fallguard-mark.svg"),
                )
            }),
        )
        .route(
            "/static/icon-192.png",
            get(async || asset("image/png", include_bytes!("../assets/icon-192.png"))),
        )
        .route(
            "/static/icon-512.png",
            get(async || asset("image/png", include_bytes!("../assets/fallguard-logo.png"))),
        )
        .route(
            "/apple-touch-icon.png",
            get(async || {
                asset(
                    "image/png",
                    include_bytes!("../assets/apple-touch-icon.png"),
                )
            }),
        )
        .route(
            "/site.webmanifest",
            get(async || {
                asset(
                    "application/manifest+json",
                    include_bytes!("../assets/site.webmanifest"),
                )
            }),
        )
}
