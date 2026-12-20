use crate::identity::AccountState as State;
use crate::App;
use axum::{extract::{ConnectInfo,DefaultBodyLimit},http::{HeaderMap,StatusCode},response::{IntoResponse,Response},routing::post,Json,Router};
use std::net::SocketAddr;
pub(crate) fn guard(peer: SocketAddr, headers: &HeaderMap, write: bool) -> Result<(), Response> {
    let _ = (peer, write);
    if headers
        .get("x-fallguard-authenticated")
        .and_then(|s| s.to_str().ok())
        != Some("1")
    {
        return Err((StatusCode::UNAUTHORIZED, "Authentication required").into_response());
    }
    Ok(())
}
pub fn router()->Router<App>{Router::new().route("/api/cameras/qr/decode",post(decode_qr).layer(DefaultBodyLimit::max(8*1024*1024)))}
fn result<T: serde::Serialize>(result: Result<T, String>) -> Response {
    match result {
        Ok(value) => Json(value).into_response(),
        Err(error) => (StatusCode::UNPROCESSABLE_ENTITY, error).into_response(),
    }
}
async fn decode_qr(State(_app):State<App>,ConnectInfo(peer):ConnectInfo<SocketAddr>,headers:HeaderMap,body:bytes::Bytes)->Response {
    if let Err(response)=guard(peer,&headers,true) {return response;}
    result(tokio::task::spawn_blocking(move||super::qr::decode_image(&body)).await.unwrap_or_else(|_|Err("Không đọc được ảnh QR.".into())))
}
