use super::Hub;
use crate::App;
#[cfg(test)]
use crate::native::preferences::LocalSettings;
use base64::Engine;
use reqwest::blocking::Client;
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    io::Read,
    path::Path,
    time::{Duration, Instant},
};

pub(super) fn test_photo(app: &App, remote: &[crate::bridge::Camera]) -> Option<Vec<u8>> {
    let mut hosts: Vec<String> = app.cameras.lock().unwrap().iter()
        .filter(|camera| camera.role != "video").map(|camera| camera.host.clone()).collect();
    hosts.extend(remote.iter().map(|camera| camera.host()));
    let client = Client::builder().timeout(Duration::from_secs(6))
        .redirect(reqwest::redirect::Policy::none()).build().ok()?;
     
    for host in &hosts {
        if let Ok(response) = client.get(format!("http://127.0.0.1:{}/snapshot.jpg", app.relay_port))
            .query(&[("token", app.relay_token.as_str()), ("camera", host.as_str())]).send() {
            if response.status().is_success() {
                let mut bytes = Vec::new();
                if response.take(8*1024*1024+1).read_to_end(&mut bytes).is_ok()
                    && bytes.len() <= 8*1024*1024 && bytes.starts_with(&[255,216]) && bytes.ends_with(&[255,217]) {
                    return Some(bytes);
                }
            }
        }
    }
    hosts.iter().find_map(|host| app.streams.latest_for(host).map(|(_, bytes)| bytes))
}

fn thumbnail(bytes: &[u8]) -> Option<String> {
    if bytes.len() > 8 * 1024 * 1024 {
        return None;
    }
    let mut reader =
        image::ImageReader::with_format(std::io::Cursor::new(bytes), image::ImageFormat::Jpeg);
    let mut limits = image::Limits::default();
    limits.max_image_width = Some(4096);
    limits.max_image_height = Some(4096);
    limits.max_alloc = Some(64 * 1024 * 1024);
    reader.limits(limits);
    let image = reader.decode().ok()?;
    if bytes.len() <= 1024 * 1024 {
        return Some(base64::engine::general_purpose::STANDARD.encode(bytes));
    }
    for quality in [95, 90, 85, 80, 70, 60, 45, 30] {
        let mut output = Vec::new();
        image::codecs::jpeg::JpegEncoder::new_with_quality(&mut output, quality)
            .encode_image(&image.to_rgb8())
            .ok()?;
        if output.len() <= 1024 * 1024 {
            return Some(base64::engine::general_purpose::STANDARD.encode(output));
        }
    }
    None
}

fn evidence(root: &Path, id: &str) -> Option<Vec<u8>> {
    if uuid::Uuid::parse_str(id).ok()?.to_string() != id {
        return None;
    }
    let expected = root
        .canonicalize()
        .ok()?
        .join("data/events/zalo")
        .join(format!("{id}.jpg"));
    let path = expected.canonicalize().ok()?;
    if path != expected {
        return None;
    }
    let file = std::fs::File::open(path).ok()?;
    if file.metadata().ok()?.len() > 8 * 1024 * 1024 {
        return None;
    }
    let mut bytes = Vec::new();
    file.take(8 * 1024 * 1024 + 1)
        .read_to_end(&mut bytes)
        .ok()?;
    Some(bytes)
}

fn accepted(client: &Client, base: &str, method: &str, body: &Value) -> bool {
    let Some(response) = client
        .post(format!("{base}/{method}"))
        .json(body)
        .send()
        .ok()
        .filter(|r| r.status().is_success())
    else {
        return false;
    };
    serde_json::from_reader::<_, Value>(response.take(65536)).is_ok_and(|v| v["ok"] == true)
}

fn send_job(client: &Client, base: &str, job: &Value) -> Option<&'static str> {
    let mut state = "sent";
    if let Some(photo) = job["photo"].as_str() {
        if !accepted(
            client,
            base,
            "sendPhoto",
            &json!({"chat_id":job["chat_id"],"photo":photo,"caption":job["text"]}),
        ) {
            let text = format!(
                "Không gửi được ảnh sự cố.\n{}",
                job["text"].as_str().unwrap_or_default()
            );
            if !accepted(
                client,
                base,
                "sendMessage",
                &json!({"chat_id":job["chat_id"],"text":text}),
            ) {
                return None;
            }
            state = "sent_without_photo";
        }
    } else if !accepted(
        client,
        base,
        "sendMessage",
        &json!({"chat_id":job["chat_id"],"text":job["text"]}),
    ) {
        return None;
    }
    if let Some(extra) = job["extra_texts"].as_array() {
        for text in extra {
            if !accepted(
                client,
                base,
                "sendMessage",
                &json!({"chat_id":job["chat_id"],"text":text}),
            ) {
                return None;
            }
        }
    }
    Some(state)
}

pub(super) fn send(
    source: &Path,
    hub: &Hub,
    payload: &Value,
    jpeg: Option<&[u8]>,
) -> Result<Value, String> {
    let file = std::fs::read_to_string(source.join(".env")).unwrap_or_default();
    let token = std::env::var("ZALO_BOT_TOKEN")
        .ok()
        .or_else(|| crate::read_env_value(&file, "ZALO_BOT_TOKEN"))
        .filter(|t| {
            !t.is_empty()
                && t.len() <= 512
                && t.bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"_:.-".contains(&c))
        })
        .ok_or("Chưa có Zalo Bot Token trên máy chạy FallGuard.")?;
    let client = Client::builder()
        .timeout(Duration::from_secs(15))
        .redirect(reqwest::redirect::Policy::none())
        .user_agent("FallGuard-Desktop/0.1")
        .build()
        .map_err(|_| "Chưa khởi tạo được kết nối Zalo.")?;
    let mut body = payload.clone();
    if body["test"] == true {
        body["incident_id"] = json!(format!("test:{}", uuid::Uuid::new_v4()));
    }
    let mut upload_failed = false;
    if let Some(encoded) = jpeg.and_then(thumbnail) {
        match hub.request(
            "POST",
            "/api/zalo/media",
            Some(&json!({"incident_id":body["incident_id"],"jpeg":encoded})),
        ) {
            Ok(uploaded) if uploaded["photo_token"].is_string() => {
                body["photo_token"] = uploaded["photo_token"].clone()
            }
            _ => upload_failed = true,
        }
    }
    body["photo_missing"] = json!(!body["photo_token"].is_string());
    let prepared = hub.request("POST", "/api/zalo/delivery/prepare", Some(&body))?;
    let jobs = prepared["jobs"]
        .as_array()
        .ok_or("Không đọc được danh sách gửi Zalo.")?;
    let (mut sent, mut failed, mut photo_sent, mut photo_failed) = (0, 0, 0, 0);
    let base = format!("https://bot-api.zaloplatforms.com/bot{token}");
    for job in jobs {
        let result = send_job(&client, &base, job);
        let state = result.unwrap_or("failed");
        if result.is_some() {
            sent += 1;
            if upload_failed {
                photo_failed += 1;
            }
        } else {
            failed += 1;
        }
        if job["photo"].is_string() {
            if state == "sent" {
                photo_sent += 1;
            } else {
                photo_failed += 1;
            }
        }
        hub.request("POST","/api/zalo/delivery/complete",Some(&json!({"incident_id":job["incident_id"],"recipient_id":job["recipient_id"],"state":state})))?;
    }
    Ok(
        json!({"sent":sent,"failed":failed,"photo_sent":photo_sent,"photo_failed":photo_failed,"skipped":prepared["skipped"]}),
    )
}

pub(super) fn dispatch_voice_call(
    hub: &Hub,
    incident_id: &str,
    camera: &str,
    created_at: &str,
) -> Result<Option<Value>, String> {
    let call_payload = json!({
        "incident_id": incident_id,
        "camera": camera.chars().take(80).collect::<String>(),
        "created_at": created_at,
    });
    hub.request("POST", "/api/voice/alerts", Some(&call_payload)).map(Some)
}

pub(super) fn dispatch_contiguity_sms(
    hub: &Hub,
    incident_id: &str,
    camera: &str,
    created_at: &str,
) -> Result<Option<Value>, String> {
    let sms_payload = json!({
        "incident_id": incident_id,
        "camera": camera.chars().take(80).collect::<String>(),
        "created_at": created_at,
    });
    hub.request("POST", "/api/sms/alerts", Some(&sms_payload)).map(Some)
}

fn send_video_fall(
    hub: &Hub, db: &rusqlite::Connection, client: &Client, relay: &str, token: &str,
) -> rusqlite::Result<bool> {
    let mut stmt = db.prepare(
        "SELECT f.video_id, f.event, f.position, v.title FROM video_fall_alerts AS f
         JOIN videos AS v ON v.id=f.video_id AND v.deleted_at IS NULL
         WHERE f.retry_at<=?1 ORDER BY v.updated_at, f.event LIMIT 1",
    )?;
    let Some((id, event, position, title)) = stmt
        .query_map([chrono::Utc::now().timestamp()], |row| {
            Ok((row.get::<_, String>(0)?, row.get::<_, i64>(1)?,
                row.get::<_, f64>(2)?, row.get::<_, String>(3)?))
        })?
        .next()
        .transpose()?
    else {
        return Ok(false);
    };
    drop(stmt);
    let mut body = json!({
        "video_id":id, "event":event, "at":position, "title":title,
    });
    if let Ok(photo) = client.get(format!("{relay}/videos/{id}/fall-photo/{event}"))
        .query(&[("token", token)]).send()
    {
        if photo.status().is_success() {
            let mut jpeg = Vec::new();
            if photo.take(1024*1024+1).read_to_end(&mut jpeg).is_ok()
                && jpeg.len() <= 1024*1024 && jpeg.starts_with(&[255,216]) && jpeg.ends_with(&[255,217])
            {
                body["jpeg"] = json!(base64::engine::general_purpose::STANDARD.encode(jpeg));
            }
        }
    }
    let response = hub.request("POST", "/api/video-falls", Some(&body));
    match response {
        Ok(report) => {
            db.execute("DELETE FROM video_fall_alerts WHERE video_id=?1 AND event=?2",
                rusqlite::params![id, event])?;
            if report["sms"]["failed"].as_u64().unwrap_or(0) > 0
                || report["zalo"]["failed"].as_u64().unwrap_or(0) > 0
            {
                eprintln!("Cảnh báo video: có tin chưa gửi được.");
            }
        }
        Err(_) => {
            db.execute("UPDATE video_fall_alerts SET retry_at=?3 WHERE video_id=?1 AND event=?2",
                rusqlite::params![id, event, chrono::Utc::now().timestamp()+15])?;
        }
    }
    Ok(true)
}

fn start_video_alerts(app: &App) {
    let Some(account) = app.account_id.clone() else { return; };
    let source = app.source_root.clone();
    let path = app.root.join("data/videos/library.sqlite3");
    let relay = format!("http://127.0.0.1:{}", app.relay_port);
    let token = app.relay_token.clone();
    std::thread::spawn(move || {
        let Some(Ok(hub)) = Hub::load(&source) else { return; };
        let hub = hub.with_account(Some(account));
        let Ok(client) = Client::builder().timeout(Duration::from_secs(5))
            .redirect(reqwest::redirect::Policy::none()).build() else { return; };
        loop {
            let dispatched = rusqlite::Connection::open_with_flags(&path, rusqlite::OpenFlags::SQLITE_OPEN_READ_WRITE)
                .and_then(|db| send_video_fall(&hub, &db, &client, &relay, &token)).unwrap_or(false);
            if !dispatched {
                std::thread::sleep(Duration::from_secs(2));
            }
        }
    });
}

pub(super) fn start(app: App) {
    start_video_alerts(&app);
    let runtime = tokio::runtime::Handle::current();
    std::thread::spawn(move || {
        let Some(Ok(hub)) = Hub::load(&app.source_root) else {
            return;
        };
        let hub = hub.with_account(app.account_id.clone());
        let since = chrono::Utc::now();
        let mut handled = HashSet::new();
        let mut call_handled = HashSet::new();
        let mut sms_handled = HashSet::new();
        let mut waiting = HashMap::new();
        loop {
            for relative in [
                "data/logs/incidents.sqlite3",
                "data/logs/gpu-incidents.sqlite3",
            ] {
                let Ok(db) = rusqlite::Connection::open_with_flags(
                    app.root.join(relative),
                    rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
                ) else {
                    continue;
                };
                let Ok(mut stmt) = db.prepare("SELECT id,created_at,source_id,session_id FROM incidents ORDER BY created_at DESC LIMIT 200") else {continue;};
                let Ok(rows) = stmt.query_map([], |r| {
                    Ok((
                        r.get::<_, String>(0)?,
                        r.get::<_, String>(1)?,
                        r.get::<_, String>(2)?,
                        r.get::<_, String>(3)?,
                    ))
                }) else {
                    continue;
                };
                for (id, created, source, session_id) in rows.flatten() {
                    let is_test = session_id.starts_with("fallguard-zalo-test:");
                    if handled.contains(&id)
                        && (is_test || (call_handled.contains(&id) && sms_handled.contains(&id)))
                    {
                        continue;
                    }
                    let Ok(time) = chrono::DateTime::parse_from_rfc3339(&created) else {
                        continue;
                    };
                    if time.with_timezone(&chrono::Utc) < since {
                        continue;
                    }
                    
                    let camera = app
                        .cameras
                        .lock()
                        .unwrap()
                        .iter()
                        .find(|c| c.host == source && c.role != "video")
                        .map(|c| c.name.clone());
                    let camera = camera.or_else(|| {
                        if !crate::bridge::is_remote(&source) {return None;}
                        runtime.block_on(app.bridge.cameras()).into_iter()
                            .find(|camera| camera.host() == source).map(|camera| camera.name)
                    });
                    let Some(camera) = camera else {
                        continue;
                    };
                    let formatted_time = time
                        .with_timezone(&chrono::Local)
                        .format("%d/%m/%Y %H:%M:%S")
                        .to_string();
                    let need_call = !is_test && !call_handled.contains(&id);
                    let need_sms = !is_test && !sms_handled.contains(&id);
                    let jpeg = if handled.contains(&id) { None } else { evidence(&app.root, &id) };
                    let need_zalo = !handled.contains(&id)
                        && (jpeg.is_some()
                            || waiting
                                .entry(id.clone())
                                .or_insert_with(Instant::now)
                                .elapsed()
                                >= Duration::from_secs(2));
                    if !need_call && !need_sms && !need_zalo {
                        continue;
                    }
                    let source_root = app.source_root.as_path();
                    let hub_ref = &hub;
                    let id_ref = id.as_str();
                    let camera_ref = camera.as_str();
                    let time_ref = formatted_time.as_str();
                    let jpeg_ref = jpeg.as_deref();
                    let (call_res, sms_res, zalo_res) = std::thread::scope(|scope| {
                        let call_job = if need_call {
                            Some(scope.spawn(move || {
                                dispatch_voice_call(hub_ref, id_ref, camera_ref, time_ref)
                            }))
                        } else {
                            None
                        };
                        let sms_job = if need_sms {
                            Some(scope.spawn(move || {
                                dispatch_contiguity_sms(hub_ref, id_ref, camera_ref, time_ref)
                            }))
                        } else {
                            None
                        };
                        let zalo_job = if need_zalo {
                            let payload = json!({
                                "incident_id": id_ref,
                                "camera": camera_ref.chars().take(80).collect::<String>(),
                                "created_at": time_ref,
                                "test": is_test,
                            });
                            Some(scope.spawn(move || send(source_root, hub_ref, &payload, jpeg_ref)))
                        } else {
                            None
                        };
                        (
                            call_job.and_then(|j| j.join().ok()),
                            sms_job.and_then(|j| j.join().ok()),
                            zalo_job.and_then(|j| j.join().ok()),
                        )
                    });
                    if let Some(res) = call_res {
                        match res {
                            Ok(Some(report)) => {
                                call_handled.insert(id.clone());
                                if let Some(msg) = report["error"].as_str() {
                                    eprintln!("eVoice: {msg}");
                                }
                            }
                            Ok(None) => {
                                call_handled.insert(id.clone());
                            }
                            Err(_) => {}
                        }
                    }
                    if let Some(res) = sms_res {
                        match res {
                            Ok(Some(report)) => {
                                sms_handled.insert(id.clone());
                                if let Some(msg) = report["message"].as_str() {
                                    if report["failed"].as_u64().unwrap_or(0) > 0 {
                                        eprintln!("Contiguity SMS: {msg}");
                                    }
                                }
                            }
                            Ok(None) => {
                                sms_handled.insert(id.clone());
                            }
                            Err(_) => {}
                        }
                    }
                    if let Some(Ok(report)) = zalo_res {
                        handled.insert(id.clone());
                        waiting.remove(&id);
                        if report["failed"].as_u64().unwrap_or(0) > 0
                            || report["photo_failed"].as_u64().unwrap_or(0) > 0
                        {
                            eprintln!("Zalo: có cảnh báo hoặc ảnh chưa gửi được.");
                        }
                    }
                }
            }
            std::thread::sleep(Duration::from_millis(500));
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn gpu_photo_works_without_pc_frames_and_is_never_reused_by_another_account() {
        use std::io::{Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = std::thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            socket.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
            let mut request = Vec::new();
            while !request.ends_with(b"\r\n\r\n") {
                let mut byte = [0]; socket.read_exact(&mut byte).unwrap(); request.push(byte[0]);
            }
            let request = String::from_utf8(request).unwrap();
            assert!(request.starts_with("GET /snapshot.jpg?"));
            assert!(request.contains("camera=192.0.2.1"));
            assert!(request.contains("token=fixture-relay-a"));
            let jpeg = b"\xff\xd8source-resolution-photo\xff\xd9";
            write!(socket, "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", jpeg.len()).unwrap();
            socket.write_all(jpeg).unwrap();
        });
        let root = std::env::temp_dir().join(format!("fg-photo-accounts-{}", uuid::Uuid::new_v4()));
        let runtime = tokio::runtime::Runtime::new().unwrap();
        let a = runtime.block_on(crate::build_app(root.join("a"),root.join("a"),Some("a".into()),port,"fixture-relay-a".into()));
        let b = runtime.block_on(crate::build_app(root.join("b"),root.join("b"),Some("b".into()),port,"fixture-relay-b".into()));
        a.cameras.lock().unwrap().push(crate::Camera {name:"A".into(),host:"192.0.2.1".into(),role:"main".into(),user:None,pass:None,stream_path:None,bridge_id:None,status:None});
        assert!(a.streams.latest_for("192.0.2.1").is_none());
        assert_eq!(test_photo(&a,&[]).unwrap(), b"\xff\xd8source-resolution-photo\xff\xd9");
        assert!(test_photo(&b,&[]).is_none());
        server.join().unwrap();
        drop(a);drop(b);drop(runtime);
        for account in ["a","b"] {
            let directory=root.join(account).join("data/logs");
            for entry in std::fs::read_dir(&directory).unwrap() {std::fs::remove_file(entry.unwrap().path()).unwrap();}
            std::fs::remove_dir(&directory).unwrap();
            std::fs::remove_dir(root.join(account).join("data")).unwrap();
            std::fs::remove_dir(root.join(account)).unwrap();
        }
        std::fs::remove_dir(root).unwrap();
    }
    #[test]
    fn evidence_reader_accepts_only_the_incident_photo_path() {
        let root = std::env::temp_dir().join(format!("fg-evidence-{}", uuid::Uuid::new_v4()));
        let directory = root.join("data/events/zalo");
        std::fs::create_dir_all(&directory).unwrap();
        let id = uuid::Uuid::new_v4().to_string();
        let path = directory.join(format!("{id}.jpg"));
        std::fs::write(&path, b"\xff\xd8fixture\xff\xd9").unwrap();
        assert_eq!(evidence(&root, &id).unwrap(), b"\xff\xd8fixture\xff\xd9");
        assert!(evidence(&root, "../other-account").is_none());
        assert!(evidence(&root, &uuid::Uuid::new_v4().to_string()).is_none());
        std::fs::remove_file(path).unwrap();
        std::fs::remove_dir(directory).unwrap();
        std::fs::remove_dir(root.join("data/events")).unwrap();
        std::fs::remove_dir(root.join("data")).unwrap();
        std::fs::remove_dir(root).unwrap();
    }
    #[test]
    fn emergency_contacts_are_reloaded_from_the_incident_account() {
        let root = std::env::temp_dir().join(format!("fg-alert-contacts-{}", uuid::Uuid::new_v4()));
        let a = root.join("a");
        let b = root.join("b");
        for account in [&a, &b] {
            std::fs::create_dir_all(account.join("data/logs")).unwrap();
        }
        let mut settings = LocalSettings::default();
        settings
            .alerts
            .contacts
            .push(crate::native::preferences::Contact {
                name: "Account A".into(),
                phone: "0900000000".into(),
            });
        settings.save(&a).unwrap();
        assert_eq!(LocalSettings::load(&a).unwrap().alerts.contacts[0].phone, "0900000000");
        assert!(LocalSettings::load(&b).unwrap_or_default().alerts.contacts.is_empty());
        settings.alerts.contacts[0].phone = "0911111111".into();
        settings.save(&a).unwrap();
        assert_eq!(LocalSettings::load(&a).unwrap().alerts.contacts[0].phone, "0911111111");
        std::fs::remove_file(a.join("data/logs/native-ui-settings.json")).unwrap();
        for account in [&a, &b] {
            std::fs::remove_dir(account.join("data/logs")).unwrap();
            std::fs::remove_dir(account.join("data")).unwrap();
            std::fs::remove_dir(account).unwrap();
        }
        std::fs::remove_dir(root).unwrap();
    }
    fn provider_fixture(
        replies: Vec<bool>,
    ) -> (String, std::thread::JoinHandle<Vec<(String, Value)>>) {
        use std::io::{Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let address = format!("http://{}", listener.local_addr().unwrap());
        let task = std::thread::spawn(move || {
            let mut requests = Vec::new();
            for ok in replies {
                let (mut stream, _) = listener.accept().unwrap();
                stream
                    .set_read_timeout(Some(Duration::from_secs(3)))
                    .unwrap();
                let mut bytes = Vec::new();
                let (header, length) = loop {
                    let mut chunk = [0u8; 4096];
                    let read = stream.read(&mut chunk).unwrap();
                    assert!(read > 0);
                    bytes.extend_from_slice(&chunk[..read]);
                    if let Some(end) = bytes.windows(4).position(|b| b == b"\r\n\r\n") {
                        let text = String::from_utf8_lossy(&bytes[..end]);
                        let length = text
                            .lines()
                            .find_map(|line| {
                                line.to_lowercase()
                                    .strip_prefix("content-length:")
                                    .and_then(|s| s.trim().parse::<usize>().ok())
                            })
                            .unwrap();
                        break (end + 4, length);
                    }
                };
                while bytes.len() < header + length {
                    let mut chunk = [0u8; 4096];
                    let count = stream.read(&mut chunk).unwrap();
                    assert!(count > 0);
                    bytes.extend_from_slice(&chunk[..count]);
                }
                let path = String::from_utf8_lossy(&bytes[..header])
                    .lines()
                    .next()
                    .unwrap()
                    .split_whitespace()
                    .nth(1)
                    .unwrap()
                    .to_owned();
                requests.push((
                    path,
                    serde_json::from_slice(&bytes[header..header + length]).unwrap(),
                ));
                let body = json!({"ok":ok,"result":{"message_id":"fixture"}}).to_string();
                write!(stream,"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{}",body.len(),body).unwrap();
            }
            requests
        });
        (address, task)
    }
    #[test]
    fn sends_photo_with_caption_then_remaining_contact_messages() {
        let (base, task) = provider_fixture(vec![true, true]);
        let job = json!({"chat_id":"fixture","photo":"https://example.invalid/photo","text":"Fall alert\nEmergency: 0900000000","extra_texts":["More contacts: 0911111111"]});
        assert_eq!(send_job(&Client::new(), &base, &job), Some("sent"));
        let requests = task.join().unwrap();
        assert_eq!(requests[0].0, "/sendPhoto");
        assert!(requests[0].1["caption"]
            .as_str()
            .unwrap()
            .contains("0900000000"));
        assert_eq!(requests[1].0, "/sendMessage");
        assert!(requests[1].1["text"]
            .as_str()
            .unwrap()
            .contains("0911111111"));
    }
    #[test]
    fn photo_rejection_falls_back_to_text_with_emergency_number() {
        let (base, task) = provider_fixture(vec![false, true]);
        let job = json!({"chat_id":"fixture","photo":"https://example.invalid/photo","text":"Emergency: 0900000000"});
        assert_eq!(
            send_job(&Client::new(), &base, &job),
            Some("sent_without_photo")
        );
        let requests = task.join().unwrap();
        assert_eq!(requests[1].0, "/sendMessage");
        assert!(requests[1].1["text"]
            .as_str()
            .unwrap()
            .contains("0900000000"));
    }
    #[test]
    fn thumbnail_is_a_bounded_jpeg_and_rejects_unrelated_bytes() {
        let mut bytes = Vec::new();
        image::codecs::jpeg::JpegEncoder::new(&mut bytes)
            .encode_image(&image::RgbImage::new(1920, 1080))
            .unwrap();
        let encoded = thumbnail(&bytes).unwrap();
        let decoded = base64::engine::general_purpose::STANDARD
            .decode(encoded)
            .unwrap();
        assert_eq!(decoded, bytes);
        let image = image::load_from_memory(&decoded).unwrap();
        assert_eq!((image.width(), image.height()), (1920, 1080));
        assert!(thumbnail(b"not an image").is_none());
        assert!(evidence(Path::new("."), "../../other-account").is_none());
    }
    #[test]
    fn dispatches_voice_call_without_client_contacts() {
        let (base, task) = provider_fixture(vec![true]);
        let hub = Hub::fixture(base);
        let result = dispatch_voice_call(&hub, "inc-1", "Phòng khách", "27/11/2026 08:15:00").unwrap();
        assert!(result.is_some());
        let requests = task.join().unwrap();
        assert_eq!(requests[0].0, "/api/voice/alerts");
        assert_eq!(requests[0].1["incident_id"], "inc-1");
        assert!(requests[0].1.get("contacts").is_none());
    }
    #[test]
    fn dispatches_contiguity_sms_without_client_contacts() {
        let (base, task) = provider_fixture(vec![true]);
        let hub = Hub::fixture(base);
        let result = dispatch_contiguity_sms(&hub, "inc-sms-1", "Phòng khách", "27/11/2026 08:45:00").unwrap();
        assert!(result.is_some());
        let requests = task.join().unwrap();
        assert_eq!(requests[0].0, "/api/sms/alerts");
        assert_eq!(requests[0].1["incident_id"], "inc-sms-1");
        assert!(requests[0].1.get("contacts").is_none());
    }
}
