mod account;
mod auth_shell;
mod client;
mod inputs;
mod layout;
pub(crate) mod media;
pub(crate) mod preferences;
mod scanner;
mod ui;

use std::{path::PathBuf, time::Duration};

fn icon() -> eframe::egui::IconData {
    let image = image::load_from_memory(include_bytes!("../../assets/fallguard-logo.png"))
        .expect("embedded FallGuard icon")
        .into_rgba8();
    let (width, height) = image.dimensions();
    eframe::egui::IconData {
        rgba: image.into_raw(),
        width,
        height,
    }
}

pub fn launch() {
    let root = crate::resolve_root();
    let _ = std::env::set_current_dir(&root);
    let _ = std::fs::create_dir_all(root.join("data/logs"));
    let panic_log = root.join("data/logs/native-panic.log");
    std::panic::set_hook(Box::new(move |info| {
        use std::io::Write;
        if let Ok(mut file) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&panic_log)
        {
            let _ = writeln!(file, "{} {info}", chrono::Local::now());
            if cfg!(debug_assertions) {
                let _ = writeln!(file, "{}", std::backtrace::Backtrace::force_capture());
            }
        }
    }));
    let arguments: Vec<String> = std::env::args().collect();
    let headless = arguments.iter().any(|argument| argument == "--headless");
    let smoke = arguments.iter().any(|argument| argument == "--smoke-test");
    #[cfg(windows)]
    if !headless && !smoke {
        use windows::{
            core::{w, PCWSTR},
            Win32::UI::WindowsAndMessaging::*,
        };
        unsafe {
            if let Ok(window) = FindWindowW(PCWSTR::null(), w!("FallGuard")) {
                let _ = ShowWindow(window, SW_RESTORE);
                let _ = SetForegroundWindow(window);
                return;
            }
        }
    }

    let runtime = tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
        .expect("Tokio runtime");
    let (ready_tx, ready_rx) = std::sync::mpsc::channel();
     
     
    let existing = std::net::TcpStream::connect_timeout(
        &"127.0.0.1:8080".parse().unwrap(),
        Duration::from_millis(250),
    )
    .is_ok();
    if !existing {
        runtime.spawn(crate::run_server(root.clone(), ready_tx));
        match ready_rx.recv_timeout(Duration::from_secs(10)) {
            Ok(Ok(())) => {}
            result => {
                let message = match result {
                    Ok(Err(message)) => message,
                    _ => "Không khởi động được dịch vụ FallGuard.".into(),
                };
                rfd::MessageDialog::new()
                    .set_title("FallGuard")
                    .set_description(message)
                    .set_level(rfd::MessageLevel::Error)
                    .show();
                return;
            }
        }
    }
    if headless {
        runtime.block_on(std::future::pending::<()>());
        return;
    }
    let screenshot = arguments
        .windows(2)
        .find(|pair| pair[0] == "--screenshot")
        .map(|pair| PathBuf::from(&pair[1]));
    let monitor_root = root.clone();
    let options = eframe::NativeOptions {
        viewport: eframe::egui::ViewportBuilder::default()
            .with_title("FallGuard")
            .with_icon(std::sync::Arc::new(icon()))
            .with_inner_size([1366., 820.])
            .with_min_inner_size([1040., 650.])
             
            .with_clamp_size_to_monitor_size(!smoke)
            .with_app_id("FallGuard.Native"),
        renderer: eframe::Renderer::Glow,
        centered: true,
        persist_window: !smoke,
        ..Default::default()
    };
    if let Err(error) = eframe::run_native(
        "FallGuard",
        options,
        Box::new(move |cc| {
            if smoke && !std::env::args().any(|a| a == "--auth-preview" || a == "--account-preview")
            {
                Ok(Box::new(ui::FallGuardApp::new(cc, root, screenshot, smoke)))
            } else {
                Ok(Box::new(auth_shell::AuthShell::new(cc, root)))
            }
        }),
    ) {
        rfd::MessageDialog::new()
            .set_title("FallGuard")
            .set_description(format!("Không mở được cửa sổ FallGuard: {error}"))
            .set_level(rfd::MessageLevel::Error)
            .show();
    }
    if !existing && !smoke {
        runtime.block_on(handoff_on_exit(&monitor_root));
    }
    runtime.shutdown_timeout(Duration::from_secs(2));
}

async fn handoff_on_exit(root: &std::path::Path) {
    let Some(session) = std::fs::read(root.join("data/logs/native-user-session.bin"))
        .ok()
        .and_then(|b| crate::imou::vault(&b, true).ok())
        .and_then(|b| String::from_utf8(b).ok())
        .filter(|s| !s.is_empty()) else { return };
    let Ok(client) = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(10)).build() else { return };
    let Ok(status) = client.get("http://127.0.0.1:8080/api/cloud-status")
        .header("X-FallGuard-Client", "native").bearer_auth(&session)
        .timeout(Duration::from_secs(3)).send().await else { return };
    let Ok(state) = status.json::<serde_json::Value>().await else { return };
    if state["enabled"].as_bool() != Some(true) { return; }
    let result = client.post("https://fallguard.hlounh.workers.dev/api/shared-monitor")
        .bearer_auth(session).json(&serde_json::json!({"enabled":true})).send().await;
    if !matches!(result, Ok(r) if r.status().is_success()) {
        eprintln!("FallGuard: không thể chuyển camera sang giám sát nền.");
    }
}
