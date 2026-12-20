use super::ui::FallGuardApp;
use eframe::egui::{self, Color32, RichText, Vec2};
use serde_json::{json, Value};
use std::{
    path::PathBuf,
    sync::mpsc,
    time::{Duration, Instant},
};

struct AuthFailure {
    message: String,
    unauthorized: bool,
}
impl From<&str> for AuthFailure {
    fn from(s: &str) -> Self {
        Self {
            message: s.to_owned(),
            unauthorized: false,
        }
    }
}
enum ResultEvent {
    Signed(Value, bool),
    Checked(Value),
    Ended,
    Failed(AuthFailure, bool),
}
fn glass_frame() -> egui::Frame {
    egui::Frame::new()
        .fill(Color32::from_rgba_unmultiplied(18, 18, 18, 220))
        .stroke(egui::Stroke::new(1.0_f32, Color32::from_white_alpha(24)))
        .corner_radius(12.)
}
fn copy_key_button(ui: &mut egui::Ui) -> egui::Response {
    let response = ui.add(
        egui::Button::new("")
            .frame(false)
            .min_size(Vec2::new(28., 44.)),
    );
    response.widget_info(|| {
        egui::WidgetInfo::labeled(
            egui::WidgetType::Button,
            ui.is_enabled(),
            "Sao chép Access Key",
        )
    });
    let center = response.rect.center();
    let stroke = egui::Stroke::new(
        1.0_f32,
        Color32::from_gray(if response.hovered() { 235 } else { 145 }),
    );
    ui.painter().rect_stroke(
        egui::Rect::from_min_size(center - Vec2::new(6., 7.), Vec2::new(9., 10.)),
        2.,
        stroke,
        egui::StrokeKind::Inside,
    );
    ui.painter().rect_filled(
        egui::Rect::from_min_size(center - Vec2::new(3., 4.), Vec2::new(9., 10.)),
        2.,
        Color32::from_gray(18),
    );
    ui.painter().rect_stroke(
        egui::Rect::from_min_size(center - Vec2::new(3., 4.), Vec2::new(9., 10.)),
        2.,
        stroke,
        egui::StrokeKind::Inside,
    );
    response.on_hover_text("Sao chép Access Key")
}
pub struct AuthShell {
    root: PathBuf,
    screenshot: Option<PathBuf>,
    capture_sent: bool,
    logo: egui::TextureHandle,
    started: Instant,
    last_check: Instant,
    dashboard: Option<FallGuardApp>,
    session: String,
    hint: String,
    key: String,
    created: String,
    register: bool,
    saved: bool,
    busy: bool,
    status: String,
    menu: bool,
    confirm_revoke: bool,
    tx: mpsc::Sender<ResultEvent>,
    rx: mpsc::Receiver<ResultEvent>,
}
fn call(
    root: &std::path::Path,
    action: &str,
    session: &str,
    key: &str,
) -> Result<Value, AuthFailure> {
    let cap = std::fs::read(root.join("data/logs/native-auth-cap.bin"))
        .ok()
        .and_then(|b| crate::imou::vault(&b, true).ok())
        .and_then(|b| String::from_utf8(b).ok())
        .ok_or("Không đọc được xác thực của máy này.")?;
    let client = reqwest::blocking::Client::builder()
        .timeout(Duration::from_secs(15))
        .build()
        .map_err(|_| "Không khởi tạo được kết nối.")?;
    let url = format!("http://127.0.0.1:8080/api/auth/{action}");
    let mut r = if action == "session" {
        client.get(url)
    } else {
        client.post(url).json(&json!({"key":key}))
    };
    r = r.header("X-FallGuard-Native", cap);
    if !session.is_empty() {
        r = r.bearer_auth(session)
    }
    let r = r
        .send()
        .map_err(|_| "Chưa kết nối được dịch vụ đăng nhập.")?;
    let status = r.status();
    let data: Value = r.json().map_err(|_| "Dịch vụ đăng nhập chưa sẵn sàng.")?;
    if !status.is_success() {
        return Err(AuthFailure {
            message: data["error"]
                .as_str()
                .unwrap_or("Chưa hoàn tất được thao tác.")
                .to_owned(),
            unauthorized: status.as_u16() == 401,
        });
    }
    Ok(data)
}
impl AuthShell {
    pub fn new(cc: &eframe::CreationContext<'_>, root: PathBuf) -> Self {
        FallGuardApp::configure(&cc.egui_ctx);
        let image = image::load_from_memory(include_bytes!("../../assets/fallguard-mark.png"))
            .unwrap()
            .into_rgba8();
        let logo = cc.egui_ctx.load_texture(
            "auth-logo",
            egui::ColorImage::from_rgba_unmultiplied(
                [image.width() as usize, image.height() as usize],
                image.as_raw(),
            ),
            egui::TextureOptions::LINEAR,
        );
        let (tx, rx) = mpsc::channel();
        let preview = std::env::args().any(|a| a == "--smoke-test")
            && std::env::args().any(|a| a == "--auth-preview" || a == "--account-preview");
        let session = std::fs::read(root.join("data/logs/native-user-session.bin"))
            .ok()
            .and_then(|b| crate::imou::vault(&b, true).ok())
            .and_then(|b| String::from_utf8(b).ok())
            .unwrap_or_default();
        let session = if preview { String::new() } else { session };
        let args: Vec<_> = std::env::args().collect();
        let screenshot = if preview {
            args.windows(2)
                .find(|p| p[0] == "--screenshot")
                .map(|p| PathBuf::from(&p[1]))
        } else {
            None
        };
        let mut s = Self {
            root,
            screenshot,
            capture_sent: false,
            logo,
            started: Instant::now(),
            last_check: Instant::now(),
            dashboard: None,
            session,
            hint: String::new(),
            key: String::new(),
            created: String::new(),
            register: false,
            saved: false,
            busy: false,
            status: String::new(),
            menu: false,
            confirm_revoke: false,
            tx,
            rx,
        };
        if preview && args.iter().any(|a| a == "--auth-register-preview") {
            s.register = true;
        }
        if preview && args.iter().any(|a| a == "--auth-created-preview") {
            s.created = "FGK_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA".into();
        }
        if preview && args.iter().any(|a| a == "--auth-selected-preview") {
            s.key = "WwWqWw abc 123".into();
        }
        if preview && args.iter().any(|a| a == "--auth-error-preview") {
            s.status="Access Key kh\u{00f4}ng \u{0111}\u{00fa}ng ho\u{1eb7}c \u{0111}\u{00e3} b\u{1ecb} thu h\u{1ed3}i.".into();
        }
        if preview && args.iter().any(|a| a == "--auth-created-saved-preview") {
            s.saved = true;
        }
        if preview && args.iter().any(|a| a == "--account-preview") {
            s.dashboard = Some(FallGuardApp::preview(&cc.egui_ctx, s.root.clone()));
            s.hint = "FGK_\u{2026}preview".into();
            s.menu = !args.iter().any(|a| a == "--empty-camera-preview");
        }
        if !s.session.is_empty() {
            s.request("session");
        }
        s
    }
    fn request(&mut self, action: &'static str) {
        if self.busy {
            return;
        }
        self.busy = true;
        self.status.clear();
        let (root, session, key, tx) = (
            self.root.clone(),
            self.session.clone(),
            self.key.trim().to_owned(),
            self.tx.clone(),
        );
        std::thread::spawn(move || {
            let result = call(&root, action, &session, &key);
            let event = match result {
                Ok(v) => match action {
                    "session" => ResultEvent::Checked(v),
                    "register" | "login" => ResultEvent::Signed(v, action == "register"),
                    _ => ResultEvent::Ended,
                },
                Err(e) => ResultEvent::Failed(e, action == "session"),
            };
            let _ = tx.send(event);
        });
    }
    fn enter(&mut self, ctx: &egui::Context, data: &Value) {
        if let Some(root) = data["data_root"].as_str() {
            self.dashboard = Some(FallGuardApp::authenticated(
                ctx,
                PathBuf::from(root),
                self.session.clone(),
            ));
            self.last_check = Instant::now();
        }
    }
    fn clear(&mut self) {
        self.dashboard = None;
        self.session.clear();
        self.created.clear();
        self.key.clear();
        self.hint.clear();
        self.menu = false;
        self.confirm_revoke = false;
        let _ = std::fs::remove_file(self.root.join("data/logs/native-user-session.bin"));
    }
    fn failed(&mut self, error: AuthFailure, session_check: bool) {
        if session_check {
            if error.unauthorized {
                self.clear();
            } else {
                self.dashboard = None;
                self.last_check = Instant::now();
            }
        }
        self.status = error.message;
    }
}
impl eframe::App for AuthShell {
    fn update(&mut self, ctx: &egui::Context, frame: &mut eframe::Frame) {
        if let Some(path) = &self.screenshot {
            let early = std::env::args().any(|a| a == "--splash-preview");
            if !self.capture_sent
                && self.started.elapsed() > Duration::from_secs(if early { 1 } else { 6 })
            {
                self.capture_sent = true;
                ctx.send_viewport_cmd(egui::ViewportCommand::Screenshot(egui::UserData::default()));
            }
            for e in ctx.input(|i| i.events.clone()) {
                if let egui::Event::Screenshot { image, .. } = e {
                    let pixels: Vec<_> = image.pixels.iter().flat_map(|p| p.to_array()).collect();
                    if let Some(image) = image::RgbaImage::from_raw(
                        image.width() as u32,
                        image.height() as u32,
                        pixels,
                    ) {
                        let _ = image.save(path);
                    }
                    ctx.send_viewport_cmd(egui::ViewportCommand::Close);
                }
            }
            if self.started.elapsed() > Duration::from_secs(15) {
                ctx.send_viewport_cmd(egui::ViewportCommand::Close);
            }
        }
        while let Ok(event) = self.rx.try_recv() {
            self.busy = false;
            match event {
                ResultEvent::Signed(data, created) => {
                    self.key.clear();
                    self.session = data["session"].as_str().unwrap_or("").to_owned();
                    self.hint = data["key_hint"].as_str().unwrap_or("").to_owned();
                    if created {
                        self.created = data["key"].as_str().unwrap_or("").to_owned();
                        self.saved = false;
                    } else {
                        if let Ok(b) = crate::imou::vault(self.session.as_bytes(), false) {
                            let _ = std::fs::write(
                                self.root.join("data/logs/native-user-session.bin"),
                                b,
                            );
                        }
                        self.enter(ctx, &data);
                    }
                }
                ResultEvent::Checked(data) => {
                    self.hint = data["key_hint"].as_str().unwrap_or("").to_owned();
                    if self.dashboard.is_none() && self.created.is_empty() {
                        self.enter(ctx, &data);
                    }
                }
                ResultEvent::Ended => {
                    self.clear();
                    self.status = "Đã đăng xuất.".into();
                }
                ResultEvent::Failed(e, session_check) => {
                    self.failed(e, session_check);
                }
            }
        }
        if self.started.elapsed() < Duration::from_secs(5) {
            egui::CentralPanel::default()
                .frame(egui::Frame::new().fill(Color32::BLACK))
                .show(ctx, |ui| {
                    let c = ui.max_rect().center();
                    let rect =
                        egui::Rect::from_center_size(c - Vec2::new(0., 22.), Vec2::splat(76.));
                    ui.put(rect, egui::Image::new((self.logo.id(), Vec2::splat(76.))));
                    let track =
                        egui::Rect::from_center_size(c + Vec2::new(0., 54.), Vec2::new(164., 3.));
                    ui.painter().rect_filled(track, 2., Color32::from_gray(35));
                    let t = (self.started.elapsed().as_secs_f32() / 1.35).fract();
                    let x = track.left() - 66. + t * 230.;
                    let moving =
                        egui::Rect::from_min_size(egui::pos2(x, track.top()), Vec2::new(66., 3.))
                            .intersect(track);
                    ui.painter().rect_filled(moving, 2., Color32::WHITE);
                });
            ctx.request_repaint_after(Duration::from_millis(16));
            return;
        }
        if let Some(dashboard) = &mut self.dashboard {
            dashboard.update(ctx, frame);
            if dashboard.account_menu_requested {
                dashboard.account_menu_requested = false;
                self.menu = !self.menu;
                self.confirm_revoke = false;
            }
            if self.menu {
                let anchor = dashboard.account_button_rect.unwrap_or_else(|| {
                    egui::Rect::from_min_size(
                        ctx.content_rect().right_top() - Vec2::new(160., 42.),
                        Vec2::new(80., 26.),
                    )
                });
                let action = super::account::show(
                    ctx,
                    anchor,
                    &self.hint,
                    self.busy,
                    &mut self.confirm_revoke,
                    &self.status,
                );
                if action.close {
                    self.menu = false;
                    self.confirm_revoke = false;
                }
                if self.screenshot.is_none() {
                    if action.logout {
                        self.request("logout");
                    }
                    if action.revoke {
                        self.request("revoke");
                    }
                }
            }
            if self.screenshot.is_none()
                && !self.busy
                && self.last_check.elapsed() > Duration::from_secs(3)
            {
                self.last_check = Instant::now();
                self.request("session");
            }
        } else {
            let mut login = false;
            let mut create = false;
            let mut proceed = false;
            let mut retry = false;
            let mut forget = false;
            egui::CentralPanel::default()
                .frame(egui::Frame::new().fill(Color32::from_gray(8)))
                .show(ctx, |_| {});
            let form=egui::Area::new(egui::Id::new("auth-form"))
                .anchor(egui::Align2::CENTER_CENTER, Vec2::ZERO)
                .movable(false)
                .show(ctx, |ui| {
                    let w = 360.;
                    ui.set_max_width(w);
                    ui.set_width(w);
                    ui.spacing_mut().item_spacing.y = 0.;
                    ui.vertical_centered(|ui| {
                        ui.image((self.logo.id(), Vec2::splat(38.)));
                        ui.add_space(10.);
                        ui.label(
                            RichText::new("F A L L G U A R D")
                                .size(11.)
                                .color(Color32::GRAY),
                        );
                        ui.add_space(10.);
                        ui.label(
                            RichText::new(if !self.created.is_empty() {
                                "Access Key của bạn."
                            } else if !self.session.is_empty() {
                                "Kết nối lại tài khoản."
                            } else if self.register {
                                "Tài khoản của riêng bạn."
                            } else {
                                "Chào mừng trở lại."
                            })
                            .size(28.)
                            .strong(),
                        );
                    });
                    ui.add_space(22.);
                    if !self.created.is_empty() {
                        ui.label("Access Key");ui.add_space(6.);
                        glass_frame().show(ui,|ui|{
                            ui.set_width(w-2.);ui.spacing_mut().item_spacing.x=0.;
                            ui.horizontal(|ui|{
                                let mut key=self.created.as_str();
                                let edit=super::inputs::show(ui,super::inputs::singleline(&mut key,"")
                                    .id(egui::Id::new("created-access-key")).min_size(Vec2::new(w-122.,44.)).desired_width(w-146.).frame(false)).response;
                                if edit.lost_focus()&&ui.input(|i|i.key_pressed(egui::Key::Enter))&&self.saved&&!self.busy{proceed=true;}
                                if copy_key_button(ui).clicked(){ctx.copy_text(self.created.clone());self.status="\u{0110}\u{00e3} sao ch\u{00e9}p Access Key.".into();}
                                proceed|=ui.add_enabled(self.saved&&!self.busy,egui::Button::new(RichText::new("\u{0110}\u{0103}ng nh\u{1ead}p").size(12.)).frame(false).min_size(Vec2::new(90.,44.))).clicked();
                            });
                        });
                        ui.add_space(14.);
                        ui.vertical_centered(|ui|{ui.checkbox(&mut self.saved,"T\u{00f4}i \u{0111}\u{00e3} l\u{01b0}u Access Key \u{1edf} n\u{01a1}i an to\u{00e0}n");});
                    } else if !self.session.is_empty() {
                        ui.label("Phiên đăng nhập được giữ an toàn trên máy này.");
                        ui.add_space(24.);
                        retry = ui
                            .add_enabled(
                                !self.busy,
                                egui::Button::new(if self.busy {
                                    "Đang kết nối…"
                                } else {
                                    "Thử kết nối lại"
                                })
                                .min_size(Vec2::new(w, 46.)),
                            )
                            .clicked();
                        ui.add_space(12.);
                        forget = ui.button("Dùng Access Key khác").clicked();
                    } else {
                        if !self.register {
                            ui.label("Access Key");
                            ui.add_space(6.);
                            let glass = egui::Frame::new()
                                .fill(Color32::from_rgba_unmultiplied(18, 18, 18, 220))
                                .stroke(egui::Stroke::new(1.0_f32, Color32::from_white_alpha(24)))
                                .corner_radius(12.)
                                .show(ui, |ui| {
                                    ui.set_width(w - 2.);
                                    ui.spacing_mut().item_spacing.x = 0.;
                                    ui.horizontal(|ui| {
                                        let edit = super::inputs::show(
                                            ui,
                                            super::inputs::singleline(
                                                &mut self.key,
                                                "FGK_\u{2026}",
                                            )
                                            .password(false)
                                            .char_limit(47)
                                            .min_size(Vec2::new(w - 94., 44.))
                                            .desired_width(w - 118.)
                                            .frame(false),
                                        )
                                        .response;
                                        if self.screenshot.is_some()
                                            && std::env::args()
                                                .any(|a| a == "--auth-selected-preview")
                                        {
                                            edit.request_focus();
                                            if let Some(mut state) =
                                                egui::TextEdit::load_state(ctx, edit.id)
                                            {
                                                state.cursor.set_char_range(Some(
                                                    egui::text::CCursorRange::two(
                                                        egui::text::CCursor::new(0),
                                                        egui::text::CCursor::new(
                                                            self.key.chars().count(),
                                                        ),
                                                    ),
                                                ));
                                                state.store(ctx, edit.id);
                                            }
                                        }
                                        if edit.lost_focus()
                                            && ui.input(|i| i.key_pressed(egui::Key::Enter))
                                            && !self.busy
                                            && !self.key.trim().is_empty()
                                        {
                                            login = true;
                                        }
                                        login |= ui
                                            .add_enabled(
                                                !self.busy && !self.key.trim().is_empty(),
                                                egui::Button::new(
                                                    RichText::new(if self.busy {
                                                        "\u{2026}"
                                                    } else {
                                                        "\u{0110}\u{0103}ng nh\u{1ead}p"
                                                    })
                                                    .size(12.),
                                                )
                                                .frame(false)
                                                .min_size(Vec2::new(90., 44.)),
                                            )
                                            .clicked();
                                    });
                                });
                            let r = glass.response.rect;
                            ui.painter().line_segment(
                                [
                                    egui::pos2(r.left() + 12., r.top() + 1.),
                                    egui::pos2(r.right() - 12., r.top() + 1.),
                                ],
                                egui::Stroke::new(1.0_f32, Color32::from_white_alpha(9)),
                            );
                        } else {
                            create = glass_frame().show(ui, |ui| {
                                ui.set_width(w - 2.);
                                ui.spacing_mut().button_padding = Vec2::new(12., 0.);
                                ui.add_enabled(!self.busy, egui::Button::new(
                                    RichText::new(if self.busy { "Đang kết nối…" } else { "Tạo Access Key +" }).size(12.)
                                ).fill(Color32::TRANSPARENT).stroke(egui::Stroke::NONE).min_size(Vec2::new(w - 2., 44.))).clicked()
                            }).inner;
                        }
                        ui.add_space(14.);
                        ui.vertical_centered(|ui| {
                            if ui
                                .add(
                                    egui::Button::new(if self.register {
                                        "Đã có key? Đăng nhập"
                                    } else {
                                        "Chưa có key? Đăng ký"
                                    })
                                    .frame(false),
                                )
                                .clicked()
                                && !self.busy
                            {
                                self.register = !self.register;
                                self.status.clear();
                            }
                        });
                    }
                });
            if !self.status.is_empty() {
                egui::Area::new(egui::Id::new("auth-status"))
                    .fixed_pos(egui::pos2(
                        form.response.rect.left(),
                        form.response.rect.bottom() + 12.,
                    ))
                    .movable(false)
                    .show(ctx, |ui| {
                        ui.set_width(360.);
                        ui.set_max_width(360.);
                        ui.vertical_centered(|ui| {
                            ui.add(
                                egui::Label::new(
                                    RichText::new(&self.status)
                                        .size(12.)
                                        .color(Color32::from_rgb(190, 165, 135)),
                                )
                                .wrap()
                                .halign(egui::Align::Center),
                            );
                        });
                    });
            }
            if login {
                self.request("login");
            }
            if create {
                self.request("register");
            }
            if forget {
                self.clear();
                self.status.clear();
            }
            if retry
                || (!self.session.is_empty()
                    && self.created.is_empty()
                    && !self.busy
                    && self.last_check.elapsed() > Duration::from_secs(5))
            {
                self.last_check = Instant::now();
                self.request("session");
            }
            if proceed && self.saved && !self.busy {
                self.created.clear();
                self.status.clear();
                if let Ok(b) = crate::imou::vault(self.session.as_bytes(), false) {
                    let _ = std::fs::write(self.root.join("data/logs/native-user-session.bin"), b);
                }
                self.request("session");
            }
        }
        ctx.request_repaint_after(Duration::from_millis(50));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn transient_failure_preserves_saved_session_but_revocation_forgets_it() {
        let root =
            std::env::temp_dir().join(format!("fg-native-auth-test-{}", uuid::Uuid::new_v4()));
        let logs = root.join("data/logs");
        std::fs::create_dir_all(&logs).unwrap();
        let file = logs.join("native-user-session.bin");
        std::fs::write(&file, b"encrypted-test-fixture").unwrap();
        let ctx = egui::Context::default();
        let (tx, rx) = mpsc::channel();
        let mut shell = AuthShell {
            root: root.clone(),
            screenshot: None,
            capture_sent: false,
            logo: ctx.load_texture(
                "test",
                egui::ColorImage::new([1, 1], vec![Color32::WHITE]),
                Default::default(),
            ),
            started: Instant::now(),
            last_check: Instant::now(),
            dashboard: None,
            session: "test-session".into(),
            hint: String::new(),
            key: String::new(),
            created: String::new(),
            register: false,
            saved: false,
            busy: false,
            status: String::new(),
            menu: false,
            confirm_revoke: false,
            tx,
            rx,
        };
        shell.failed(
            AuthFailure {
                message: "offline".into(),
                unauthorized: false,
            },
            true,
        );
        assert_eq!(shell.session, "test-session");
        assert!(file.is_file());
        shell.failed(
            AuthFailure {
                message: "expired".into(),
                unauthorized: true,
            },
            true,
        );
        assert!(shell.session.is_empty());
        assert!(!file.exists());
        for path in [logs, root.join("data"), root] {
            let _ = std::fs::remove_dir(path);
        }
    }
}
