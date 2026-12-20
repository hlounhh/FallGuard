use crate::identity::AccountState as State;
use crate::{rtsp::ProbeOutcome, App};
use axum::{
    extract::ConnectInfo,
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    Json,
};
use serde::Deserialize;
use std::{
    net::SocketAddr,
    time::{Duration, Instant},
};

#[derive(Deserialize)]
pub(crate) struct Input {
    host: String,
    user: String,
    pass: String,
}

fn result(outcome: ProbeOutcome, matches_saved: bool, saved_live: bool) -> Response {
    match outcome {
        ProbeOutcome::Ok(_) => Json(serde_json::json!({"ok":true,"matches_saved":matches_saved})).into_response(),
        ProbeOutcome::AuthFailed => (StatusCode::UNAUTHORIZED, if saved_live && !matches_saved {
            "Camera từ chối thông tin vừa nhập. Thông tin này khác với bộ đăng nhập đang lưu và xem được hình. Kiểm tra tên đăng nhập admin và Safety Code."
        } else {
            "Camera đã từ chối tên đăng nhập hoặc mật khẩu vừa nhập. Kiểm tra đúng Safety Code trên nhãn thiết bị và phân biệt chữ hoa/thường."
        }).into_response(),
        ProbeOutcome::Unreachable => (StatusCode::BAD_GATEWAY,"Không nhận được phản hồi RTSP. Kiểm tra IP, Wi-Fi và trạng thái camera.").into_response(),
        ProbeOutcome::NoStream => (StatusCode::UNPROCESSABLE_ENTITY,"Camera có phản hồi nhưng luồng RTSP đang lưu chưa sẵn sàng.").into_response(),
    }
}

pub(crate) async fn check(
    State(app): State<App>,
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    headers: HeaderMap,
    Json(input): Json<Input>,
) -> Response {
    if let Err(response) = crate::imou::routes::guard(peer, &headers, true) {
        return response;
    }
    let host = input.host.trim().to_string();
    let user = input.user.trim().to_string();
    if user.is_empty() || input.pass.is_empty() || user.len() > 256 || input.pass.len() > 4096 {
        return (
            StatusCode::BAD_REQUEST,
            "Nhập tên đăng nhập và mật khẩu / Safety Code của camera.",
        )
            .into_response();
    }
    let Some(camera) = app
        .cameras
        .lock()
        .unwrap()
        .iter()
        .find(|camera| camera.host == host)
        .cloned()
    else {
        return (
            StatusCode::NOT_FOUND,
            "Chọn camera đã có trong danh sách để kiểm tra đăng nhập.",
        )
            .into_response();
    };
    let Some(path) = camera.stream_path.filter(|path| path.starts_with('/')) else {
        return (
            StatusCode::CONFLICT,
            "Camera chưa có đường dẫn RTSP để kiểm tra.",
        )
            .into_response();
    };
    {
        let mut attempts = app.auth_checks.lock().unwrap();
        if attempts
            .get(&host)
            .is_some_and(|at| at.elapsed() < Duration::from_secs(5))
        {
            return (
                StatusCode::TOO_MANY_REQUESTS,
                "Vui lòng đợi 5 giây trước khi kiểm tra lại.",
            )
                .into_response();
        }
        attempts.insert(host.clone(), Instant::now());
    }
    let matches_saved = camera.user.as_deref() == Some(user.as_str())
        && camera.pass.as_deref() == Some(input.pass.as_str());
    let saved_live = app.streams.state_for(&host) == crate::streams::StreamState::Live;
    let outcome = tokio::task::spawn_blocking(move || {
        crate::rtsp::probe_path(&host, &path, &user, &input.pass)
    })
    .await
    .unwrap_or(ProbeOutcome::Unreachable);
    result(outcome, matches_saved, saved_live)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn authentication_network_and_stream_errors_stay_distinct() {
        for (outcome, expected) in [
            (ProbeOutcome::AuthFailed, StatusCode::UNAUTHORIZED),
            (ProbeOutcome::Unreachable, StatusCode::BAD_GATEWAY),
            (ProbeOutcome::NoStream, StatusCode::UNPROCESSABLE_ENTITY),
        ] {
            assert_eq!(result(outcome, false, true).status(), expected);
        }
        let response = result(ProbeOutcome::Ok("/private-path".into()), true, true);
        let bytes = axum::body::to_bytes(response.into_body(), 1024)
            .await
            .unwrap();
        let body: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
        assert_eq!(body, serde_json::json!({"ok":true,"matches_saved":true}));
    }
    #[tokio::test]
    async fn rejected_different_credentials_explain_existing_live_session() {
        let response = result(ProbeOutcome::AuthFailed, false, true);
        let bytes = axum::body::to_bytes(response.into_body(), 4096)
            .await
            .unwrap();
        let text = std::str::from_utf8(&bytes).unwrap();
        assert!(text.contains("khác với bộ đăng nhập đang lưu"));
        let response = result(ProbeOutcome::AuthFailed, true, false);
        let bytes = axum::body::to_bytes(response.into_body(), 4096)
            .await
            .unwrap();
        assert!(!std::str::from_utf8(&bytes)
            .unwrap()
            .contains("đang lưu và xem được hình"));
    }
}
