use eframe::egui;
use std::{
    path::PathBuf,
    sync::{mpsc, Arc, Mutex},
    thread,
    time::{Duration, Instant},
};

pub enum Control {
    Playing(bool),
    Seek(f64),
    Loop(bool),
    Speed(f64),
    Volume(f32),
    Profile(VideoProfile),
    Stop,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct VideoProfile {
    pub width: u32,
    pub height: u32,
    pub fps: u32,
}
impl VideoProfile {
    pub const GRID: Self = Self {
        width: 512,
        height: 288,
        fps: 20,
    };
    pub const FOCUS: Self = Self {
        width: 1920,
        height: 1080,
        fps: 30,
    };
    #[cfg(test)]
    pub const SOURCE: Self = Self {
        width: 0,
        height: 0,
        fps: 0,
    };
    pub(super) fn fitted(self, width: usize, height: usize) -> (usize, usize) {
        if self.width == 0 || self.height == 0 {
            return (width, height);
        }
        let scale = (self.width as f64 / width as f64)
            .min(self.height as f64 / height as f64)
            .min(1.);
        (
            ((width as f64 * scale) as usize / 2 * 2).max(2),
            ((height as f64 * scale) as usize / 2 * 2).max(2),
        )
    }
}
pub struct State {
    pub image: Option<egui::ColorImage>,
    pub sequence: u64,
    pub position: f64,
    pub duration: f64,
    pub playing: bool,
    pub error: Option<String>,
    pub looping: bool,
    pub speed: f64,
    pub volume: f32,
    pub audio_error: Option<String>,
    pub profile: VideoProfile,
    pub output_size: [usize; 2],
    pub decoder_mode: &'static str,
}
pub struct Player {
    pub state: Arc<Mutex<State>>,
    pub commands: mpsc::Sender<Control>,
}
impl Player {
    #[cfg(test)]
    pub fn open(path: PathBuf, duration: f64, ctx: egui::Context) -> Self {
        Self::open_with_playback(path, duration, ctx, true)
    }
    #[cfg(test)]
    pub fn open_with_playback(
        path: PathBuf,
        duration: f64,
        ctx: egui::Context,
        playing: bool,
    ) -> Self {
        Self::open_with_profile(path, duration, ctx, playing, VideoProfile::SOURCE)
    }
    pub fn open_with_profile(
        path: PathBuf,
        duration: f64,
        ctx: egui::Context,
        playing: bool,
        profile: VideoProfile,
    ) -> Self {
        let state = Arc::new(Mutex::new(State {
            image: None,
            sequence: 0,
            position: 0.,
            duration,
            playing,
            error: None,
            looping: true,
            speed: 1.,
            volume: 0.,
            audio_error: None,
            profile,
            output_size: [0, 0],
            decoder_mode: "starting",
        }));
        let (tx, rx) = mpsc::channel();
        let shared = state.clone();
        thread::spawn(move || {
            if let Err(error) = play(path, shared.clone(), rx, ctx.clone(), playing, profile) {
                shared.lock().unwrap().error = Some(error);
                ctx.request_repaint();
            }
        });
        Self {
            state,
            commands: tx,
        }
    }
}
impl Drop for Player {
    fn drop(&mut self) {
        let _ = self.commands.send(Control::Stop);
    }
}

#[cfg(windows)]
fn play(
    path: PathBuf,
    state: Arc<Mutex<State>>,
    commands: mpsc::Receiver<Control>,
    ctx: egui::Context,
    mut playing: bool,
    mut profile: VideoProfile,
) -> Result<(), String> {
    let mut decoder =
        Decoder::open(&path, profile).map_err(|e| format!("Không mở được video: {e}"))?;
    {
        let mut state = state.lock().unwrap();
        state.output_size = [decoder.width, decoder.height];
        state.decoder_mode = decoder.mode;
    }
    let mut looping = true;
    let mut anchor = Instant::now();
    let mut start = 0.;
    let mut seek_to = None;
    let mut pending = None;
    let mut speed = 1.;
    let mut audio: Option<AudioTrack> = None;
    let mut queued = None;
    if !playing {
        if let Some((time, image)) = decoder
            .frame()
            .map_err(|e| format!("Không đọc được video: {e}"))?
        {
            let mut state = state.lock().unwrap();
            state.position = time;
            state.output_size = image.size;
            state.profile = profile;
            state.decoder_mode = decoder.mode;
            state.image = Some(image);
            state.sequence += 1;
            ctx.request_repaint();
        }
    }
    loop {
        while let Some(command) = queued.take().or_else(|| commands.try_recv().ok()) {
            match command {
                Control::Stop => return Ok(()),
                Control::Profile(value) => {
                    if value != profile {
                        let position = state.lock().unwrap().position;
                        decoder = Decoder::open(&path, value)
                            .map_err(|e| format!("Video profile: {e}"))?;
                        profile = value;
                        pending = None;
                        seek_to = Some(position);
                    }
                }
                Control::Playing(value) => {
                    start = state.lock().unwrap().position;
                    anchor = Instant::now();
                    playing = value;
                    state.lock().unwrap().playing = value;
                    ctx.request_repaint();
                    if let Some(audio) = &audio {
                        if value {
                            audio.sink.play()
                        } else {
                            audio.sink.pause()
                        }
                    }
                }
                Control::Seek(value) => {
                    seek_to = Some(value.max(0.));
                }
                Control::Loop(value) => {
                    looping = value;
                    state.lock().unwrap().looping = value;
                }
                Control::Speed(value) => {
                    start = state.lock().unwrap().position;
                    anchor = Instant::now();
                    speed = value.clamp(0.25, 2.);
                    state.lock().unwrap().speed = speed;
                    if let Some(audio) = &audio {
                        audio.sink.set_speed(speed as f32);
                    }
                }
                Control::Volume(value) => {
                    let position = state.lock().unwrap().position;
                    if value > 0. && audio.is_none() {
                        match AudioTrack::open(&path, position, playing, speed) {
                            Ok(track) => audio = Some(track),
                            Err(error) => {
                                state.lock().unwrap().audio_error = Some(error);
                                continue;
                            }
                        }
                    }
                    if let Some(track) = &audio {
                        track.sink.set_volume(value.clamp(0., 1.));
                    }
                    state.lock().unwrap().volume = value.clamp(0., 1.);
                    if value == 0. {
                        audio = None;
                    }
                }
            }
        }
        if let Some(value) = seek_to.take() {
            decoder
                .seek(value)
                .map_err(|e| format!("Không tua được video: {e}"))?;
            start = value;
            anchor = Instant::now();
            state.lock().unwrap().position = value;
            if let Some(track) = &audio {
                track.seek(&path, value)?;
            }
            
            pending = decoder
                .frame_after(value)
                .map_err(|e| format!("Không đọc được video: {e}"))?;
            if !playing {
                if let Some((time, image)) = pending.take() {
                    let mut state = state.lock().unwrap();
                    state.position = time;
                    state.output_size = image.size;
                    state.profile = profile;
                    state.decoder_mode = decoder.mode;
                    state.image = Some(image);
                    state.sequence += 1;
                    ctx.request_repaint();
                }
            }
        }
        if !playing {
            match commands.recv_timeout(Duration::from_millis(250)) {
                Ok(command) => queued = Some(command),
                Err(mpsc::RecvTimeoutError::Disconnected) => return Ok(()),
                _ => {}
            }
            continue;
        }
        if pending.is_none() {
            pending = decoder
                .frame()
                .map_err(|e| format!("Không đọc được video: {e}"))?;
            if pending.is_none() {
                if looping {
                    seek_to = Some(0.);
                    continue;
                }
                playing = false;
                state.lock().unwrap().playing = false;
                ctx.request_repaint();
                continue;
            }
        }
        let now = start + anchor.elapsed().as_secs_f64() * speed;
        let interval = 1.
            / if profile.fps == 0 {
                30.
            } else {
                profile.fps as f64
            };
        if pending.as_ref().unwrap().0 < now - interval * 2. {
            pending = decoder
                .frame_after(now - interval)
                .map_err(|e| format!("Video catch-up: {e}"))?;
            if pending.is_none() {
                continue;
            }
        }
        let ahead = (pending.as_ref().unwrap().0 - now) / speed;
        if ahead > 0.003 {
            match commands.recv_timeout(Duration::from_secs_f64(ahead.min(0.05))) {
                Ok(command) => queued = Some(command),
                Err(mpsc::RecvTimeoutError::Disconnected) => return Ok(()),
                _ => {}
            }
            continue;
        }
        let (time, image) = pending.take().unwrap();
        let mut state = state.lock().unwrap();
        state.output_size = image.size;
        state.profile = profile;
        state.decoder_mode = decoder.mode;
        state.image = Some(image);
        state.position = time;
        state.sequence += 1;
        
    }
}

struct AudioTrack {
    sink: rodio::Sink,
    _stream: rodio::OutputStream,
}
impl AudioTrack {
    fn open(
        path: &std::path::Path,
        position: f64,
        playing: bool,
        speed: f64,
    ) -> Result<Self, String> {
        let file = std::fs::File::open(path).map_err(|_| "Không mở được âm thanh video.")?;
        let decoder =
            rodio::Decoder::try_from(file).map_err(|_| "Video không có âm thanh được hỗ trợ.")?;
        let mut stream = rodio::OutputStreamBuilder::open_default_stream()
            .map_err(|_| "Không mở được thiết bị âm thanh.")?;
        stream.log_on_drop(false);
        let sink = rodio::Sink::connect_new(stream.mixer());
        sink.pause();
        sink.append(decoder);
        if position > 0. {
            let _ = sink.try_seek(Duration::from_secs_f64(position));
        }
        sink.set_speed(speed as f32);
        if playing {
            sink.play();
        }
        Ok(Self {
            sink,
            _stream: stream,
        })
    }
    fn seek(&self, path: &std::path::Path, position: f64) -> Result<(), String> {
        if self.sink.empty() {
            let file = std::fs::File::open(path).map_err(|_| "Không mở được âm thanh video.")?;
            let decoder =
                rodio::Decoder::try_from(file).map_err(|_| "Không đọc được âm thanh video.")?;
            self.sink.append(decoder);
        }
        let _ = self.sink.try_seek(Duration::from_secs_f64(position));
        Ok(())
    }
}

#[cfg(not(windows))]
fn play(
    _: PathBuf,
    _: Arc<Mutex<State>>,
    _: mpsc::Receiver<Control>,
    _: egui::Context,
    _: bool,
    _: VideoProfile,
) -> Result<(), String> {
    Err("Trình phát này sử dụng Windows Media Foundation.".into())
}

#[cfg(windows)]
use windows::{
    core::{Interface, GUID, PCWSTR},
    Win32::{
        Media::MediaFoundation::*,
        System::{
            Com::{
                CoInitializeEx, CoUninitialize, StructuredStorage::PROPVARIANT,
                COINIT_MULTITHREADED,
            },
            Variant::VT_I8,
        },
    },
};

#[cfg(windows)]
struct MediaRuntime;
#[cfg(windows)]
impl MediaRuntime {
    fn new() -> windows::core::Result<Self> {
        unsafe {
            CoInitializeEx(None, COINIT_MULTITHREADED).ok()?;
            if let Err(error) = MFStartup(MF_VERSION, MFSTARTUP_FULL) {
                CoUninitialize();
                return Err(error);
            }
            Ok(Self)
        }
    }
}
#[cfg(windows)]
impl Drop for MediaRuntime {
    fn drop(&mut self) {
        unsafe {
            let _ = MFShutdown();
            CoUninitialize();
        }
    }
}

#[cfg(windows)]
struct Decoder {
    reader: IMFSourceReader,
    width: usize,
    height: usize,
    stride: i32,
    mode: &'static str,
    preroll: Option<(f64, egui::ColorImage)>,
    _gpu: Option<IMFDXGIDeviceManager>,
    _runtime: MediaRuntime,
}
#[cfg(windows)]
impl Decoder {
    fn open(path: &std::path::Path, profile: VideoProfile) -> windows::core::Result<Self> {
        let mut last = windows::core::Error::from_hresult(windows::Win32::Foundation::E_FAIL);
        for mode in ["d3d11", "advanced-software", "legacy-software"] {
            match Self::create(path, profile, mode).and_then(|mut decoder| {
                decoder.preroll = decoder.read_frame_after(0.)?;
                Ok(decoder)
            }) {
                Ok(decoder) => return Ok(decoder),
                Err(error) => last = error,
            }
        }
        Err(last)
    }
    fn create(
        path: &std::path::Path,
        profile: VideoProfile,
        mode: &'static str,
    ) -> windows::core::Result<Self> {
        unsafe {
            use std::os::windows::ffi::OsStrExt;
            use windows::Win32::{
                Foundation::HMODULE,
                Graphics::{Direct3D::*, Direct3D11::*},
            };
            let runtime = MediaRuntime::new()?;
            
            let normal = path.to_string_lossy();
            let normal = normal.strip_prefix(r"\\?\").unwrap_or(&normal);
            let path: Vec<u16> = std::ffi::OsStr::new(normal)
                .encode_wide()
                .chain(Some(0))
                .collect();
            let mut attributes = None;
            MFCreateAttributes(&mut attributes, 6)?;
            let attributes = attributes.unwrap();
            let mut gpu = None;
            if mode == "d3d11" {
                let (mut device, mut context) = (None, None);
                D3D11CreateDevice(
                    None,
                    D3D_DRIVER_TYPE_HARDWARE,
                    HMODULE::default(),
                    D3D11_CREATE_DEVICE_VIDEO_SUPPORT | D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                    Some(&[
                        D3D_FEATURE_LEVEL_11_0,
                        D3D_FEATURE_LEVEL_10_1,
                        D3D_FEATURE_LEVEL_10_0,
                    ]),
                    D3D11_SDK_VERSION,
                    Some(&mut device),
                    None,
                    Some(&mut context),
                )?;
                if let Some(context) = context {
                    let multithread = context.cast::<ID3D11Multithread>()?;
                    let _ = multithread.SetMultithreadProtected(true);
                }
                let mut token = 0;
                MFCreateDXGIDeviceManager(&mut token, &mut gpu)?;
                gpu.as_ref().unwrap().ResetDevice(&device.unwrap(), token)?;
                attributes.SetUnknown(&MF_SOURCE_READER_D3D_MANAGER, gpu.as_ref().unwrap())?;
                attributes.SetUINT32(&MF_SOURCE_READER_DISABLE_DXVA, 0)?;
                attributes.SetUINT32(&MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS, 1)?;
            }
            if mode == "legacy-software" {
                attributes.SetUINT32(&MF_SOURCE_READER_ENABLE_VIDEO_PROCESSING, 1)?;
            } else {
                attributes.SetUINT32(&MF_SOURCE_READER_ENABLE_ADVANCED_VIDEO_PROCESSING, 1)?;
            }
            let reader = MFCreateSourceReaderFromURL(PCWSTR(path.as_ptr()), &attributes)?;
            reader.SetStreamSelection(MF_SOURCE_READER_ALL_STREAMS.0 as u32, false)?;
            reader.SetStreamSelection(MF_SOURCE_READER_FIRST_VIDEO_STREAM.0 as u32, true)?;
            let native =
                reader.GetNativeMediaType(MF_SOURCE_READER_FIRST_VIDEO_STREAM.0 as u32, 0)?;
            let native_size = native.GetUINT64(&MF_MT_FRAME_SIZE)?;
            let (width, height) = profile.fitted(
                (native_size >> 32) as usize,
                (native_size & 0xffffffff) as usize,
            );
            let format = MFCreateMediaType()?;
            format.SetGUID(&MF_MT_MAJOR_TYPE, &MFMediaType_Video)?;
            format.SetGUID(&MF_MT_SUBTYPE, &MFVideoFormat_RGB32)?;
            if mode != "legacy-software" {
                format.SetUINT64(&MF_MT_FRAME_SIZE, ((width as u64) << 32) | height as u64)?;
                format.SetUINT64(&MF_MT_PIXEL_ASPECT_RATIO, (1u64 << 32) | 1)?;
                format.SetUINT32(&MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive.0 as u32)?;
                if profile.fps > 0 {
                    let rate = native
                        .GetUINT64(&MF_MT_FRAME_RATE)
                        .unwrap_or((30u64 << 32) | 1);
                    let original = (rate >> 32) as f64 / (rate as u32).max(1) as f64;
                    if original > profile.fps as f64 {
                        format.SetUINT64(&MF_MT_FRAME_RATE, ((profile.fps as u64) << 32) | 1)?;
                    }
                }
            }
            reader.SetCurrentMediaType(
                MF_SOURCE_READER_FIRST_VIDEO_STREAM.0 as u32,
                None,
                &format,
            )?;
            let actual =
                reader.GetCurrentMediaType(MF_SOURCE_READER_FIRST_VIDEO_STREAM.0 as u32)?;
            let size = actual.GetUINT64(&MF_MT_FRAME_SIZE)?;
            let (width, height) = ((size >> 32) as usize, (size & 0xffffffff) as usize);
            let stride = actual
                .GetUINT32(&MF_MT_DEFAULT_STRIDE)
                .map(|s| s as i32)
                .unwrap_or((width * 4) as i32);
            Ok(Self {
                reader,
                width,
                height,
                stride,
                mode,
                preroll: None,
                _gpu: gpu,
                _runtime: runtime,
            })
        }
    }
    fn seek(&mut self, seconds: f64) -> windows::core::Result<()> {
        unsafe {
            self.preroll = None;
            let mut position = PROPVARIANT::default();
            (*position.Anonymous.Anonymous).vt = VT_I8;
            (*position.Anonymous.Anonymous).Anonymous.hVal = (seconds * 10_000_000.) as i64;
            self.reader.SetCurrentPosition(&GUID::zeroed(), &position)
        }
    }
    fn frame(&mut self) -> windows::core::Result<Option<(f64, egui::ColorImage)>> {
        self.frame_after(0.)
    }
    fn frame_after(
        &mut self,
        minimum: f64,
    ) -> windows::core::Result<Option<(f64, egui::ColorImage)>> {
        if let Some(frame) = self.preroll.take() {
            if frame.0 + 0.001 >= minimum {
                return Ok(Some(frame));
            }
        }
        self.read_frame_after(minimum)
    }
    fn read_frame_after(
        &mut self,
        minimum: f64,
    ) -> windows::core::Result<Option<(f64, egui::ColorImage)>> {
        unsafe {
            loop {
                let (mut flags, mut timestamp, mut sample) = (0, 0, None);
                self.reader.ReadSample(
                    MF_SOURCE_READER_FIRST_VIDEO_STREAM.0 as u32,
                    0,
                    None,
                    Some(&mut flags),
                    Some(&mut timestamp),
                    Some(&mut sample),
                )?;
                if flags & MF_SOURCE_READERF_ENDOFSTREAM.0 as u32 != 0 {
                    return Ok(None);
                }
                let Some(sample) = sample else { continue };
                if timestamp as f64 / 10_000_000. + 0.001 < minimum {
                    continue;
                }
                let buffer = sample.ConvertToContiguousBuffer()?;
                let mut pixels = Vec::with_capacity(self.width * self.height);
                if let Ok(surface) = buffer.cast::<IMF2DBuffer>() {
                    let (mut pointer, mut stride) = (std::ptr::null_mut(), 0);
                    surface.Lock2D(&mut pointer, &mut stride)?;
                    if pointer.is_null() || (stride.unsigned_abs() as usize) < self.width * 4 {
                        surface.Unlock2D()?;
                        return Err(windows::core::Error::from_hresult(
                            windows::Win32::Foundation::E_FAIL,
                        ));
                    }
                    for y in 0..self.height {
                        let row = std::slice::from_raw_parts(
                            pointer.offset(y as isize * stride as isize),
                            self.width * 4,
                        );
                        pixels.extend(
                            row.chunks_exact(4)
                                .map(|p| egui::Color32::from_rgb(p[2], p[1], p[0])),
                        );
                    }
                    surface.Unlock2D()?;
                } else {
                    let (mut pointer, mut length) = (std::ptr::null_mut(), 0);
                    buffer.Lock(&mut pointer, None, Some(&mut length))?;
                    let stride = self.stride.unsigned_abs() as usize;
                    if pointer.is_null()
                        || stride < self.width * 4
                        || (length as usize) < stride * self.height
                    {
                        buffer.Unlock()?;
                        return Err(windows::core::Error::from_hresult(
                            windows::Win32::Foundation::E_FAIL,
                        ));
                    }
                    if stride >= self.width * 4 && length as usize >= stride * self.height {
                        for y in 0..self.height {
                            let source_y = if self.stride < 0 {
                                self.height - 1 - y
                            } else {
                                y
                            };
                            let row = std::slice::from_raw_parts(
                                pointer.add(source_y * stride),
                                self.width * 4,
                            );
                            pixels.extend(
                                row.chunks_exact(4)
                                    .map(|p| egui::Color32::from_rgb(p[2], p[1], p[0])),
                            );
                        }
                    }
                    buffer.Unlock()?;
                }
                return Ok(Some((
                    timestamp as f64 / 10_000_000.,
                    egui::ColorImage::new([self.width, self.height], pixels),
                )));
            }
        }
    }
}

#[cfg(all(test, windows))]
mod tests {
    use super::*;
    fn until(state: &Arc<Mutex<State>>, check: impl Fn(&State) -> bool) {
        let started = Instant::now();
        loop {
            {
                let state = state.lock().unwrap();
                assert!(state.error.is_none(), "{:?}", state.error);
                if check(&state) {
                    return;
                }
            }
            if started.elapsed() >= Duration::from_secs(8) {
                let state = state.lock().unwrap();
                panic!(
                    "Native decoder timed out: position={}, sequence={}, playing={}",
                    state.position, state.sequence, state.playing
                );
            }
            thread::sleep(Duration::from_millis(20));
        }
    }
    #[test]
    #[ignore = "Set FG_TEST_VIDEO to a processed MP4"]
    fn grid_profile_limits_pixels_and_focus_switch_keeps_paused_position() {
        let path = PathBuf::from(std::env::var_os("FG_TEST_VIDEO").unwrap());
        let player = Player::open_with_profile(
            path,
            16.295,
            egui::Context::default(),
            true,
            VideoProfile::GRID,
        );
        until(&player.state, |s| s.sequence >= 3);
        {
            let state = player.state.lock().unwrap();
            assert!(
                state.output_size[0] <= 512 && state.output_size[1] <= 288,
                "Grid output: {:?}, {}",
                state.output_size,
                state.decoder_mode
            );
            assert_eq!(state.image.as_ref().unwrap().size, state.output_size);
            eprintln!(
                "Grid decoder={}, output={:?}",
                state.decoder_mode, state.output_size
            );
        }
        player.commands.send(Control::Playing(false)).unwrap();
        until(&player.state, |s| !s.playing);
        let before_seek = player.state.lock().unwrap().sequence;
        player.commands.send(Control::Seek(8.)).unwrap();
        until(&player.state, |s| {
            s.position >= 7.99 && s.position < 8.15 && s.sequence > before_seek
        });
        let (position, sequence) = {
            let state = player.state.lock().unwrap();
            (state.position, state.sequence)
        };
        player
            .commands
            .send(Control::Profile(VideoProfile::FOCUS))
            .unwrap();
        until(&player.state, |s| {
            s.profile == VideoProfile::FOCUS && s.sequence > sequence
        });
        {
            let state = player.state.lock().unwrap();
            assert!(!state.playing);
            assert!((state.position - position).abs() < 0.1);
            assert!(state.output_size[0] > 512);
            assert_eq!(state.image.as_ref().unwrap().size, state.output_size);
        }
        player.commands.send(Control::Playing(true)).unwrap();
        until(&player.state, |s| s.playing && s.position > position + 0.2);
    }
    #[test]
    #[ignore = "Set FG_TEST_VIDEO to an existing processed MP4"]
    fn native_video_decodes_pauses_seeks_and_resumes() {
        let path = PathBuf::from(std::env::var_os("FG_TEST_VIDEO").expect("FG_TEST_VIDEO"))
            .canonicalize()
            .unwrap();
        let player = Player::open(path, 16.295, egui::Context::default());
        until(&player.state, |s| s.sequence >= 3);
        {
            let state = player.state.lock().unwrap();
            let image = state.image.as_ref().unwrap();
            assert!(image.width() > 100 && image.height() > 100);
            assert!(image
                .pixels
                .iter()
                .any(|p| p.r() > 30 || p.g() > 30 || p.b() > 30));
            if let Some(path) = std::env::var_os("FG_TEST_REFERENCE") {
                let reference = image::open(path).unwrap().to_rgba8();
                assert_eq!(
                    [reference.width() as usize, reference.height() as usize],
                    image.size
                );
                let error: f64 = image
                    .pixels
                    .iter()
                    .zip(reference.pixels())
                    .step_by(31)
                    .map(|(a, b)| {
                        (a.r().abs_diff(b[0]) as f64
                            + a.g().abs_diff(b[1]) as f64
                            + a.b().abs_diff(b[2]) as f64)
                            / 3.
                    })
                    .sum::<f64>()
                    / (image.pixels.len().div_ceil(31)) as f64;
                assert!(
                    error < 12.,
                    "Native frame orientation/color differs from reference: MAE {error}"
                );
            }
        }
        player.commands.send(Control::Playing(false)).unwrap();
        until(&player.state, |s| !s.playing);
        let paused = player.state.lock().unwrap().position;
        thread::sleep(Duration::from_millis(150));
        assert_eq!(paused, player.state.lock().unwrap().position);
        player.commands.send(Control::Seek(8.)).unwrap();
        until(&player.state, |s| s.position >= 7.99 && s.position < 8.15);
        assert!(!player.state.lock().unwrap().playing);
        player.commands.send(Control::Playing(true)).unwrap();
        until(&player.state, |s| s.position > 8.3 && s.playing);
    }
    #[test]
    #[ignore = "Set FG_TEST_VIDEO to an existing processed MP4"]
    fn grid_posters_stay_paused_and_players_keep_independent_positions() {
        let path = PathBuf::from(std::env::var_os("FG_TEST_VIDEO").unwrap());
        let ctx = egui::Context::default();
        let first = Player::open_with_playback(path.clone(), 16.295, ctx.clone(), false);
        let second = Player::open_with_playback(path, 16.295, ctx, false);
        until(&first.state, |s| s.sequence >= 1);
        until(&second.state, |s| s.sequence >= 1);
        let poster = second.state.lock().unwrap().sequence;
        first.commands.send(Control::Playing(true)).unwrap();
        until(&first.state, |s| s.position > 0.15);
        first.commands.send(Control::Playing(false)).unwrap();
        until(&first.state, |s| !s.playing);
        let paused = first.state.lock().unwrap().position;
        assert_eq!(second.state.lock().unwrap().sequence, poster);
        second.commands.send(Control::Seek(1.)).unwrap();
        until(&second.state, |s| {
            s.position >= 0.999 && s.position < 1.15 && s.sequence > poster
        });
        assert!(!second.state.lock().unwrap().playing);
        assert_eq!(first.state.lock().unwrap().position, paused);
        second.commands.send(Control::Speed(1.5)).unwrap();
        until(&second.state, |s| (s.speed - 1.5).abs() < 0.001);
    }
}
