# FallGuard — native Windows app in Rust

Open **`FallGuard.exe` in the project root**. It opens a Windows application
window; no browser or WebView is used. All dashboard widgets, settings, lists,
dialogs, playback controls and image rendering are implemented in Rust with
egui/eframe and OpenGL. Windows Media Foundation decodes processed MP4 videos
directly into Rust image textures, including pause, seek and looping.
Each tile also has speed, mute, full-screen and export controls. Rodio handles
video audio inside the native process; videos start muted.

The layout follows the existing dashboard: camera/video lists on the left,
video in the center, alerts/log on the right, with the same saved GPU settings.
Lists scroll after three entries with hidden scroll bars. Existing processed
videos are played as stored and are never reprocessed by the native UI.
Single view centers a fitted 16:9 image on both axes. Grid view includes all
cameras and videos, using three columns above four sources. Each video retains
its decoder, poster, playback position and controls when switching views. Grid
view plays all ready videos concurrently; focusing a tile never pauses another.
Each tile can be paused independently. Single view pauses hidden videos, and
returning to grid resumes all ready videos at their existing positions.

Playback prefers a hardware Direct3D 11 Media Foundation device and advanced
video processing, with software compatibility fallbacks. Grid output is capped
at 512x288 / 20 fps while single/full-screen output can use up to 1920x1080 /
30 fps, preserving aspect ratio and existing playback position. The UI consumes
the latest frames on a shared 30 fps render cadence; late frames are skipped
and paused decoders block on controls rather than polling. RGB pixels are
converted directly into opaque textures without an intermediate RGBA image.
Camera previews use the same size/frame-rate budget and JPEG decoder scaling;
hidden camera previews are not fetched. This only changes display work, not
the full camera stream used by the inference worker or stored result files.

Camera connection opens with an automatic LAN scan, selectable RTSP addresses
and credential fields. Settings use the same three-page structure as the web
reference, with a fixed header/footer and scrolling page content. AI settings
continue to use the relay API and its GPU acknowledgement. Alert/contact and
storage preferences persist locally. These preferences do not add a new
event-recording or automatic notification service. Telegram UI, credentials
and test-message handling have been removed. Legacy settings still load and
preserve contacts; removed channel fields are omitted on the next save. Storage usage is
measured from actual files; clearing previews does not remove uploaded videos.

## Build

```powershell
cargo build --release --manifest-path desktop/Cargo.toml
Copy-Item desktop/target/release/fallguard-desktop.exe FallGuard.exe
```

The executable finds the project through its location, so it can be opened from
Explorer without setting a terminal working directory. Keep it alongside this
project's `data`, `.venv`, `.env` and backend files. This development build is not
a standalone installer or a bundle for copying to a different computer.

The existing Rust/Axum service runs in the application's background runtime.
The existing Python camera/relay helpers and remote CUDA worker remain the AI
transport/inference layer. The app starts the local relay if it is absent and
reuses an existing one. The Cloudflare tunnel and remote GPU session still need
to be available. Existing camera credentials and data are reused.
The local camera catalog is authoritative after it has been configured; cloud
bootstrap is used only for an empty catalog, so older cloud IPs cannot replace a
camera address repaired on the local network.

Closing the native window stops a backend owned by that window. Windows Job
Objects own camera subprocess trees, including virtualenv launchers, to avoid
orphan readers. Reopening the exe focuses an already-open FallGuard window.

For backend-only development, run `fallguard-desktop.exe --headless`.
The browser dashboard endpoints remain available for diagnostics.

## Verification

```powershell
cargo test --manifest-path desktop/Cargo.toml
$env:FG_TEST_VIDEO = (Resolve-Path data/videos/<id>/result.mp4).Path
cargo test --manifest-path desktop/Cargo.toml native_video_decodes -- --ignored
```

`--smoke-test --screenshot <absolute-path.png>` opens the native window, plays a
ready video, exports its rendered image plus a JSON report, then closes.
`--settings-preview` opens the settings dialog for visual QA.
`--grid-preview`, `--camera-preview`, `--scan-preview`,
`--settings-alerts-preview` and `--settings-storage-preview` select other smoke
test views. Smoke runs do not overwrite saved window or source preferences.
`--grid-preview` also selects grid on normal startup. `--telemetry <existing-dir/file.json>`
writes local playback diagnostics once per second, including mode, per-video
position/frame counts, output size and decoder path, for reproducible profiling.
