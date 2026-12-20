use std::collections::HashMap;
use std::path::PathBuf;
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::process::Command;
use tokio::sync::broadcast;

use crate::quality::{Quality, StreamProfile};

#[derive(Clone, PartialEq)]
pub enum StreamState {
    Idle,
    Starting,
    Live,
    Down,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unused_account_does_not_decode_and_real_viewers_keep_the_stream() {
        let manager=StreamManager::new();
        assert!(!manager.preview_needed("camera",false));
        manager.note_demand("camera");
        assert!(manager.preview_needed("camera",false));
        *manager.demand.lock().unwrap().get_mut("camera").unwrap()=Instant::now()-Duration::from_secs(4);
        let (tx,keeper)=broadcast::channel(2);
        let h=Arc::new(Handle {tx,alive:Arc::new(AtomicBool::new(true)),state:Arc::new(Mutex::new(StreamState::Live)),
            last_frame:Mutex::new(None),created:Instant::now()});
        manager.inner.lock().unwrap().insert("camera".into(),h.clone());
        assert!(!manager.preview_needed("camera",true));
        let viewer=h.tx.subscribe();
        assert!(manager.preview_needed("camera",true));
        drop(viewer);drop(keeper);
        assert!(!manager.preview_needed("camera",false));
    }

    #[test]
    fn stale_frame_cannot_report_live() {
        let manager = StreamManager::new();
        let (tx, _) = broadcast::channel(2);
        let handle = Arc::new(Handle {
            tx,
            alive: Arc::new(AtomicBool::new(true)),
            state: Arc::new(Mutex::new(StreamState::Live)),
            created: Instant::now(),
            last_frame: Mutex::new(Some(Instant::now() - Duration::from_secs(6))),
        });
        manager
            .inner
            .lock()
            .unwrap()
            .insert("camera".into(), handle.clone());
        assert!(manager.state_for("camera") == StreamState::Down);
        *handle.last_frame.lock().unwrap() = Some(Instant::now());
        assert!(manager.state_for("camera") == StreamState::Live);
    }

    #[test]
    fn partial_jpeg_does_not_publish_a_live_frame() {
        let (tx, mut rx) = broadcast::channel(2);
        let mut bytes = vec![0xff, 0xd8, 1, 2];
        assert!(StreamManager::extract(&mut bytes, &tx).is_none());
        assert!(rx.try_recv().is_err());
        bytes.extend_from_slice(&[0xff, 0xd9]);
        assert_eq!(
            StreamManager::extract(&mut bytes, &tx),
            Some(vec![0xff, 0xd8, 1, 2, 0xff, 0xd9])
        );
        assert_eq!(rx.try_recv().unwrap(), vec![0xff, 0xd8, 1, 2, 0xff, 0xd9]);
    }
}

impl StreamState {
    pub fn as_str(&self) -> &'static str {
        match self {
            StreamState::Idle => "idle",
            StreamState::Starting => "starting",
            StreamState::Live => "live",
            StreamState::Down => "down",
        }
    }
}

struct Handle {
    tx: broadcast::Sender<Vec<u8>>,
    alive: Arc<AtomicBool>,
    state: Arc<Mutex<StreamState>>,
    last_frame: Mutex<Option<Instant>>,
    created: Instant,
}

#[derive(Clone)]
pub struct StreamManager {
    profile: Arc<Mutex<StreamProfile>>,
    inner: Arc<Mutex<HashMap<String, Arc<Handle>>>>,
    latest: Arc<Mutex<HashMap<String, (u64, Vec<u8>, Instant)>>>,
    demand: Arc<Mutex<HashMap<String, Instant>>>,
}

impl StreamManager {
    pub fn new() -> Self {
        StreamManager {
            profile: Arc::new(Mutex::new(Quality::default().stream())),
            inner: Arc::new(Mutex::new(HashMap::new())),
            latest: Arc::new(Mutex::new(HashMap::new())),
            demand: Default::default(),
        }
    }

    pub fn set_quality(&self, quality: Quality) {
        *self.profile.lock().unwrap() = quality.stream();
    }

    pub fn note_demand(&self, host: &str) {
        let mut demand = self.demand.lock().unwrap();
        demand.retain(|_,at|at.elapsed()<Duration::from_secs(5));
        if demand.len()<128 || demand.contains_key(host) {demand.insert(host.to_owned(),Instant::now());}
    }

    pub fn preview_needed(&self, host: &str, held: bool) -> bool {
        self.demand.lock().unwrap().get(host).is_some_and(|at|at.elapsed()<Duration::from_secs(3))
            || self.inner.lock().unwrap().get(host).is_some_and(|h|h.tx.receiver_count()>usize::from(held))
    }

    pub fn store_latest(&self, host: &str, jpg: &[u8]) {
        let mut latest = self.latest.lock().unwrap();
        let sequence = latest.get(host).map(|(seq, _, _)| seq + 1).unwrap_or(1);
        latest.insert(host.to_string(), (sequence, jpg.to_vec(), Instant::now()));
    }

    pub fn latest_for(&self, host: &str) -> Option<(u64, Vec<u8>)> {
        self.latest.lock().unwrap().get(host)
            .filter(|(_, _, at)| at.elapsed() < Duration::from_secs(5))
            .map(|(seq, jpg, _)| (*seq, jpg.clone()))
    }

    pub fn sequence_for(&self, host: &str) -> Option<u64> {
        self.latest.lock().unwrap().get(host).map(|(sequence, _, _)| *sequence)
    }

    pub fn state_for(&self, host: &str) -> StreamState {
        let guard = self.inner.lock().unwrap();
        match guard.get(host) {
            None => StreamState::Idle,
            Some(h) => {
                let state = h.state.lock().unwrap().clone();
                if state == StreamState::Live
                    && h.last_frame
                        .lock()
                        .unwrap()
                        .map(|at| at.elapsed() > Duration::from_secs(5))
                        .unwrap_or(true)
                {
                    StreamState::Down
                } else {
                    state
                }
            }
        }
    }

    pub fn subscribe(
        &self,
        host: &str,
        url: &str,
        python: &PathBuf,
        script: &PathBuf,
    ) -> Option<broadcast::Receiver<Vec<u8>>> {
        let mut guard = self.inner.lock().unwrap();
        if let Some(h) = guard.get(host) {
            if h.alive.load(Ordering::Relaxed) {
                return Some(h.tx.subscribe());
            }
        }
        let (tx, rx) = broadcast::channel(4);
        let alive = Arc::new(AtomicBool::new(true));
        let state = Arc::new(Mutex::new(StreamState::Starting));
        let handle = Arc::new(Handle {
            tx,
            alive,
            state,
            last_frame: Mutex::new(None),
            created: Instant::now(),
        });
        guard.insert(host.to_string(), handle.clone());
        drop(guard);
        let mgr = self.clone();
        let host = host.to_string();
        let url = url.to_string();
        let python = python.clone();
        let script = script.clone();
        tokio::spawn(Self::run(host, url, python, script, handle.clone(), mgr));
        Some(rx)
    }

    pub fn stop(&self, host: &str) {
        let handle = self.inner.lock().unwrap().get(host).cloned();
        if let Some(h) = handle {
            h.alive.store(false, Ordering::Relaxed);
        }
    }

    pub fn sweep(&self) {
        let guard = self.inner.lock().unwrap();
        for h in guard.values() {
            if h.tx.receiver_count() == 0 && h.created.elapsed() > Duration::from_secs(20) {
                h.alive.store(false, Ordering::Relaxed);
            }
        }
    }

    fn remove(&self, host: &str, handle: &Arc<Handle>) {
        let mut guard = self.inner.lock().unwrap();
        if guard
            .get(host)
            .map(|h| Arc::ptr_eq(h, handle))
            .unwrap_or(false)
        {
            guard.remove(host);
        }
    }

    async fn run(
        host: String,
        url: String,
        python: PathBuf,
        script: PathBuf,
        handle: Arc<Handle>,
        mgr: StreamManager,
    ) {
        let mut backoff = Duration::from_millis(500);
        let mut last_profile = None;
        let mut fallback_main = false;
        loop {
            let profile = *mgr.profile.lock().unwrap();
            if last_profile != Some(profile) {
                fallback_main = false;
                last_profile = Some(profile);
            }
            let mut source_profile = profile;
            source_profile.substream &= !fallback_main;
            let source_url = crate::quality::stream_url(&url, source_profile);
            let mut reconfigure = false;
            if !handle.alive.load(Ordering::Relaxed) {
                break;
            }
            if handle.tx.receiver_count() == 0 && handle.created.elapsed() > Duration::from_secs(15)
            {
                break;
            }
            *handle.state.lock().unwrap() = StreamState::Starting;
            let mut stopped = false;
            match Command::new(&python)
                .args([
                    "-I",
                    &script.to_string_lossy(),
                    "--stdin-url",
                    &profile.width.to_string(),
                    &profile.fps.to_string(),
                    &profile.jpeg.to_string(),
                ])
                .stdout(Stdio::piped())
                .stdin(Stdio::piped())
                .stderr(Stdio::null())
                .kill_on_drop(true)
                .creation_flags(0x0800_0000)
                .spawn()
            {
                Err(_) => {
                    *handle.state.lock().unwrap() = StreamState::Down;
                }
                Ok(mut child) => {
                    #[cfg(windows)]
                    let _process_tree = child
                        .raw_handle()
                        .and_then(crate::process_job::ChildJob::attach);
                    if let Some(mut input) = child.stdin.take() {
                        if input
                            .write_all(format!("{source_url}\n").as_bytes())
                            .await
                            .is_err()
                        {
                            let _ = child.kill().await;
                            *handle.state.lock().unwrap() = StreamState::Down;
                            tokio::time::sleep(backoff).await;
                            continue;
                        }
                    }
                    let Some(mut out) = child.stdout.take() else {
                        *handle.state.lock().unwrap() = StreamState::Down;
                        tokio::time::sleep(backoff).await;
                        continue;
                    };
                    let mut buf: Vec<u8> = Vec::with_capacity(256 * 1024);
                    let mut chunk = vec![0u8; 65536];
                    let mut last_frame_at = Instant::now();
                    let mut frames_out: u64 = 0;
                    let mut received_frame = false;
                    let mut log_at = Instant::now();
                    let mut ticker = tokio::time::interval(Duration::from_millis(500));
                    ticker.tick().await;
                    loop {
                        tokio::select! {
                            n = out.read(&mut chunk) => match n {
                                Ok(0) | Err(_) => break,
                                Ok(n) => {
                                    buf.extend_from_slice(&chunk[..n]);
                                    if let Some(last_frame) = Self::extract(&mut buf, &handle.tx) {
                                        mgr.store_latest(&host, &last_frame);
                                        last_frame_at = Instant::now();
                                        *handle.last_frame.lock().unwrap() = Some(last_frame_at);
                                        *handle.state.lock().unwrap() = StreamState::Live;
                                        received_frame = true;
                                        frames_out += 1;
                                        backoff = Duration::from_millis(500);
                                    }
                                }
                            },
                            _ = ticker.tick() => {
                                if *mgr.profile.lock().unwrap() != profile {
                                    let _ = child.kill().await;
                                    reconfigure = true;
                                    break;
                                }
                                if log_at.elapsed() >= Duration::from_secs(5) {
                                    let secs = log_at.elapsed().as_secs_f64();
                                    println!("stream {host}: {} frames trong {:.1}s = {:.1} fps", frames_out, secs, frames_out as f64 / secs);
                                    frames_out = 0;
                                    log_at = Instant::now();
                                }
                                if !handle.alive.load(Ordering::Relaxed) || handle.tx.receiver_count() == 0 {
                                    let _ = child.kill().await;
                                    stopped = true;
                                    break;
                                }
                                if last_frame_at.elapsed() > Duration::from_secs(if received_frame { 4 } else { 19 }) {
                                    let _ = child.kill().await;
                                    break;
                                }
                            }
                        }
                    }
                }
            }
            if stopped || !handle.alive.load(Ordering::Relaxed) || handle.tx.receiver_count() == 0 {
                break;
            }
            *handle.state.lock().unwrap() = StreamState::Down;
            if reconfigure { continue; }
            if profile.substream && !fallback_main {
                fallback_main = true;
                continue;
            }
            tokio::time::sleep(backoff).await;
            backoff = (backoff * 2).min(Duration::from_secs(4));
        }
        mgr.remove(&host, &handle);
    }

    fn find(buf: &[u8], from: usize, needle: &[u8]) -> Option<usize> {
        if buf.len() < from + needle.len() {
            return None;
        }
        (from..=buf.len() - needle.len()).find(|&i| buf[i] == needle[0] && buf[i + 1] == needle[1])
    }

    fn extract(buf: &mut Vec<u8>, tx: &broadcast::Sender<Vec<u8>>) -> Option<Vec<u8>> {
        let mut last: Option<Vec<u8>> = None;
        loop {
            let Some(start) = Self::find(buf, 0, &[0xFF, 0xD8]) else {
                if buf.len() > 4_000_000 {
                    buf.clear();
                }
                return last;
            };
            if start > 0 {
                buf.drain(..start);
            }
            let Some(eoi) = Self::find(buf, 2, &[0xFF, 0xD9]) else {
                if buf.len() > 4_000_000 {
                    buf.clear();
                }
                return last;
            };
            let end = eoi + 2;
            let frame: Vec<u8> = buf[..end].to_vec();
            buf.drain(..end);
            let _ = tx.send(frame.clone());
            last = Some(frame);
        }
    }
}
