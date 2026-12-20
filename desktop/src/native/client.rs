use eframe::egui;
use reqwest::{blocking::Client, Method};
use serde::{Deserialize, Serialize};
use std::{
    collections::{HashMap, HashSet},
    io::{BufRead, BufReader},
    path::PathBuf,
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc, Arc, Mutex,
    },
    thread,
    time::{Duration, Instant},
};

const BASE: &str = "http://127.0.0.1:8080";

#[derive(Clone, Debug, Default, Deserialize)]
pub struct Camera {
    pub host: String,
    pub name: String,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub provider: String,
}
#[derive(Clone, Debug, Default, Deserialize)]
pub struct Video {
    pub id: String,
    pub title: String,
    pub status: String,
    #[serde(default)]
    pub progress: f64,
    #[serde(default)]
    pub duration: f64,
    #[serde(default)]
    pub falls: Vec<f64>,
    pub error: Option<String>,
}
#[derive(Clone, Debug, Default, Deserialize)]
pub struct Incident {
    pub id: String,
    pub created_at: String,
    pub observation: String,
    pub camera: Option<String>,
    pub acknowledged_at: Option<String>,
    pub resolved_at: Option<String>,
}
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Settings {
    pub verify_seconds: f64,
    #[serde(default)]
    pub alert_on_lying: bool,
    pub overlay_skeleton: bool,
    pub overlay_bbox: bool,
    pub overlay_confidence: bool,
}
impl Default for Settings {
    fn default() -> Self {
        Self {
            verify_seconds: 1.5,
            alert_on_lying: false,
            overlay_skeleton: true,
            overlay_bbox: true,
            overlay_confidence: false,
        }
    }
}
#[derive(Clone, Default, Deserialize)]
pub struct SettingsStatus {
    pub settings: Settings,
    pub revision: u64,
    pub applied: bool,
    #[serde(default)]
    pub connected_workers: u32,
}
#[derive(Clone, Default)]
pub struct Snapshot {
    pub cameras: Vec<Camera>,
    pub videos: Vec<Video>,
    pub incidents: Vec<Incident>,
    pub cloud: serde_json::Value,
    pub settings: Option<SettingsStatus>,
    pub reachable: bool,
    pub ui_settings: Option<super::preferences::LocalSettings>,
}
#[derive(Clone, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum SourceKey {
    Camera(String),
    Video(String),
}
pub struct Frame {
    pub image: egui::ColorImage,
    pub sequence: u64,
    pub at: Instant,
}
pub enum Command {
    Zalo {
        action: String,
        body: serde_json::Value,
        generation: u64,
    },
    Toggle(bool),
    Save(Settings),
    Upload(Vec<PathBuf>),
    Rename(SourceKey, String),
    Delete(SourceKey),
    Scan,
    ImouQr(PathBuf),
    BridgeConnect { serial: String, password: String },
    SaveLocal {
        settings: super::preferences::LocalSettings,
    },
    Export {
        source: PathBuf,
        destination: PathBuf,
    },
    AddCamera {
        host: String,
        name: String,
        user: String,
        password: String,
        serial: String,
    },
    CheckCamera {
        host: String,
        user: String,
        password: String,
    },
    Incident {
        id: String,
        resolve: bool,
    },
}
pub enum Event {
    Zalo {
        generation: u64,
        result: Result<serde_json::Value, String>,
    },
    Done(String),
    Error(String),
    SettingsSaved(SettingsStatus),
    Scan(Vec<String>),
    Incident(Incident),
    ImouAdded(String),
    ImouQr(String),
    CameraChecked(bool),
    Uploaded(String),
    LocalSaved(super::preferences::LocalSettings),
}
pub struct NativeClient {
    pub snapshot: Arc<Mutex<Snapshot>>,
    pub frames: Arc<Mutex<HashMap<String, Frame>>>,
    pub commands: mpsc::Sender<Command>,
    pub events: mpsc::Receiver<Event>,
    pub camera_preview: Arc<Mutex<CameraPreview>>,
    alive: Arc<AtomicBool>,
}
#[derive(Clone, PartialEq)]
pub struct CameraPreview {
    pub profile: super::media::VideoProfile,
    pub visible: Option<HashSet<String>>,
}
impl Default for CameraPreview {
    fn default() -> Self {
        Self {
            profile: super::media::VideoProfile::FOCUS,
            visible: None,
        }
    }
}
fn decode_preview(
    bytes: &[u8],
    profile: super::media::VideoProfile,
) -> Result<egui::ColorImage, String> {
    let mut decoder = jpeg_decoder::Decoder::new(std::io::Cursor::new(bytes));
    let scaled = (|| {
        decoder
            .scale(profile.width as u16, profile.height as u16)
            .ok()?;
        let pixels = decoder.decode().ok()?;
        let info = decoder.info()?;
        match info.pixel_format {
            jpeg_decoder::PixelFormat::RGB24 => {
                image::RgbImage::from_raw(info.width as u32, info.height as u32, pixels)
            }
            jpeg_decoder::PixelFormat::L8 => {
                image::GrayImage::from_raw(info.width as u32, info.height as u32, pixels)
                    .map(|image| image::DynamicImage::ImageLuma8(image).to_rgb8())
            }
            _ => None,
        }
    })();
    let image = match scaled {
        Some(image) => image,
        None => image::load_from_memory(bytes)
            .map_err(|_| "Invalid preview image")?
            .to_rgb8(),
    };
    let (width, height) = profile.fitted(image.width() as usize, image.height() as usize);
    let image = if (width, height) != (image.width() as usize, image.height() as usize) {
        image::imageops::resize(
            &image,
            width as u32,
            height as u32,
            image::imageops::FilterType::Triangle,
        )
    } else {
        image
    };
    Ok(egui::ColorImage::from_rgb([width, height], image.as_raw()))
}
fn get<T: serde::de::DeserializeOwned>(client: &Client, path: &str) -> Result<T, String> {
    client
        .get(format!("{BASE}{path}"))
        .send()
        .and_then(|r| r.error_for_status())
        .and_then(|r| r.json())
        .map_err(|_| "Không kết nối được dịch vụ FallGuard.".into())
}

fn next_mjpeg(buffer: &mut Vec<u8>) -> Result<Option<Vec<u8>>, ()> {
    if buffer.len()>4*1024*1024 {return Err(());}
    let Some(end)=buffer.windows(4).position(|v|v==b"\r\n\r\n") else {
        return if buffer.len()>8192 {Err(())} else {Ok(None)};
    };
    if end>8192 {return Err(());}
    let header=std::str::from_utf8(&buffer[..end]).map_err(|_|())?;
    let size=header.lines().filter_map(|line|line.split_once(':'))
        .find(|(name,_)|name.trim().eq_ignore_ascii_case("content-length"))
        .and_then(|(_,value)|value.trim().parse::<usize>().ok()).ok_or(())?;
    if size<4 || size>2*1024*1024 {return Err(());}
    let start=end+4;
    if buffer.len()<start+size {return Ok(None);}
    let jpg=buffer[start..start+size].to_vec();
    buffer.drain(..start+size);
    if !jpg.starts_with(&[255,216]) || !jpg.ends_with(&[255,217]) {return Err(());}
    Ok(Some(jpg))
}

fn queue_mjpeg(buffer: &mut Vec<u8>, queue: &mut std::collections::VecDeque<(Vec<u8>, Instant)>) -> Result<(), ()> {
    while let Some(frame) = next_mjpeg(buffer)? {
        if queue.len() == 3 { queue.pop_front(); }
        queue.push_back((frame,Instant::now()));
    }
    Ok(())
}

async fn receive_camera(client: reqwest::Client, url: String, host: String,
    profile: super::media::VideoProfile, frames: Arc<Mutex<HashMap<String, Frame>>>,
    alive: Arc<AtomicBool>, ctx: egui::Context) {
    while alive.load(Ordering::Relaxed) {
        if let Ok(mut response)=client.get(&url).send().await {
            if response.status().is_success() {
                let mut buffer=Vec::new();
                let mut queue=std::collections::VecDeque::new();
                let interval=Duration::from_secs_f64(1./profile.fps.max(1) as f64);
                let mut tick=tokio::time::interval(interval);
                tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
                let opened=Instant::now();
                let mut last_frame=Instant::now();
                let mut started_stream=false;
                'stream: while alive.load(Ordering::Relaxed) {
                    tokio::select! {
                    chunk=response.chunk()=> {
                        let Ok(Some(chunk))=chunk else {break};
                        buffer.extend_from_slice(&chunk);
                        if queue_mjpeg(&mut buffer,&mut queue).is_err() {break 'stream;}
                    },
                    _=tick.tick()=> {
                        if (!started_stream && opened.elapsed()>Duration::from_secs(24))
                            || started_stream && last_frame.elapsed()>Duration::from_secs(9) {break;}
                        while queue.front().is_some_and(|(_,at)|at.elapsed()>Duration::from_millis(150)) {queue.pop_front();}
                        let Some((jpg,_))=queue.pop_front() else {continue};
                        let image=tokio::task::spawn_blocking(move||decode_preview(&jpg,profile)).await;
                        let Ok(Ok(image))=image else {continue};
                        last_frame=Instant::now();
                        started_stream=true;
                        if !alive.load(Ordering::Relaxed) {return;}
                        let mut store=frames.lock().unwrap();
                        let sequence=store.get(&host).map(|frame|frame.sequence+1).unwrap_or(1);
                        store.insert(host.clone(),Frame {image,sequence,at:Instant::now()});
                        drop(store);
                        ctx.request_repaint();
                    }
                    }
                }
            }
        }
        tokio::time::sleep(Duration::from_millis(200)).await;
    }
}

fn cloud_preview_ready(cloud: &serde_json::Value, camera: &Camera) -> bool {
    camera.provider != "imou"
        && cloud["enabled"].as_bool() == Some(true)
        && cloud["reachable"].as_bool() == Some(true)
        && cloud["connected"].as_bool() == Some(true)
        && cloud["cameras"].as_array().is_some_and(|workers| workers.iter().any(|worker|
            worker["camera"].as_str() == Some(camera.host.as_str())
                && worker["active"].as_bool() == Some(true)
                && worker["ann_age"].as_f64().is_some_and(|age| age < 1.5)))
}

async fn camera_streams(snapshot: Arc<Mutex<Snapshot>>, frames: Arc<Mutex<HashMap<String, Frame>>>,
    preview: Arc<Mutex<CameraPreview>>, alive: Arc<AtomicBool>, ctx: egui::Context,
    headers: reqwest::header::HeaderMap) {
    let client=reqwest::Client::builder().default_headers(headers)
        .connect_timeout(Duration::from_secs(2)).redirect(reqwest::redirect::Policy::none())
        .tcp_nodelay(true).build().unwrap();
    let mut tasks=HashMap::<String,((bool,super::media::VideoProfile),tokio::task::JoinHandle<()>)>::new();
    while alive.load(Ordering::Relaxed) {
        let state=snapshot.lock().unwrap().clone();
        let selection=preview.lock().unwrap().clone();
        let wanted=state.cameras.iter().filter(|camera|selection.visible.as_ref()
            .is_none_or(|visible|visible.contains(&camera.host)))
            .map(|camera|(camera.host.clone(),(cloud_preview_ready(&state.cloud,camera),selection.profile)))
            .collect::<HashMap<_,_>>();
        tasks.retain(|host,(key,task)|{
            let keep=wanted.get(host)==Some(key) && !task.is_finished();
            if !keep {task.abort();}
            keep
        });
        for (host,key) in wanted {
            if tasks.contains_key(&host) {continue;}
            let endpoint=if key.0 {"relay-annotated"} else {"stream"};
            let task=tokio::spawn(receive_camera(client.clone(),format!("{BASE}/api/{endpoint}/{host}"),host.clone(),key.1,
                frames.clone(),alive.clone(),ctx.clone()));
            tasks.insert(host,(key,task));
        }
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    for (_,(_,task)) in tasks {task.abort();}
}
fn request(
    client: &Client,
    method: Method,
    path: &str,
    body: Option<serde_json::Value>,
) -> Result<serde_json::Value, String> {
    let mut request = client.request(method, format!("{BASE}{path}"));
    if matches!(path, "/api/bridge/connect" | "/api/cameras/add") {request=request.timeout(Duration::from_secs(135));}
    if path.starts_with("/api/bridge/")
        || path.starts_with("/api/integrations/")
        || path == "/api/cameras/check"
        || path == "/api/ui-settings"
    {
        request = request.header("X-FallGuard-Client", "native");
    }
    if let Some(body) = body {
        request = request.json(&body);
    }
    let response = request
        .send()
        .map_err(|_| "Mất kết nối. Vui lòng thử lại.".to_string())?;
    if !response.status().is_success() {
        return Err(response
            .text()
            .unwrap_or_else(|_| "Thao tác thất bại.".into()));
    }
    let body = response
        .text()
        .map_err(|_| "Không đọc được phản hồi của dịch vụ.")?;
    Ok(serde_json::from_str(&body).unwrap_or(serde_json::Value::Null))
}

impl NativeClient {
    pub fn offline() -> Self {
        let (commands, _) = mpsc::channel();
        let (_, events) = mpsc::channel();
        Self {
            snapshot: Arc::new(Mutex::new(Snapshot::default())),
            frames: Arc::new(Mutex::new(HashMap::new())),
            commands,
            events,
            alive: Arc::new(AtomicBool::new(false)),
            camera_preview: Arc::new(Mutex::new(CameraPreview::default())),
        }
    }
    pub fn new(ctx: egui::Context) -> Self {
        Self::authenticated(ctx, String::new())
    }
    pub fn authenticated(ctx: egui::Context, session: String) -> Self {
        let mut auth_headers = reqwest::header::HeaderMap::new();
        if !session.is_empty() {
            auth_headers.insert(
                reqwest::header::AUTHORIZATION,
                format!("Bearer {session}").parse().expect("Opaque session"),
            );
        }
        auth_headers.insert("x-fallguard-client", "native".parse().unwrap());
        let snapshot = Arc::new(Mutex::new(Snapshot::default()));
        let frames = Arc::new(Mutex::new(HashMap::new()));
        let camera_preview = Arc::new(Mutex::new(CameraPreview::default()));
        let alive = Arc::new(AtomicBool::new(true));
        let (command_tx, command_rx) = mpsc::channel();
        let (event_tx, event_rx) = mpsc::channel();
        {
            let (snapshot, alive, ctx) = (snapshot.clone(), alive.clone(), ctx.clone());
            let auth_headers = auth_headers.clone();
            thread::spawn(move || {
                let client = Client::builder()
                    .default_headers(auth_headers)
                    .timeout(Duration::from_secs(12))
                    .build()
                    .unwrap();
                while alive.load(Ordering::Relaxed) {
                    let mut next = snapshot.lock().unwrap().clone();
                    match get::<Vec<Camera>>(&client, "/api/cameras") {
                        Ok(value) => {
                            next.cameras = value;
                            next.reachable = true;
                        }
                        Err(_) => next.reachable = false,
                    }
                    next.cloud =
                        get(&client, "/api/cloud-status").unwrap_or(serde_json::Value::Null);
                    if let Ok(value) = get(&client, "/api/videos") {
                        next.videos = value;
                    }
                    if let Ok(value) = get::<Vec<Incident>>(&client, "/api/incidents") {
                        next.incidents = value
                            .into_iter()
                            .filter(|i| {
                                matches!(
                                    i.observation.as_str(),
                                    "fall_detected" | "DA NGA" | "CONFIRMED_FALL"
                                        | "recovery_observed" | "unobserved"
                                )
                            })
                            .collect();
                    }
                    next.settings = get(&client, "/api/ai-settings").ok();
                    next.ui_settings = get(&client, "/api/ui-settings").ok();
                    let mut current = snapshot.lock().unwrap();
                    *current = next;
                    drop(current);
                    ctx.request_repaint();
                    thread::sleep(Duration::from_millis(900));
                }
            });
        }
        {
            let (snapshot, frames, alive) = (snapshot.clone(), frames.clone(), alive.clone());
            let camera_preview = camera_preview.clone();
            let auth_headers = auth_headers.clone();
            let ctx = ctx.clone();
            thread::spawn(move || {
                let runtime=tokio::runtime::Builder::new_current_thread().enable_all()
                    .max_blocking_threads(2).build().unwrap();
                runtime.block_on(camera_streams(snapshot,frames,camera_preview,alive,ctx,auth_headers));
                runtime.shutdown_timeout(Duration::from_secs(2));
            });
        }
        {
            let (alive, events, ctx) = (alive.clone(), event_tx.clone(), ctx.clone());
            let auth_headers = auth_headers.clone();
            thread::spawn(move || {
                let client = Client::builder()
                    .default_headers(auth_headers)
                    .timeout(Duration::from_secs(12))
                    .build()
                    .unwrap();
                while alive.load(Ordering::Relaxed) {
                    if let Ok(response) = client.get(format!("{BASE}/api/gpu-events")).send() {
                        let mut reader = BufReader::new(response);
                        let mut line = String::new();
                        while alive.load(Ordering::Relaxed) {
                            line.clear();
                            if !matches!(reader.read_line(&mut line),Ok(n) if n>0) {
                                break;
                            }
                            if let Some(data) = line.strip_prefix("data: ") {
                                if let Ok(value) = serde_json::from_str::<serde_json::Value>(data) {
                                    if value["type"] == "incident" {
                                        if let Ok(incident) =
                                            serde_json::from_value(value["incident"].clone())
                                        {
                                            let _ = events.send(Event::Incident(incident));
                                            ctx.request_repaint();
                                        }
                                    }
                                }
                            }
                        }
                    }
                    thread::sleep(Duration::from_secs(2));
                }
            });
        }
        {
            let (alive, events, ctx) = (alive.clone(), event_tx, ctx);
            let auth_headers = auth_headers.clone();
            thread::spawn(move || {
                let client = Client::builder()
                    .default_headers(auth_headers)
                    .timeout(Duration::from_secs(40))
                    .build()
                    .unwrap();
                while alive.load(Ordering::Relaxed) {
                    let command = match command_rx.recv_timeout(Duration::from_millis(300)) {
                        Ok(command) => command,
                        Err(_) => continue,
                    };
                    let result: Result<Event, String> = (|| match command {
                        Command::Zalo {
                            action,
                            body,
                            generation,
                        } => {
                            let result = if action == "links" || action.starts_with("pair?code=") {
                                request(
                                    &client,
                                    Method::GET,
                                    &format!("/api/integrations/zalo/{action}"),
                                    None,
                                )
                            } else {
                                request(
                                    &client,
                                    Method::POST,
                                    &format!("/api/integrations/zalo/{action}"),
                                    Some(body),
                                )
                            };
                            Ok(Event::Zalo { generation, result })
                        }
                        Command::Toggle(enabled) => {
                            request(
                                &client,
                                Method::POST,
                                "/api/cloud-toggle",
                                Some(serde_json::json!({"enabled":enabled})),
                            )?;
                            Ok(Event::Done(
                                if enabled {
                                    "Đã bật AI"
                                } else {
                                    "Đã dừng AI"
                                }
                                .into(),
                            ))
                        }
                        Command::Save(settings) => {
                            let value = request(
                                &client,
                                Method::PUT,
                                "/api/ai-settings",
                                Some(serde_json::to_value(settings).unwrap()),
                            )?;
                            let mut status: SettingsStatus = serde_json::from_value(value)
                                .map_err(|_| "Không đọc được cấu hình đã lưu.")?;
                            for _ in 0..10 {
                                if status.applied || status.connected_workers == 0 {
                                    break;
                                }
                                thread::sleep(Duration::from_millis(200));
                                let Ok(next) = get::<SettingsStatus>(&client, "/api/ai-settings")
                                else {
                                    break;
                                };
                                if next.revision != status.revision {
                                    break;
                                }
                                status = next;
                            }
                            Ok(Event::SettingsSaved(status))
                        }
                        Command::Upload(paths) => {
                            let mut last = String::new();
                            for path in paths {
                                let file = std::fs::File::open(&path)
                                    .map_err(|_| "Không mở được file video.")?;
                                let filename =
                                    path.file_name().unwrap_or_default().to_string_lossy();
                                let title = path.file_stem().unwrap_or_default().to_string_lossy();
                                let response = client
                                    .post(format!("{BASE}/api/videos"))
                                    .timeout(Duration::from_secs(1800))
                                    .query(&[
                                        ("filename", filename.as_ref()),
                                        ("title", title.as_ref()),
                                    ])
                                    .body(file)
                                    .send()
                                    .map_err(|_| "Tải video thất bại.")?;
                                if !response.status().is_success() {
                                    return Err(response.text().unwrap_or_default());
                                }
                                last = response
                                    .json::<Video>()
                                    .map_err(|_| "Không đọc được video vừa tải.")?
                                    .id;
                            }
                            Ok(Event::Uploaded(last))
                        }
                        Command::Rename(key, name) => {
                            match key {
                                SourceKey::Camera(host) => {
                                    request(
                                        &client,
                                        Method::POST,
                                        "/api/cameras/rename",
                                        Some(serde_json::json!({"host":host,"name":name})),
                                    )?;
                                }
                                SourceKey::Video(id) => {
                                    request(
                                        &client,
                                        Method::PATCH,
                                        &format!("/api/videos/{id}"),
                                        Some(serde_json::json!({"title":name})),
                                    )?;
                                }
                            }
                            Ok(Event::Done("Đã đổi tên".into()))
                        }
                        Command::Delete(key) => {
                            match key {
                                SourceKey::Camera(host) => {
                                    request(
                                        &client,
                                        Method::POST,
                                        "/api/cameras/delete",
                                        Some(serde_json::json!({"host":host})),
                                    )?;
                                }
                                SourceKey::Video(id) => {
                                    request(
                                        &client,
                                        Method::DELETE,
                                        &format!("/api/videos/{id}"),
                                        None,
                                    )?;
                                }
                            }
                            Ok(Event::Done("Đã xóa".into()))
                        }
                        Command::Scan => {
                            let value = request(&client, Method::POST, "/api/cameras/scan", None)?;
                            Ok(Event::Scan(
                                serde_json::from_value(value)
                                    .map_err(|_| "Không quét được camera.".to_string())?,
                            ))
                        }
                        Command::ImouQr(path) => {
                            let file = std::fs::File::open(path).map_err(|_| "Không mở được ảnh QR.")?;
                            use std::io::Read;
                            let mut bytes = Vec::new();
                            file.take(8 * 1024 * 1024 + 1).read_to_end(&mut bytes).map_err(|_| "Không đọc được ảnh QR.")?;
                            Ok(Event::ImouQr(crate::imou::qr::decode_image(&bytes)?.device_id))
                        }
                        Command::BridgeConnect { serial, password } => {
                            let value = request(&client, Method::POST, "/api/bridge/connect", Some(serde_json::json!({"serial":serial,"password":password})))?;
                            let host=value["host"].as_str().filter(|s|crate::bridge::is_remote(s)).ok_or("Không đọc được camera.")?;
                            Ok(Event::ImouAdded(host.into()))
                        }
                        Command::SaveLocal { settings } => {
                            let value = request(&client, Method::PUT, "/api/ui-settings", Some(serde_json::to_value(settings).unwrap()))?;
                            Ok(Event::LocalSaved(serde_json::from_value(value).map_err(|_| "Invalid preferences".to_owned())?))
                        }
                        Command::Export {
                            source,
                            destination,
                        } => {
                            std::fs::copy(source, destination)
                                .map_err(|_| "Không lưu được video vào vị trí đã chọn.")?;
                            Ok(Event::Done("Đã tải video xuống".into()))
                        }
                        Command::CheckCamera {
                            host,
                            user,
                            password,
                        } => {
                            let value = request(
                                &client,
                                Method::POST,
                                "/api/cameras/check",
                                Some(serde_json::json!({"host":host,"user":user,"pass":password})),
                            )?;
                            Ok(Event::CameraChecked(
                                value["matches_saved"].as_bool().unwrap_or(false),
                            ))
                        }
                        Command::AddCamera {
                            host,
                            name,
                            user,
                            password,
                            serial,
                        } => {
                            let result = request(
                                &client,
                                Method::POST,
                                "/api/cameras/add",
                                Some(
                                    serde_json::json!({"host":host,"name":name,"user":user,"pass":password,"serial":serial}),
                                ),
                            )?;
                            Ok(Event::Done(result["message"].as_str().unwrap_or("Đã thêm camera").into()))
                        }
                        Command::Incident { id, resolve } => {
                            request(
                                &client,
                                Method::POST,
                                &format!(
                                    "/api/incidents/{id}/{}",
                                    if resolve { "resolve" } else { "ack" }
                                ),
                                None,
                            )?;
                            Ok(Event::Done(
                                if resolve {
                                    "Đã xử lý cảnh báo"
                                } else {
                                    "Đã xác nhận cảnh báo"
                                }
                                .into(),
                            ))
                        }
                    })();
                    let _ = events.send(result.unwrap_or_else(Event::Error));
                    ctx.request_repaint();
                }
            });
        }
        Self {
            snapshot,
            frames,
            commands: command_tx,
            events: event_rx,
            camera_preview,
            alive,
        }
    }
}
impl Drop for NativeClient {
    fn drop(&mut self) {
        self.alive.store(false, Ordering::Relaxed);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn native_cloud_preview_falls_back_per_camera_when_gpu_is_not_ready() {
        let camera = Camera {host:"bridge-camera-a".into(),provider:"bridge".into(),..Default::default()};
        let mut cloud = serde_json::json!({"enabled":true,"reachable":true,"connected":true,"active":true,
            "cameras":[{"camera":"bridge-camera-a","active":false,"ann_age":0.1},
                       {"camera":"bridge-camera-b","active":true,"ann_age":0.1}]});
        assert!(!cloud_preview_ready(&cloud,&camera));
        cloud["cameras"][0]["active"] = true.into();
        assert!(cloud_preview_ready(&cloud,&camera));
        cloud["cameras"][0]["ann_age"] = 2.0.into();
        assert!(!cloud_preview_ready(&cloud,&camera));
        cloud["cameras"][0]["ann_age"] = 0.1.into();
        cloud["cameras"][0]["active"] = false.into();
        assert!(!cloud_preview_ready(&cloud,&camera));
        assert_eq!(cloud["enabled"],true,"fallback keeps user's AI intent");
        cloud["cameras"][0]["active"] = true.into();
        cloud["enabled"] = false.into();
        assert!(!cloud_preview_ready(&cloud,&camera));
        assert!(!cloud_preview_ready(&serde_json::Value::Null,&camera));
    }
    #[test]
    fn camera_preview_scales_during_decode_and_preserves_color() {
        let image = image::RgbImage::from_fn(1600, 900, |x, _| {
            if x < 800 {
                image::Rgb([240, 15, 5])
            } else {
                image::Rgb([5, 15, 240])
            }
        });
        let mut bytes = vec![];
        image::codecs::jpeg::JpegEncoder::new_with_quality(&mut bytes, 90)
            .encode_image(&image)
            .unwrap();
        let grid = decode_preview(&bytes, super::super::media::VideoProfile::GRID).unwrap();
        assert_eq!(grid.size, [512, 288]);
        assert!(grid.pixels[20].r() > 220 && grid.pixels[490].b() > 220);
        let focus = decode_preview(&bytes, super::super::media::VideoProfile::FOCUS).unwrap();
        assert_eq!(focus.size, [1600, 900]);
    }
    fn next(client: &NativeClient) -> Event {
        match client
            .events
            .recv_timeout(Duration::from_secs(25))
            .expect("Native command timed out")
        {
            Event::Error(message) => panic!("Native command failed: {message}"),
            event => event,
        }
    }
    #[test]
    fn slow_preview_drops_completed_backlog_but_keeps_the_next_partial_frame() {
        let images=(0..10).map(|i|vec![255,216,i,255,217]).collect::<Vec<_>>();
        let mut stream=Vec::new();
        for image in &images {
            stream.extend_from_slice(format!("\r\n--fgframe\r\nContent-Length: {}\r\n\r\n",image.len()).as_bytes());
            stream.extend_from_slice(image);
        }
        let partial=stream.split_off(stream.len()-2);
        let mut queue=std::collections::VecDeque::new();
        queue_mjpeg(&mut stream,&mut queue).unwrap();
        assert_eq!(queue.iter().map(|(jpg,_)|jpg.clone()).collect::<Vec<_>>(),images[6..9]);
        stream.extend_from_slice(&partial);
        queue_mjpeg(&mut stream,&mut queue).unwrap();
        assert_eq!(queue.iter().map(|(jpg,_)|jpg.clone()).collect::<Vec<_>>(),images[7..10]);
        assert!(stream.is_empty());
    }
    #[test]
    fn multipart_decoder_preserves_fragmented_frames_and_bounds_untrusted_lengths() {
        let images=[vec![255,216,1,2,255,217],vec![255,216,3,4,5,255,217]];
        let mut stream=Vec::new();
        for image in &images {
            stream.extend_from_slice(format!("\r\n--fgframe\r\nContent-Type: image/jpeg\r\nContent-Length: {}\r\n\r\n",image.len()).as_bytes());
            stream.extend_from_slice(image);
        }
        let (mut buffer,mut decoded)=(Vec::new(),Vec::new());
        for chunk in stream.chunks(7) {
            buffer.extend_from_slice(chunk);
            while let Some(image)=next_mjpeg(&mut buffer).unwrap() {decoded.push(image);}
        }
        assert_eq!(decoded,images);
        assert!(next_mjpeg(&mut b"--fgframe\r\nContent-Length: 99999999\r\n\r\n".to_vec()).is_err());
        assert!(next_mjpeg(&mut b"--fgframe\r\nContent-Length: 4\r\n\r\nnope".to_vec()).is_err());
    }
    #[test]
    #[ignore = "Requires the deployed Bridge, local backend and FG_BRIDGE_TEST_SESSION"]
    fn native_camera_fps_probe() {
        let client=NativeClient::authenticated(egui::Context::default(),std::env::var("FG_BRIDGE_TEST_SESSION").unwrap());
        let ready=Instant::now();
        let host=loop {
            if let Some((host,_))=client.frames.lock().unwrap().iter().find(|(_,f)|f.at.elapsed()<Duration::from_secs(1)) {
                break host.clone();
            }
            assert!(ready.elapsed()<Duration::from_secs(40),"No fresh camera frame");
            thread::sleep(Duration::from_millis(20));
        };
        let started=Instant::now();
        let (mut previous,mut received)=(0,0);
        while started.elapsed()<Duration::from_secs(12) {
            if let Some(frame)=client.frames.lock().unwrap().get(&host) {
                if previous!=frame.sequence {previous=frame.sequence;received+=1;}
            }
            thread::sleep(Duration::from_millis(2));
        }
        let fps=received as f64/started.elapsed().as_secs_f64();
        println!("NATIVE_DISTINCT_FRAMES={received} NATIVE_RECEIVE_FPS={fps:.2}");
        assert!(fps>=23. && fps<=32.,"Unexpected native receive FPS: {fps:.2}");
    }
    #[tokio::test(flavor="multi_thread",worker_threads=2)]
    #[ignore="Isolated native burst-FPS benchmark; optionally set FG_NATIVE_FPS_FIXTURE to a JPEG"]
    async fn native_multipart_burst_fps() {
        let image=if let Some(path)=std::env::var_os("FG_NATIVE_FPS_FIXTURE") {std::fs::read(path).unwrap()} else {
            let mut bytes=Vec::new();
            image::codecs::jpeg::JpegEncoder::new(&mut bytes).encode_image(&image::RgbImage::new(640,360)).unwrap();
            bytes
        };
        let mut burst=Vec::new();
        for _ in 0..3 {
            burst.extend_from_slice(format!("\r\n--fgframe\r\nContent-Type: image/jpeg\r\nContent-Length: {}\r\n\r\n",image.len()).as_bytes());
            burst.extend_from_slice(&image);
        }
        let listener=tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let url=format!("http://{}/camera",listener.local_addr().unwrap());
        let route=axum::Router::new().route("/camera",axum::routing::get(move||{
            let burst=burst.clone();
            async move {
                axum::response::Response::builder().header("Content-Type","multipart/x-mixed-replace; boundary=fgframe")
                    .body(axum::body::Body::from_stream(futures::stream::unfold((burst,tokio::time::interval(Duration::from_millis(120))),|(bytes,mut tick)|async move {
                        tick.tick().await;
                        Some((Ok::<_,std::io::Error>(bytes.clone()),(bytes,tick)))
                    }))).unwrap()
            }
        }));
        let server=tokio::spawn(async move{axum::serve(listener,route).await.unwrap()});
        let frames=Arc::new(Mutex::new(HashMap::new()));
        let alive=Arc::new(AtomicBool::new(true));
        let workers=(0..2).map(|index|tokio::spawn(receive_camera(reqwest::Client::new(),url.clone(),index.to_string(),
            super::super::media::VideoProfile::FOCUS,frames.clone(),alive.clone(),egui::Context::default()))).collect::<Vec<_>>();
        tokio::time::sleep(Duration::from_millis(500)).await;
        let before=frames.lock().unwrap().iter().map(|(host,frame)|(host.clone(),frame.sequence)).collect::<HashMap<_,_>>();
        assert_eq!(before.len(),2);
        let started=Instant::now();
        tokio::time::sleep(Duration::from_secs(3)).await;
        let elapsed=started.elapsed().as_secs_f64();
        let rates=frames.lock().unwrap().iter().map(|(host,frame)|(frame.sequence-before[host]) as f64/elapsed).collect::<Vec<_>>();
        alive.store(false,Ordering::Relaxed);
        for worker in workers {worker.abort();let _=worker.await;}
        server.abort();let _=server.await;
        println!("LOCAL_BURST_NATIVE_FPS={rates:?}");
        assert!(rates.iter().all(|fps|*fps>=24. && *fps<=27.));
    }
    #[test]
    #[ignore = "Requires the deployed Bridge, local backend and FG_BRIDGE_TEST_SESSION"]
    fn authenticated_native_client_refreshes_inventory_and_decodes_remote_frames() {
        let client = NativeClient::authenticated(
            egui::Context::default(),
            std::env::var("FG_BRIDGE_TEST_SESSION").expect("test session"),
        );
        let started = Instant::now();
        loop {
            let camera = client.snapshot.lock().unwrap().cameras.iter()
                .find(|camera| camera.provider == "bridge").map(|camera| camera.host.clone());
            if let Some(host) = camera {
                if let Some(frame) = client.frames.lock().unwrap().get(&host) {
                    assert!(frame.sequence > 0);
                    assert!(frame.image.width() > 100 && frame.image.height() > 100);
                    assert!(frame.at.elapsed() < Duration::from_secs(3));
                    return;
                }
            }
            assert!(started.elapsed() < Duration::from_secs(30), "No authenticated remote native frame");
            thread::sleep(Duration::from_millis(50));
        }
    }
    #[test]
    #[ignore = "Requires a live camera on the local backend"]
    fn native_camera_worker_receives_and_decodes_real_frames() {
        let native = NativeClient::new(egui::Context::default());
        let started = Instant::now();
        loop {
            if let Some(frame) = native.frames.lock().unwrap().values().next() {
                assert!(frame.sequence > 0);
                assert!(frame.image.width() > 100 && frame.image.height() > 100);
                assert!(frame.at.elapsed() < Duration::from_secs(3));
                return;
            }
            assert!(
                started.elapsed() < Duration::from_secs(12),
                "No fresh native camera frame"
            );
            thread::sleep(Duration::from_millis(30));
        }
    }
    #[test]
    #[ignore = "Requires the running GPU relay and FG_NATIVE_TEST_VIDEO"]
    fn native_commands_save_exact_gpu_settings_and_manage_only_a_new_video() {
        let http = Client::builder()
            .timeout(Duration::from_secs(5))
            .build()
            .unwrap();
        let original: SettingsStatus = get(&http, "/api/ai-settings").unwrap();
        let before: Vec<Video> = get(&http, "/api/videos").unwrap();
        let native = NativeClient::new(egui::Context::default());
        native
            .commands
            .send(Command::Save(original.settings.clone()))
            .unwrap();
        match next(&native) {
            Event::SettingsSaved(status) => {
                assert_eq!(status.settings, original.settings);
                if status.connected_workers > 0 {
                    assert!(status.applied);
                } else {
                    assert!(
                        !status.applied,
                        "Offline GPU must never be reported as applied"
                    );
                }
            }
            _ => panic!("Wrong settings response"),
        }
        let file =
            PathBuf::from(std::env::var_os("FG_NATIVE_TEST_VIDEO").expect("FG_NATIVE_TEST_VIDEO"));
        native.commands.send(Command::Upload(vec![file])).unwrap();
        let id = match next(&native) {
            Event::Uploaded(id) => id,
            _ => panic!("Upload did not return a new video"),
        };
        assert!(!before.iter().any(|video| video.id == id));
        native
            .commands
            .send(Command::Rename(
                SourceKey::Video(id.clone()),
                "Native QA renamed".into(),
            ))
            .unwrap();
        assert!(matches!(next(&native), Event::Done(_)));
        let listing: Vec<Video> = get(&http, "/api/videos").unwrap();
        assert_eq!(
            listing.iter().find(|video| video.id == id).unwrap().title,
            "Native QA renamed"
        );
        native
            .commands
            .send(Command::Delete(SourceKey::Video(id.clone())))
            .unwrap();
        assert!(matches!(next(&native), Event::Done(_)));
        let after: Vec<Video> = get(&http, "/api/videos").unwrap();
        assert!(!after.iter().any(|video| video.id == id));
        assert_eq!(
            before
                .iter()
                .map(|v| (&v.id, &v.title, &v.status))
                .collect::<Vec<_>>(),
            after
                .iter()
                .map(|v| (&v.id, &v.title, &v.status))
                .collect::<Vec<_>>()
        );
    }
}
