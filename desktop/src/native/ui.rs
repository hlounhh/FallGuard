mod forms;
mod linking;
use super::{
    client::{Command, Event, NativeClient, Settings, Snapshot, SourceKey},
    media::{Control, Player, VideoProfile},
};
use eframe::egui::{
    self, Align, Align2, Color32, FontId, Frame, Layout, Margin, Rect, RichText, Sense, Stroke,
    Vec2,
};
use std::{
    collections::{HashMap, HashSet, VecDeque},
    path::PathBuf,
    time::{Duration, Instant},
};

const BG: Color32 = Color32::BLACK;
const SURFACE: Color32 = Color32::from_rgb(8, 8, 8);
const HOVER: Color32 = Color32::from_rgb(16, 16, 16);
const BORDER: Color32 = Color32::from_rgb(27, 27, 27);
const TEXT: Color32 = Color32::from_rgb(245, 245, 245);
const MUTED: Color32 = Color32::from_rgb(138, 138, 138);
const GREEN: Color32 = Color32::from_rgb(76, 175, 109);
const RED: Color32 = Color32::from_rgb(255, 68, 68);
const AMBER: Color32 = Color32::from_rgb(255, 176, 32);
const LIVE_FRAME_AGE: Duration = Duration::from_secs(2);

#[derive(Clone, serde::Serialize, serde::Deserialize)]
#[serde(default)]
struct Preferences {
    selected: Option<SourceKey>,
    single: bool,
    sound: bool,
    notices: bool,
}
impl Default for Preferences {
    fn default() -> Self {
        Self {
            selected: None,
            single: true,
            sound: true,
            notices: true,
        }
    }
}
struct Texture {
    handle: egui::TextureHandle,
    sequence: u64,
    at: Instant,
}
struct VideoView {
    player: Player,
    texture: Option<Texture>,
    alerted: HashSet<usize>,
    previous: f64,
    seek_drag: Option<f64>,
    profile: VideoProfile,
}
#[derive(Clone)]
struct Source {
    key: SourceKey,
    name: String,
    detail: String,
    status: String,
}
enum Dialog {
    Rename(Source, String),
    Delete(Source),
    Camera,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum RowAction {
    Select,
    Rename,
    Delete,
}
struct SourceRow {
    response: egui::Response,
    action: Option<RowAction>,
    #[cfg(test)]
    hovered: bool,
    #[cfg(test)]
    edit_rect: Rect,
    #[cfg(test)]
    delete_rect: Rect,
}

 
 
fn source_row(ui: &mut egui::Ui, source: &Source, selected: bool) -> SourceRow {
    let id = ui.make_persistent_id(("source-row", &source.key));
    let (rect, _) = ui.allocate_exact_size(Vec2::new(ui.available_width(), 52.), Sense::hover());
    let response = ui.interact(rect, id, Sense::click());
     
    let hovered = ui.rect_contains_pointer(rect);
    let fade = ui
        .ctx()
        .animate_bool_with_time(id.with("hover"), hovered, 0.10);
    let gray = (8. + 8. * fade).round() as u8;
    ui.painter().rect_filled(
        rect,
        6,
        if selected {
            HOVER
        } else {
            Color32::from_gray(gray)
        },
    );
    if selected {
        ui.painter().line_segment(
            [
                rect.left_top() + Vec2::new(0., 4.),
                rect.left_bottom() - Vec2::new(0., 4.),
            ],
            Stroke::new(2.0_f32, TEXT),
        );
    }
     
    let title = Rect::from_min_max(
        rect.min + Vec2::new(10., 7.),
        egui::pos2(rect.right() - 48., rect.top() + 27.),
    );
    ui.painter()
        .with_clip_rect(title.intersect(ui.clip_rect()))
        .text(
            title.left_center(),
            Align2::LEFT_CENTER,
            &source.name,
            FontId::proportional(12.),
            TEXT,
        );
    let detail = Rect::from_min_max(
        rect.min + Vec2::new(10., 28.),
        egui::pos2(rect.right() - 48., rect.top() + 46.),
    );
    ui.painter()
        .with_clip_rect(detail.intersect(ui.clip_rect()))
        .text(
            detail.left_center(),
            Align2::LEFT_CENTER,
            &source.detail,
            FontId::proportional(11.),
            MUTED,
        );
    let edit_rect = Rect::from_center_size(
        egui::pos2(rect.right() - 36., rect.center().y),
        Vec2::splat(20.),
    );
    let delete_rect = Rect::from_center_size(
        egui::pos2(rect.right() - 14., rect.center().y),
        Vec2::splat(20.),
    );
     
    let edit = ui.interact(edit_rect, id.with("rename"), Sense::click());
    let delete = ui.interact(delete_rect, id.with("delete"), Sense::click());
    if fade > 0. {
        let alpha = (fade * 255.).round() as u8;
        let icon = |color: Color32| {
            Color32::from_rgba_unmultiplied(color.r(), color.g(), color.b(), alpha)
        };
        for (button, over) in [(edit_rect, edit.hovered()), (delete_rect, delete.hovered())] {
            if over {
                ui.painter().rect_filled(button, 4, icon(BORDER));
            }
        }
        let c = edit_rect.center();
        let stroke = Stroke::new(1.2_f32, icon(if edit.hovered() { TEXT } else { MUTED }));
        ui.painter().add(egui::Shape::closed_line(
            vec![
                c + Vec2::new(-5., 5.),
                c + Vec2::new(-4., 1.),
                c + Vec2::new(3., -6.),
                c + Vec2::new(6., -3.),
                c + Vec2::new(-1., 4.),
            ],
            stroke,
        ));
        ui.painter()
            .line_segment([c + Vec2::new(1., -4.), c + Vec2::new(4., -1.)], stroke);
        let c = delete_rect.center();
        let stroke = Stroke::new(1.2_f32, icon(if delete.hovered() { RED } else { MUTED }));
        ui.painter().rect_stroke(
            Rect::from_center_size(c + Vec2::new(0., 1.), Vec2::new(8., 10.)),
            1,
            stroke,
            egui::StrokeKind::Inside,
        );
        ui.painter()
            .line_segment([c + Vec2::new(-6., -5.), c + Vec2::new(6., -5.)], stroke);
        ui.painter()
            .line_segment([c + Vec2::new(-2., -7.), c + Vec2::new(2., -7.)], stroke);
    }
    let action = if edit.clicked() {
        Some(RowAction::Rename)
    } else if delete.clicked() {
        Some(RowAction::Delete)
    } else if response.clicked() {
        Some(RowAction::Select)
    } else {
        None
    };
    SourceRow {
        response,
        action,
        #[cfg(test)]
        hovered,
        #[cfg(test)]
        edit_rect,
        #[cfg(test)]
        delete_rect,
    }
}

pub struct FallGuardApp {
    pub account_menu_requested: bool,
    pub account_button_rect: Option<Rect>,
    brand_logo: Option<egui::TextureHandle>,
    link_icons: HashMap<&'static str, egui::TextureHandle>,
    #[cfg(test)]
    zalo_qr_bounds: Option<(Rect, Rect)>,
    root: PathBuf,
    client: NativeClient,
    snapshot: Snapshot,
    preferences: Preferences,
    textures: HashMap<String, Texture>,
    video_views: HashMap<String, VideoView>,
    last_selected: Option<SourceKey>,
    last_single: Option<bool>,
    fullscreen_video: Option<String>,
    qa_applied: bool,
    logs: VecDeque<(String, String)>,
    fall_notices: VecDeque<(String, String)>,
    hovered_notice: Option<String>,
    dismissed_incidents: HashSet<String>,
    toast: Option<(String, Instant)>,
    busy: bool,
    settings_open: bool,
    settings_tab: usize,
    show_emergency_contacts: bool,
    zalo_open: bool,
    zalo_opening: bool,
    zalo_value: serde_json::Value,
    zalo_pair: Option<serde_json::Value>,
    zalo_loading: bool,
    zalo_generation: u64,
    zalo_last_poll: Instant,
    zalo_message: String,
    draft: Option<Settings>,
    settings_error: Option<String>,
    dialog: Option<Dialog>,
    dialog_error: Option<String>,
    camera_host: String,
    camera_name: String,
    camera_password: String,
    camera_serial: String,
    camera_remote_enabled: bool,
    camera_check_result: Option<String>,
    camera_remote: bool,
    imou_serial: String,
    remote_password_focus: bool,
    qr_scanner: Option<super::scanner::Scanner>,
    qr_texture: Option<Texture>,
    qr_attempted: bool,
    scan_results: Vec<String>,
    seen: HashSet<String>,
    history_loaded: bool,
    pending_selection: Option<Instant>,
    started: Instant,
    screenshot: Option<PathBuf>,
    screenshot_sent: bool,
    telemetry: Option<PathBuf>,
    last_telemetry: Instant,
    smoke: bool,
    local: super::preferences::LocalSettings,
    local_draft: super::preferences::LocalSettings,
    pending_ai_save: Option<Settings>,
    notification_draft: [bool; 2],
    contact_name: String,
    contact_phone: String,
    scanning: bool,
    scan_finished: bool,
}

fn card() -> Frame {
    Frame::new()
        .fill(SURFACE)
        .stroke(Stroke::new(1.0_f32, BORDER))
        .corner_radius(12)
        .inner_margin(16)
}
fn text(value: impl Into<String>) -> RichText {
    RichText::new(value).size(12.).color(TEXT)
}
fn small(value: impl Into<String>) -> RichText {
    RichText::new(value).size(11.).color(MUTED)
}
fn semibold(size: f32) -> FontId {
    FontId::new(size, egui::FontFamily::Name("semibold".into()))
}
fn strong(value: impl Into<String>) -> RichText {
    text(value).font(semibold(12.))
}
fn notification_heading(ui: &mut egui::Ui, title: &str, stamp: &str, color: Color32) {
    ui.horizontal_top(|ui| {
        let title_width = (ui.available_width() - 65.).max(0.);
        ui.allocate_ui_with_layout(Vec2::new(title_width, 16.), Layout::left_to_right(Align::Min), |ui| {
            ui.add(egui::Label::new(strong(title).color(color)).wrap());
        });
        ui.with_layout(Layout::right_to_left(Align::Min), |ui| {
            ui.label(small(stamp));
        });
    });
}
fn notice_card(
    ui: &mut egui::Ui,
    id: &str,
    title: &str,
    stamp: &str,
    body: &str,
    border: Color32,
    hovered_id: Option<&str>,
    next_hovered: &mut Option<String>,
) -> egui::Response {
    let is_hovered = hovered_id == Some(id);
    let inner = Frame::new()
        .fill(if is_hovered { Color32::from_gray(32) } else { HOVER })
        .stroke(Stroke::new(1.0_f32, border))
        .corner_radius(6)
        .inner_margin(10)
        .show(ui, |ui| {
            ui.set_width(ui.available_width());
            notification_heading(ui, title, stamp, border);
            ui.add(egui::Label::new(small(body)).wrap());
            if is_hovered {
                ui.add_space(3.);
                ui.label(small("Đã xác nhận").color(MUTED));
            }
        });
    let response = ui
        .interact(inner.response.rect, ui.make_persistent_id(("notice", id)), egui::Sense::click())
        .on_hover_cursor(egui::CursorIcon::PointingHand);
    if ui.rect_contains_pointer(inner.response.rect) {
        *next_hovered = Some(id.to_owned());
    }
    if is_hovered != (next_hovered.as_deref() == Some(id)) {
        ui.ctx().request_repaint();
    }
    response
}
fn primary_button(ui: &mut egui::Ui, label: &str, width: f32, height: f32) -> egui::Response {
    ui.add_sized(
        Vec2::new(width, height),
        egui::Button::new(RichText::new(label).font(semibold(13.)).color(BG))
            .fill(TEXT)
            .stroke(Stroke::NONE)
            .corner_radius(24),
    )
}
fn empty_camera_tile(ui: &mut egui::Ui, rect: Rect) -> egui::Response {
    ui.painter().rect_filled(rect, 10, BG);
    ui.painter().rect_stroke(
        rect,
        10,
        Stroke::new(1.0_f32, BORDER),
        egui::StrokeKind::Inside,
    );
    let button = Rect::from_center_size(
        rect.center(),
        Vec2::new(180_f32.min((rect.width() - 32.).max(0.)), 38.),
    );
    ui.put(
        button,
        egui::Button::new(strong("Kết nối camera").size(12.).color(TEXT))
            .fill(HOVER)
            .stroke(Stroke::new(1.0_f32, Color32::from_gray(36)))
            .corner_radius(20),
    )
}
#[derive(Clone, Copy)]
enum MediaIcon {
    Play,
    Pause,
    Muted,
    Volume,
    Fullscreen,
    More,
}
fn paint_media_icon(painter: &egui::Painter, rect: Rect, icon: MediaIcon, color: Color32) {
    let c = rect.center();
    let stroke = Stroke::new(1.5_f32, color);
    match icon {
        MediaIcon::Play => {
            painter.add(egui::Shape::convex_polygon(
                vec![
                    c + Vec2::new(-4., -6.),
                    c + Vec2::new(6., 0.),
                    c + Vec2::new(-4., 6.),
                ],
                color,
                Stroke::NONE,
            ));
        }
        MediaIcon::Pause => {
            for x in [-3., 3.] {
                painter.rect_filled(
                    Rect::from_center_size(c + Vec2::new(x, 0.), Vec2::new(3., 12.)),
                    0,
                    color,
                );
            }
        }
        MediaIcon::Muted | MediaIcon::Volume => {
            painter.add(egui::Shape::closed_line(
                vec![
                    c + Vec2::new(-7., -3.),
                    c + Vec2::new(-3., -3.),
                    c + Vec2::new(2., -7.),
                    c + Vec2::new(2., 7.),
                    c + Vec2::new(-3., 3.),
                    c + Vec2::new(-7., 3.),
                ],
                stroke,
            ));
            if matches!(icon, MediaIcon::Muted) {
                painter.line_segment([c + Vec2::new(-8., -8.), c + Vec2::new(8., 8.)], stroke);
            } else {
                painter.add(egui::Shape::line(
                    vec![
                        c + Vec2::new(5., -5.),
                        c + Vec2::new(8., 0.),
                        c + Vec2::new(5., 5.),
                    ],
                    stroke,
                ));
            }
        }
        MediaIcon::Fullscreen => {
            for (x, y) in [(-1., -1.), (1., -1.), (1., 1.), (-1., 1.)] {
                painter.add(egui::Shape::line(
                    vec![
                        c + Vec2::new(x * 3., y * 7.),
                        c + Vec2::new(x * 7., y * 7.),
                        c + Vec2::new(x * 7., y * 3.),
                    ],
                    stroke,
                ));
            }
        }
        MediaIcon::More => {
            for y in [-5., 0., 5.] {
                painter.circle_filled(c + Vec2::new(0., y), 1.4, color);
            }
        }
    }
}
fn pill(ui: &mut egui::Ui, label: &str, active: bool, color: Color32) -> egui::Response {
    ui.add(
        egui::Button::new(
            RichText::new(label)
                .size(11.)
                .color(if active && color == TEXT { BG } else { color }),
        )
        .fill(if active && color == TEXT {
            TEXT
        } else if active {
            HOVER
        } else {
            BG
        })
        .stroke(Stroke::new(1.0_f32, if active { color } else { BORDER }))
        .corner_radius(20)
        .min_size(Vec2::new(58., 25.)),
    )
}
fn status(ui: &mut egui::Ui, color: Color32, label: &str) {
    let (rect, _) = ui.allocate_exact_size(Vec2::splat(8.), Sense::hover());
    ui.painter().circle_filled(rect.center(), 3.5, color);
    ui.label(text(label).size(13.).color(MUTED));
}
fn nav_button(ui: &mut egui::Ui, index: usize, label: &str, selected: bool) -> egui::Response {
    let (rect, response) = ui.allocate_exact_size(Vec2::new(180., 44.), Sense::click());
    let color = if selected { TEXT } else { MUTED };
    ui.painter().rect_filled(
        rect,
        6,
        if selected || response.hovered() {
            HOVER
        } else {
            BG
        },
    );
    if selected {
        ui.painter().rect_stroke(
            rect,
            6,
            Stroke::new(1.0_f32, TEXT),
            egui::StrokeKind::Inside,
        );
    }
    let c = rect.left_center() + Vec2::new(19., 0.);
    let stroke = Stroke::new(1.3_f32, color);
    match index {
        0 => {
            ui.painter().circle_stroke(c, 3.5, stroke);
            for index in 0..8 {
                let angle = index as f32 * std::f32::consts::TAU / 8.;
                let direction = Vec2::new(angle.cos(), angle.sin());
                ui.painter()
                    .line_segment([c + direction * 6., c + direction * 8.], stroke);
            }
        }
        1 => {
            ui.painter().add(egui::Shape::line(
                vec![
                    c + Vec2::new(-7., 5.),
                    c + Vec2::new(-5., 2.),
                    c + Vec2::new(-4., -4.),
                    c + Vec2::new(0., -7.),
                    c + Vec2::new(4., -4.),
                    c + Vec2::new(5., 2.),
                    c + Vec2::new(7., 5.),
                    c + Vec2::new(-7., 5.),
                ],
                stroke,
            ));
            ui.painter()
                .circle_filled(c + Vec2::new(0., 8.), 1.4, color);
        }
        3 => {
            ui.painter()
                .circle_stroke(c + Vec2::new(-3., 3.), 5., stroke);
            ui.painter()
                .circle_stroke(c + Vec2::new(3., -3.), 5., stroke);
        }
        _ => {
            for y in [-5., 4.] {
                ui.painter().rect_stroke(
                    Rect::from_center_size(c + Vec2::new(0., y), Vec2::new(16., 6.)),
                    1,
                    stroke,
                    egui::StrokeKind::Inside,
                );
                ui.painter().circle_filled(c + Vec2::new(-5., y), 1., color);
            }
        }
    }
    ui.painter().with_clip_rect(rect.shrink(8.)).text(
        rect.left_center() + Vec2::new(36., 0.),
        Align2::LEFT_CENTER,
        label,
        semibold(12.),
        color,
    );
    response
}
fn toggle(ui: &mut egui::Ui, value: &mut bool) -> egui::Response {
    let (rect, response) = ui.allocate_exact_size(Vec2::new(34., 18.), Sense::click());
    if response.clicked() {
        *value = !*value;
    }
    ui.painter()
        .rect_filled(rect, 9, if *value { TEXT } else { BORDER });
    ui.painter().circle_filled(
        egui::pos2(
            if *value {
                rect.right() - 9.
            } else {
                rect.left() + 9.
            },
            rect.center().y,
        ),
        7.,
        if *value { BG } else { TEXT },
    );
    response
}
fn overlay_row(ui: &mut egui::Ui, label: &str, value: &mut bool) {
    ui.horizontal(|ui| {
        ui.set_min_height(30.);
        ui.label(text(label).strong());
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            toggle(ui, value);
        });
    });
}
fn time_label(seconds: f64) -> String {
    format!(
        "{}:{:02}",
        (seconds.max(0.) / 60.) as u64,
        seconds.max(0.) as u64 % 60
    )
}

impl FallGuardApp {
    pub fn new(
        cc: &eframe::CreationContext<'_>,
        root: PathBuf,
        screenshot: Option<PathBuf>,
        smoke: bool,
    ) -> Self {
        Self::configure(&cc.egui_ctx);
        let preferences = cc
            .storage
            .and_then(|storage| eframe::get_value(storage, "fallguard_preferences"))
            .unwrap_or_default();
        Self::with_client(
            root,
            NativeClient::new(cc.egui_ctx.clone()),
            preferences,
            screenshot,
            smoke,
        )
    }
    pub fn configure(ctx: &egui::Context) {
        let mut fonts = egui::FontDefinitions::default();
        let windows = std::env::var_os("WINDIR")
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("C:/Windows"));
        if let Ok(bytes) = std::fs::read(windows.join("Fonts/segoeui.ttf")) {
            fonts
                .font_data
                .insert("Segoe UI".into(), egui::FontData::from_owned(bytes).into());
            fonts
                .families
                .entry(egui::FontFamily::Proportional)
                .or_default()
                .insert(0, "Segoe UI".into());
        }
        let mut bold = fonts.families[&egui::FontFamily::Proportional].clone();
        if let Ok(bytes) = std::fs::read(windows.join("Fonts/seguisb.ttf")) {
            fonts.font_data.insert(
                "Segoe UI Semibold".into(),
                egui::FontData::from_owned(bytes).into(),
            );
            bold.insert(0, "Segoe UI Semibold".into());
        }
        fonts
            .families
            .insert(egui::FontFamily::Name("semibold".into()), bold);
        ctx.set_fonts(fonts);
        let mut style = egui::Style::default();
        style.visuals = egui::Visuals::dark();
        style.visuals.panel_fill = BG;
        style.visuals.window_fill = SURFACE;
        style.visuals.override_text_color = Some(TEXT);
        style.visuals.faint_bg_color = HOVER;
        style.visuals.widgets.noninteractive.bg_stroke = Stroke::new(1.0_f32, BORDER);
        style.visuals.widgets.inactive.bg_fill = HOVER;
        style.visuals.widgets.inactive.weak_bg_fill = HOVER;
        style.visuals.widgets.inactive.corner_radius = egui::CornerRadius::same(6);
        style.visuals.widgets.inactive.bg_stroke = Stroke::new(1.0_f32, BORDER);
        style.visuals.widgets.hovered.bg_fill = Color32::from_gray(22);
        style.visuals.widgets.hovered.weak_bg_fill = Color32::from_gray(22);
        style.visuals.widgets.hovered.corner_radius = egui::CornerRadius::same(6);
        style.visuals.handle_shape = egui::style::HandleShape::Circle;
        style.visuals.selection.bg_fill = Color32::from_white_alpha(32);
        style.visuals.selection.stroke = Stroke::new(1.0_f32, TEXT);
        style.visuals.text_cursor.stroke = Stroke::new(1.0_f32, Color32::from_gray(190));
        style.visuals.window_corner_radius = egui::CornerRadius::same(10);
        style.visuals.widgets.active.bg_stroke = Stroke::new(1.0_f32, TEXT);
        style.spacing.item_spacing = Vec2::new(8., 8.);
        style.spacing.button_padding = Vec2::new(10., 5.);
        style
            .text_styles
            .insert(egui::TextStyle::Body, FontId::proportional(12.));
        style
            .text_styles
            .insert(egui::TextStyle::Button, semibold(12.));
        style
            .text_styles
            .insert(egui::TextStyle::Small, FontId::proportional(11.));
        ctx.set_style_of(egui::Theme::Dark, style);
        ctx.set_theme(egui::ThemePreference::Dark);
    }
    pub fn authenticated(ctx: &egui::Context, root: PathBuf, session: String) -> Self {
        Self::with_client(
            root,
            NativeClient::authenticated(ctx.clone(), session),
            Default::default(),
            None,
            false,
        )
    }
    pub fn preview(ctx: &egui::Context, _root: PathBuf) -> Self {
        let root = std::env::temp_dir().join("fg-ui-preview");
        Self::configure(ctx);
        let mut app = Self::with_client(
            root,
            NativeClient::offline(),
            Default::default(),
            None,
            false,
        );
        app.snapshot.reachable = true;
        app.history_loaded = true;
        app.qa_applied = true;
        for (i, name) in ["S\u{00e2}n nh\u{00e0}", "Ph\u{00f2}ng ng\u{1ee7}"]
            .iter()
            .enumerate()
        {
            app.snapshot.cameras.push(super::client::Camera {
                host: format!("192.0.2.{}", i + 1),
                name: (*name).into(),
                status: "down".into(),
                ..Default::default()
            });
        }
        app.preferences.selected = Some(SourceKey::Camera("192.0.2.1".into()));
        if std::env::args().any(|a| a == "--empty-camera-preview") {
            app.snapshot.cameras.clear();
            app.preferences.selected = None;
            app.preferences.single = std::env::args().any(|a| a == "--single-preview");
        }
        *app.client.snapshot.lock().unwrap() = app.snapshot.clone();
        if std::env::args().any(|a| a == "--settings-alerts-preview") {
            app.open_settings(1);
        }
        app
    }
    fn with_client(
        root: PathBuf,
        client: NativeClient,
        mut preferences: Preferences,
        screenshot: Option<PathBuf>,
        smoke: bool,
    ) -> Self {
        let local = super::preferences::LocalSettings::load(&root).unwrap_or_default();
        if let Some(notifications) = &local.notifications {
            preferences.sound = notifications.sound;
            preferences.notices = notifications.notices;
        }
        preferences.single = true;
        let mut app = Self {
            account_menu_requested: false,
            account_button_rect: None,
            brand_logo: None,
            link_icons: HashMap::new(),
            #[cfg(test)]
            zalo_qr_bounds: None,
            root,
            client,
            snapshot: Snapshot::default(),
            preferences,
            textures: HashMap::new(),
            video_views: HashMap::new(),
            last_selected: None,
            last_single: None,
            fullscreen_video: None,
            qa_applied: false,
            logs: VecDeque::new(),
            fall_notices: VecDeque::new(),
            hovered_notice: None,
            dismissed_incidents: HashSet::new(),
            toast: None,
            busy: false,
            settings_open: std::env::args().any(|arg| arg == "--settings-preview"),
            settings_tab: 0,
            show_emergency_contacts: false,
            zalo_open: false,
            zalo_opening: false,
            zalo_value: serde_json::Value::Null,
            zalo_pair: None,
            zalo_loading: false,
            zalo_generation: 0,
            zalo_last_poll: Instant::now(),
            zalo_message: String::new(),
            draft: None,
            settings_error: None,
            dialog: None,
            dialog_error: None,
            camera_host: String::new(),
            camera_name: String::new(),
            camera_password: String::new(),
            camera_serial: String::new(),
            camera_remote_enabled: false,
            camera_check_result: None,
            camera_remote: false,
            imou_serial: String::new(),
            remote_password_focus: false,
            qr_scanner: None,
            qr_texture: None,
            qr_attempted: false,
            scan_results: vec![],
            seen: HashSet::new(),
            history_loaded: false,
            pending_selection: None,
            started: Instant::now(),
            screenshot,
            screenshot_sent: false,
            telemetry: std::env::args()
                .collect::<Vec<_>>()
                .windows(2)
                .find(|pair| pair[0] == "--telemetry")
                .map(|pair| PathBuf::from(&pair[1])),
            last_telemetry: Instant::now(),
            smoke,
            local_draft: local.clone(),
            local,
            pending_ai_save: None,
            notification_draft: [true, true],
            contact_name: String::new(),
            contact_phone: String::new(),
            scanning: false,
            scan_finished: false,
        };
        app.log("Phiên dashboard bắt đầu");
        app
    }
    fn log(&mut self, message: impl Into<String>) {
        self.logs.push_front((
            chrono::Local::now().format("%H:%M:%S").to_string(),
            message.into(),
        ));
        self.logs.truncate(100);
    }
    fn notice(&mut self, message: impl Into<String>) {
        let message = message.into();
        self.log(message.clone());
        self.toast = Some((message, Instant::now()));
    }
    fn send(&mut self, command: Command) {
        if !self.busy {
            self.busy = true;
            if self.client.commands.send(command).is_err() {
                self.busy = false;
                self.notice("Dịch vụ không phản hồi.");
            }
        }
    }
    fn alert(&mut self, message: impl Into<String>) {
        let message = message.into();
        self.log(message.clone());
        if message.starts_with("Video test:") {
            self.fall_notices.push_front((chrono::Local::now().format("%H:%M:%S").to_string(), message));
            self.fall_notices.truncate(100);
        }
        if self.preferences.sound {
            std::thread::spawn(|| {
                #[cfg(windows)]
                unsafe {
                    let _ = windows::Win32::System::Diagnostics::Debug::Beep(880, 180);
                }
            });
        }
    }
    fn camera_label(&self, host: Option<&str>) -> String {
        let host = host.unwrap_or("Camera");
        self.snapshot.cameras.iter().find(|camera| camera.host == host)
            .map(|camera| camera.name.as_str()).filter(|name| !name.trim().is_empty())
            .unwrap_or(host).to_owned()
    }
    fn sync(&mut self, ctx: &egui::Context) {
        let had_sources = !self.snapshot.cameras.is_empty() || !self.snapshot.videos.is_empty();
        self.snapshot = self.client.snapshot.lock().unwrap().clone();
        if let Some(settings) = &self.snapshot.ui_settings { self.local = settings.clone(); }
        if self.snapshot.reachable {
            let empty = self.snapshot.cameras.is_empty() && self.snapshot.videos.is_empty();
            if empty && had_sources {
                self.preferences.single = true;
            }
        }
        while let Ok(event) = self.client.events.try_recv() {
            match event {
                Event::Zalo { generation, result } => {
                    if generation != self.zalo_generation {
                        continue;
                    }
                    self.zalo_loading = false;
                    match result {
                        Ok(value) => {
                            if value["state"] == "unlinked" {
                                self.zalo_pair = None;
                                self.zalo_message = "Đã hủy liên kết.".into();
                            }
                            if value["qr_url"].is_string() {
                                self.zalo_pair = Some(value.clone());
                                self.zalo_message = "Chờ xác nhận".into();
                            } else if value["sent"].is_number() {
                                self.zalo_message = if value["failed"].as_u64().unwrap_or(0) > 0 {
                                    "Có tin chưa gửi được. Kiểm tra hạn mức Bot.".into()
                                } else {
                                    if value["sent"].as_u64().unwrap_or(0) == 0 {
                                        "Chưa có người nhận".into()
                                    } else if value["photo_failed"].as_u64().unwrap_or(0) > 0 {
                                        "Đã gửi tin thử; ảnh chưa gửi được.".into()
                                    } else if value["photo_sent"].as_u64().unwrap_or(0) > 0 {
                                        "Đã gửi tin thử kèm ảnh.".into()
                                    } else {
                                        "Đã gửi tin thử; chưa có ảnh camera trực tiếp.".into()
                                    }
                                };
                            } else {
                                if value["state"] == "linked" {
                                    self.zalo_message = "Đã liên kết Zalo".into();
                                }
                                self.zalo_value = value;
                            }
                        }
                        Err(error) => {
                            self.zalo_message = serde_json::from_str::<serde_json::Value>(&error)
                                .ok()
                                .and_then(|value| value["error"].as_str().map(str::to_owned))
                                .unwrap_or(error)
                        }
                    }
                    self.zalo_last_poll = Instant::now();
                }
                Event::Done(message) => {
                    self.busy = false;
                    self.dialog = None;
                    self.camera_password.clear();
                    self.notice(message);
                }
                Event::Error(message) => {
                    self.camera_check_result = None;
                    self.busy = false;
                    self.settings_error = Some(message.clone());
                    self.dialog_error = Some(message.clone());
                    self.notice(message);
                    self.scanning = false;
                }
                Event::SettingsSaved(status) => {
                    self.busy = false;
                    self.settings_open = false;
                    self.notice(if status.applied {
                        "Đã lưu và áp dụng cấu hình lên GPU"
                    } else {
                        "Đã lưu cấu hình AI"
                    });
                    self.snapshot.settings = Some(status);
                }
                Event::Scan(hosts) => {
                    let hosts: Vec<_> = hosts.into_iter().filter(|host| !self.snapshot.cameras.iter().any(|camera| &camera.host == host)).collect();
                    self.scanning = false;
                    self.scan_finished = true;
                    self.camera_host = hosts.first().cloned().unwrap_or_default();
                    self.log(if hosts.is_empty() {
                        "Quét xong: không tìm thấy camera".into()
                    } else {
                        format!("Quét xong: tìm thấy {} thiết bị RTSP", hosts.len())
                    });
                    self.scan_results = hosts;
                }
                Event::Uploaded(id) => {
                    self.busy = false;
                    self.preferences.selected = Some(SourceKey::Video(id));
                    self.preferences.single = true;
                    self.pending_selection = Some(Instant::now());
                    self.notice("Đã tải video lên. GPU đang xử lý.");
                }
                Event::CameraChecked(matches_saved) => {
                    self.busy = false;
                    self.dialog_error = None;
                    self.camera_check_result = Some(
                        if matches_saved {
                            "Đăng nhập thành công. Thông tin trùng với camera đang lưu."
                        } else {
                            "Đăng nhập thành công. Thông tin này khác với bộ đang lưu."
                        }
                        .into(),
                    );
                    self.log("Kiểm tra đăng nhập camera: thành công");
                }
                Event::ImouAdded(host) => {
                    self.busy = false;
                    self.imou_serial.clear();
                    self.camera_password.clear();
                    self.dialog = None;
                    self.preferences.selected = Some(SourceKey::Camera(host));
                    self.preferences.single = true;
                    self.pending_selection = Some(Instant::now());
                    self.notice("Đã kết nối camera");
                }
                Event::ImouQr(serial) => {
                    self.busy = false;
                    self.dialog_error = None;
                    self.imou_serial = serial;
                    self.camera_password.clear();
                    self.remote_password_focus = true;
                }
                Event::Incident(incident) => {
                    if self.seen.insert(incident.id.clone()) {
                        self.alert(format!(
                            "Phát hiện ngã · {}",
                            self.camera_label(incident.camera.as_deref())
                        ));
                    }
                }
                Event::LocalSaved(settings) => {
                    self.local = settings;
                    self.preferences.sound = self.notification_draft[0];
                    self.preferences.notices = self.notification_draft[1];
                    if let Some(ai) = self.pending_ai_save.take() {
                        let _ = self.client.commands.send(Command::Save(ai));
                    } else {
                        self.busy = false;
                        self.settings_open = false;
                        self.notice("Đã lưu cài đặt");
                    }
                }

            }
        }
        if !self.history_loaded && self.snapshot.reachable {
            for incident in &self.snapshot.incidents {
                self.seen.insert(incident.id.clone());
            }
            self.history_loaded = true;
        } else {
            let fresh: Vec<_> = self
                .snapshot
                .incidents
                .iter()
                .filter(|i| !self.seen.contains(&i.id))
                .cloned()
                .collect();
            for incident in fresh {
                self.seen.insert(incident.id.clone());
                if incident.resolved_at.is_none() {
                    self.alert(format!(
                        "Phát hiện ngã · {}",
                        self.camera_label(incident.camera.as_deref())
                    ));
                }
            }
        }
        if self.settings_open && self.draft.is_none() {
            if let Some(settings) = &self.snapshot.settings {
                self.draft = Some(settings.settings.clone());
            }
        }
        let incoming = std::mem::take(&mut *self.client.frames.lock().unwrap());
        for (host, frame) in incoming {
            if let Some(texture) = self.textures.get_mut(&host) {
                texture
                    .handle
                    .set(frame.image, egui::TextureOptions::LINEAR);
                texture.sequence = frame.sequence;
                texture.at = frame.at;
            } else {
                let handle = ctx.load_texture(
                    format!("camera-{host}"),
                    frame.image,
                    egui::TextureOptions::LINEAR,
                );
                self.textures.insert(
                    host,
                    Texture {
                        handle,
                        sequence: frame.sequence,
                        at: frame.at,
                    },
                );
            }
        }
        let selected_exists = match &self.preferences.selected {
            Some(SourceKey::Camera(host)) => self
                .snapshot
                .cameras
                .iter()
                .any(|camera| &camera.host == host),
            Some(SourceKey::Video(id)) => self.snapshot.videos.iter().any(|video| &video.id == id),
            None => false,
        };
        if selected_exists {
            self.pending_selection = None;
        }
        if !selected_exists
            && self.snapshot.reachable
            && self
                .pending_selection
                .map(|at| at.elapsed() > Duration::from_secs(5))
                .unwrap_or(true)
        {
            self.preferences.selected = self
                .snapshot
                .cameras
                .first()
                .map(|c| SourceKey::Camera(c.host.clone()))
                .or_else(|| {
                    self.snapshot
                        .videos
                        .first()
                        .map(|v| SourceKey::Video(v.id.clone()))
                });
        }
        if !self.qa_applied
            && self.snapshot.reachable
            && (!self.snapshot.videos.is_empty() || !self.snapshot.cameras.is_empty())
        {
            self.qa_applied = true;
            let args: Vec<_> = std::env::args().collect();
            if args.iter().any(|a| a == "--grid-preview") {
                self.preferences.single = false;
            }
            if self.smoke {
                self.preferences.sound = false;
                if args.iter().any(|a| a == "--grid-preview") {
                    self.preferences.single = false;
                    self.preferences.selected = self
                        .snapshot
                        .cameras
                        .first()
                        .map(|c| SourceKey::Camera(c.host.clone()));
                } else if args
                    .iter()
                    .any(|a| a == "--camera-preview" || a == "--scan-preview")
                {
                    self.preferences.single = true;
                    self.preferences.selected = self
                        .snapshot
                        .cameras
                        .first()
                        .map(|c| SourceKey::Camera(c.host.clone()));
                } else if let Some(video) =
                    self.snapshot.videos.iter().find(|v| v.status == "ready")
                {
                    self.preferences.single = true;
                    self.preferences.selected = Some(SourceKey::Video(video.id.clone()));
                }
                if args.iter().any(|a| a == "--scan-preview") {
                    self.open_camera_dialog();
                }
                if args.iter().any(|a| a == "--imou-preview") {
                    self.camera_remote = true;
                    self.open_camera_dialog();
                }
                if args.iter().any(|a| a == "--settings-alerts-preview") {
                    self.open_settings(1);
                }
                if args.iter().any(|a| a == "--settings-storage-preview") {
                    self.open_settings(2);
                }
                if self.smoke && args.iter().any(|a| a == "--zalo-preview") {
                    self.open_settings(3);
                    self.zalo_open = true;
                    self.zalo_opening = true;
                    let url = "https://fallguard.example/link/zalo#FG-PREVIEW";
                    self.zalo_pair = Some(
                        serde_json::json!({"qr_matrix":crate::cloud_hub::qr_matrix(url).unwrap(),"qr_url":url}),
                    );
                    self.zalo_message = "Chờ xác nhận".into();
                } else if self.smoke && args.iter().any(|a| a == "--zalo-linked-preview") {
                    self.open_settings(3);
                    self.zalo_open = true;
                    self.zalo_opening = true;
                    self.zalo_value = serde_json::json!({"state":"linked","recipients":[{"id":"preview","name":"Người nhận"}]});
                    self.zalo_message = "Đã gửi tin thử".into();
                } else if args.iter().any(|a| a == "--settings-links-preview") {
                    self.open_settings(3);
                }
            }
        }
        let selection_changed = self.last_selected != self.preferences.selected;
        self.last_selected = self.preferences.selected.clone();
        let mode_changed =
            self.last_single.replace(self.preferences.single) != Some(self.preferences.single);
        let camera_preview = super::client::CameraPreview {
            profile: self.local.quality.preview(self.preferences.single),
            visible: Some(
                self.snapshot
                    .cameras
                    .iter()
                    .filter(|camera| {
                        self.fullscreen_video.is_none()
                            && (!self.preferences.single
                                || self.preferences.selected.as_ref()
                                    == Some(&SourceKey::Camera(camera.host.clone())))
                    })
                    .map(|camera| camera.host.clone())
                    .collect(),
            ),
        };
        *self.client.camera_preview.lock().unwrap() = camera_preview;
         
         
        let update_playback = mode_changed || (self.preferences.single && selection_changed);
        self.video_views.retain(|id, _| {
            self.snapshot
                .videos
                .iter()
                .any(|video| &video.id == id && video.status == "ready")
        });
        let mut alerts = vec![];
        for video in &self.snapshot.videos {
            if video.status != "ready"
                || video.id.len() != 32
                || !video.id.chars().all(|c| c.is_ascii_hexdigit())
            {
                continue;
            }
            let selected =
                self.preferences.selected.as_ref() == Some(&SourceKey::Video(video.id.clone()));
            let playing = !self.preferences.single || selected;
            let profile = if (self.preferences.single && selected)
                || self.fullscreen_video.as_ref() == Some(&video.id)
            {
                self.local.quality.preview(true)
            } else {
                self.local.quality.preview(false)
            };
            let view = self
                .video_views
                .entry(video.id.clone())
                .or_insert_with(|| VideoView {
                    player: Player::open_with_profile(
                        self.root
                            .join("data/videos")
                            .join(&video.id)
                            .join("result.mp4"),
                        video.duration,
                        ctx.clone(),
                        playing,
                        profile,
                    ),
                    texture: None,
                    alerted: HashSet::new(),
                    previous: 0.,
                    seek_drag: None,
                    profile,
                });
            if view.profile != profile {
                view.profile = profile;
                let _ = view.player.commands.send(Control::Profile(profile));
            }
            if update_playback {
                let _ = view.player.commands.send(Control::Playing(playing));
            }
            let mut state = view.player.state.lock().unwrap();
            let sequence = state.sequence;
            if let Some(image) = state.image.take() {
                if let Some(texture) = &mut view.texture {
                    texture.handle.set(image, egui::TextureOptions::LINEAR);
                    texture.sequence = sequence;
                    texture.at = Instant::now();
                } else {
                    view.texture = Some(Texture {
                        handle: ctx.load_texture(
                            format!("video-{}", video.id),
                            image,
                            egui::TextureOptions::LINEAR,
                        ),
                        sequence,
                        at: Instant::now(),
                    });
                }
            }
            if state.playing
                && state.position >= view.previous
                && state.position - view.previous < 1.
            {
                for (index, &time) in video.falls.iter().enumerate() {
                    if time >= view.previous && time <= state.position && view.alerted.insert(index)
                    {
                        alerts.push(format!("Video test: phát hiện ngã · {}", video.title));
                    }
                }
            }
            view.previous = state.position;
        }
        for message in alerts {
            self.alert(message);
        }
    }
    fn sources(&self, videos: bool) -> Vec<Source> {
        if videos {
            self.snapshot
                .videos
                .iter()
                .map(|v| Source {
                    key: SourceKey::Video(v.id.clone()),
                    name: v.title.clone(),
                    status: v.status.clone(),
                    detail: match v.status.as_str() {
                        "ready" => "Video test".into(),
                        "processing" => format!("Đang xử lý · {:.0}%", v.progress * 100.),
                        "error" => v.error.clone().unwrap_or_else(|| "Xử lý thất bại".into()),
                        _ => "Đang chờ GPU".into(),
                    },
                })
                .collect()
        } else {
            self.snapshot
                .cameras
                .iter()
                .map(|c| Source {
                    key: SourceKey::Camera(c.host.clone()),
                    name: c.name.clone(),
                    detail: if c.provider == "imou" {
                        "Imou · Từ xa".into()
                    } else {
                        c.host.clone()
                    },
                    status: c.status.clone(),
                })
                .collect()
        }
    }
    fn header(&mut self, ctx: &egui::Context) {
        egui::TopBottomPanel::top("header")
            .exact_height(56.)
            .frame(
                Frame::new()
                    .fill(BG)
                    .stroke(Stroke::new(1.0_f32, BORDER))
                    .inner_margin(Margin::symmetric(20, 10)),
            )
            .show(ctx, |ui| {
                ui.columns(3, |columns| {
                    columns[0].horizontal_centered(|ui| {
                        let logo = self.brand_logo.get_or_insert_with(|| {
                            let image = image::load_from_memory(include_bytes!(
                                "../../assets/fallguard-mark.png"
                            ))
                            .expect("embedded FallGuard mark")
                            .into_rgba8();
                            ctx.load_texture(
                                "fallguard-brand",
                                egui::ColorImage::from_rgba_unmultiplied(
                                    [image.width() as usize, image.height() as usize],
                                    image.as_raw(),
                                ),
                                egui::TextureOptions::LINEAR,
                            )
                        });
                        ui.image((logo.id(), Vec2::splat(24.)));
                        ui.label(strong("FallGuard").size(14.));
                    });
                    columns[1].horizontal_centered(|ui| {
                        let live = self
                            .snapshot
                            .cameras
                            .iter()
                            .filter(|c| {
                                self.textures.get(&c.host).is_some_and(|texture| {
                                    texture.at.elapsed() < LIVE_FRAME_AGE
                                        && !matches!(c.status.as_str(), "setup_required" | "authorization_required")
                                })
                            })
                            .count();
                        let (color, label) = if self.snapshot.cameras.is_empty() {
                            (MUTED, "Camera: Chưa kết nối".to_string())
                        } else if live > 0 {
                            (
                                GREEN,
                                if live == 1 {
                                    "Camera: Trực tiếp".into()
                                } else {
                                    format!("Camera: {live} trực tiếp")
                                },
                            )
                        } else if self.snapshot.cameras.iter().all(|c| c.status == "down") {
                            (RED, "Camera: Mất tín hiệu".into())
                        } else {
                            (AMBER, "Camera: Đang kết nối lại".into())
                        };
                        let online = self.snapshot.cloud["active"].as_bool().unwrap_or(false);
                        let processing_video = match &self.preferences.selected {
                            Some(SourceKey::Video(id)) => self.snapshot.videos.iter()
                                .any(|video| &video.id == id && video.status == "processing"),
                            _ => false,
                        };
                        let (ai_color, ai_label) = if processing_video {
                            (AMBER, "AI: Đang xử lý video")
                        } else if online {
                            (GREEN, "AI: Đang online")
                        } else {
                            (RED, "AI: Đang offline")
                        };
                        let group_width = [&label, ai_label]
                            .into_iter()
                            .map(|label| {
                                ui.painter()
                                    .layout_no_wrap(
                                        label.to_string(),
                                        FontId::proportional(13.),
                                        MUTED,
                                    )
                                    .size()
                                    .x
                            })
                            .sum::<f32>()
                            + 60.;
                        ui.add_space(((ui.available_width() - group_width) / 2.).max(0.));
                        status(ui, color, &label);
                        ui.add_space(12.);
                        status(ui, ai_color, ai_label);
                    });
                    columns[2].with_layout(Layout::right_to_left(Align::Center), |ui| {
                        ui.label(small(chrono::Local::now().format("%H:%M:%S").to_string()));
                        ui.add_space(10.);
                        let account = pill(ui, "T\u{00e0}i kho\u{1ea3}n", false, TEXT);
                        self.account_button_rect = Some(account.rect);
                        if account.clicked() {
                            self.account_menu_requested = true;
                        }
                        if pill(ui, "⚙  Cài đặt", false, TEXT).clicked() {
                            self.open_settings(0);
                        }
                        let enabled = self.snapshot.cloud["enabled"].as_bool().unwrap_or(false);
                        ui.add_enabled_ui(!self.busy, |ui| {
                            if pill(
                                ui,
                                if self.busy {
                                    "Đang xử lý…"
                                } else if enabled {
                                    "Dừng AI"
                                } else {
                                    "Bật AI"
                                },
                                true,
                                if enabled { RED } else { TEXT },
                            )
                            .clicked()
                            {
                                self.send(Command::Toggle(!enabled));
                            }
                        });
                    });
                });
            });
    }
    fn source_list(&mut self, ui: &mut egui::Ui, videos: bool) {
        let sources = self.sources(videos);
        card().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.horizontal(|ui| {
                ui.label(strong(if videos { "VIDEO TEST" } else { "CAMERA" }).size(13.));
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    if ui
                        .add_enabled(
                            !self.busy,
                            egui::Button::new(small("+ Thêm"))
                                .corner_radius(20)
                                .min_size(Vec2::new(52., 20.)),
                        )
                        .clicked()
                    {
                        if videos {
                            if let Some(paths) = rfd::FileDialog::new()
                                .set_title("Tải video test lên")
                                .add_filter("Video", &["mp4", "m4v", "mov", "avi", "mkv", "webm"])
                                .pick_files()
                            {
                                self.send(Command::Upload(paths));
                            }
                        } else {
                            self.open_camera_dialog();
                        }
                    }
                });
            });
            ui.add_space(4.);
            if sources.is_empty() {
                ui.label(small(if videos {
                    "Chưa có video test"
                } else {
                    "Chưa có camera"
                }));
            }
            egui::ScrollArea::vertical()
                .id_salt(if videos { "video-list" } else { "camera-list" })
                .max_height(160.)
                .scroll_bar_visibility(egui::scroll_area::ScrollBarVisibility::AlwaysHidden)
                .auto_shrink([false, true])
                .show_viewport(ui, |ui, viewport| {
                    let clip = viewport
                        .translate(ui.min_rect().min.to_vec2())
                        .intersect(ui.clip_rect());
                    ui.set_clip_rect(clip);
                    ui.spacing_mut().item_spacing.y = 2.;
                    for source in &sources {
                        let selected = self.preferences.selected.as_ref() == Some(&source.key);
                        let row = source_row(ui, source, selected);
                        match row.action {
                            Some(RowAction::Select) => {
                                self.preferences.selected = Some(source.key.clone())
                            }
                            Some(RowAction::Rename) => {
                                self.dialog =
                                    Some(Dialog::Rename(source.clone(), source.name.clone()));
                                self.dialog_error = None;
                            }
                            Some(RowAction::Delete) => {
                                self.dialog = Some(Dialog::Delete(source.clone()));
                                self.dialog_error = None;
                            }
                            None => {}
                        }
                        row.response.context_menu(|ui| {
                            if ui.button("Đổi tên").clicked() {
                                self.dialog =
                                    Some(Dialog::Rename(source.clone(), source.name.clone()));
                                self.dialog_error = None;
                                ui.close();
                            }
                            if ui.button("Xóa").clicked() {
                                self.dialog = Some(Dialog::Delete(source.clone()));
                                self.dialog_error = None;
                                ui.close();
                            }
                        });
                    }
                });
        });
    }
    fn left(&mut self, ctx: &egui::Context) {
        egui::SidePanel::left("sources")
            .exact_width(220.)
            .resizable(false)
            .frame(Frame::new().fill(BG).inner_margin(16))
            .show(ctx, |ui| {
                self.source_list(ui, false);
                ui.add_space(8.);
                self.source_list(ui, true);
                ui.add_space((ui.available_height() - 94.).max(16.));
                card().show(ui, |ui| {
                    ui.set_width(ui.available_width());
                    ui.label(strong("CHẾ ĐỘ XEM").size(13.));
                    ui.add_space(3.);
                    ui.horizontal(|ui| {
                        let width = (ui.available_width() - 8.) / 2.;
                        for (single, label) in [(false, "Lưới"), (true, "Đơn")] {
                            let active = self.preferences.single == single;
                            if ui
                                .add_sized(
                                    Vec2::new(width, 27.),
                                    egui::Button::new(small(label).color(if active {
                                        BG
                                    } else {
                                        MUTED
                                    }))
                                    .fill(if active { TEXT } else { SURFACE })
                                    .stroke(Stroke::new(
                                        1.0_f32,
                                        if active { TEXT } else { BORDER },
                                    ))
                                    .corner_radius(20),
                                )
                                .clicked()
                            {
                                self.preferences.single = single;
                                self.log(if single {
                                    "Chuyển chế độ xem đơn"
                                } else {
                                    "Chuyển chế độ xem lưới"
                                });
                            }
                        }
                    });
                });
            });
    }
    fn right(&mut self, ctx: &egui::Context) {
        egui::SidePanel::right("alerts")
            .exact_width(320.)
            .resizable(false)
            .frame(Frame::new().fill(BG).inner_margin(16))
            .show(ctx, |ui| {
                let log_height = (self.logs.len().min(5) as f32 * 29. + 58.).max(88.);
                let height = (ui.available_height() - log_height - 16.).max(160.);
                card().show(ui, |ui| {
                    ui.set_width(ui.available_width());
                    ui.set_min_height(height - 32.);
                    ui.horizontal(|ui| {
                        ui.label(strong("THÔNG BÁO").size(13.));
                        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                            Frame::new()
                                .fill(HOVER)
                                .stroke(Stroke::new(1.0_f32, BORDER))
                                .corner_radius(20)
                                .inner_margin(Margin::symmetric(7, 2))
                                .show(ui, |ui| {
                                    ui.label(small(
                                        (self.snapshot
                                            .incidents
                                            .iter()
                                            .filter(|i| i.resolved_at.is_none() && !self.dismissed_incidents.contains(&i.id))
                                            .count() + self.fall_notices.len())
                                            .to_string(),
                                    ));
                                });
                        });
                    });
                    ui.add_space(6.);
                    self.dismissed_incidents.retain(|id| self.snapshot.incidents.iter().any(|i| &i.id == id && i.resolved_at.is_none()));
                    let incidents: Vec<_> = self
                        .snapshot
                        .incidents
                        .iter()
                        .filter(|i| i.resolved_at.is_none() && !self.dismissed_incidents.contains(&i.id))
                        .cloned()
                        .collect();
                    if incidents.is_empty() && self.fall_notices.is_empty() {
                        Frame::new()
                            .stroke(Stroke::new(1.0_f32, BORDER))
                            .inner_margin(12)
                            .corner_radius(6)
                            .show(ui, |ui| {
                                ui.set_width(ui.available_width());
                                ui.horizontal(|ui| {
                                    ui.label(small("Chưa có thông báo nào"));
                                });
                            });
                    }
                    let mut remove_test_idx = None;
                    let mut dismiss_id = None;
                    let mut next_hovered = None;
                    let prev_hovered = self.hovered_notice.clone();
                    egui::ScrollArea::vertical()
                        .id_salt("incident-feed")
                        .max_height(height - 50.)
                        .scroll_bar_visibility(egui::scroll_area::ScrollBarVisibility::AlwaysHidden)
                        .show(ui, |ui| {
                            if self.preferences.notices {
                                if let Some((message, at)) = &self.toast {
                                    if at.elapsed() < Duration::from_secs(5) {
                                        ui.label(small(message));
                                        ui.add_space(8.);
                                    }
                                }
                            }
                            for (idx, (time, message)) in self.fall_notices.iter().enumerate() {
                                let key = format!("test:{idx}:{time}");
                                let label = message.rsplit_once(" · ").map(|(_, name)| name).unwrap_or(message);
                                if notice_card(
                                    ui,
                                    &key,
                                    "VIDEO TEST · PHÁT HIỆN NGÃ",
                                    time,
                                    label,
                                    RED,
                                    prev_hovered.as_deref(),
                                    &mut next_hovered,
                                ).clicked() {
                                    remove_test_idx = Some(idx);
                                }
                                ui.add_space(4.);
                            }
                            for incident in incidents.iter().take(100) {
                                let stamp = chrono::DateTime::parse_from_rfc3339(&incident.created_at)
                                    .or_else(|_| chrono::DateTime::parse_from_rfc3339(&format!("{}Z", incident.created_at)))
                                    .map(|value| value.with_timezone(&chrono::Local).format("%H:%M:%S").to_string())
                                    .unwrap_or_else(|_| incident.created_at.clone());
                                let label = self.camera_label(incident.camera.as_deref());
                                if notice_card(
                                    ui,
                                    &incident.id,
                                    "PHÁT HIỆN NGÃ",
                                    &stamp,
                                    &label,
                                    RED,
                                    prev_hovered.as_deref(),
                                    &mut next_hovered,
                                ).clicked() {
                                    dismiss_id = Some((incident.id.clone(), label));
                                }
                                ui.add_space(4.);
                            }
                        });
                    self.hovered_notice = next_hovered;
                    if let Some(idx) = remove_test_idx {
                        self.fall_notices.remove(idx);
                    }
                    if let Some((id, label)) = dismiss_id {
                        self.dismissed_incidents.insert(id.clone());
                        let _ = self.client.commands.send(Command::Incident { id, resolve: true });
                        self.log(format!("Đã xác nhận cảnh báo · {label}"));
                    }
                });
                ui.add_space(8.);
                card().show(ui, |ui| {
                    ui.set_width(ui.available_width());
                    ui.label(strong("NHẬT KÝ").size(13.));
                    ui.add_space(6.);
                    egui::ScrollArea::vertical()
                        .id_salt("activity-log")
                        .max_height(150.)
                        .scroll_bar_visibility(egui::scroll_area::ScrollBarVisibility::AlwaysHidden)
                        .show(ui, |ui| {
                            ui.spacing_mut().item_spacing.y = 0.;
                            for (time, message) in &self.logs {
                                ui.add_space(6.);
                                ui.horizontal_top(|ui| {
                                    ui.label(strong(time).size(12.));
                                    ui.add(egui::Label::new(small(message)).wrap());
                                });
                                ui.add_space(6.);
                                let (line, _) = ui.allocate_exact_size(
                                    Vec2::new(ui.available_width(), 1.),
                                    Sense::hover(),
                                );
                                ui.painter().line_segment(
                                    [line.left_center(), line.right_center()],
                                    Stroke::new(1.0_f32, Color32::from_gray(24)),
                                );
                            }
                        });
                });
            });
    }
    fn center(&mut self, ctx: &egui::Context) {
        egui::CentralPanel::default()
            .frame(
                Frame::new()
                    .fill(BG)
                    .inner_margin(if self.fullscreen_video.is_some() {
                        0
                    } else {
                        16
                    }),
            )
            .show(ctx, |ui| {
                let mut sources = self.sources(false);
                sources.extend(self.sources(true));
                if let Some(id) = &self.fullscreen_video {
                    sources.retain(|source| source.key == SourceKey::Video(id.clone()));
                } else if self.preferences.single {
                    sources
                        .retain(|source| Some(&source.key) == self.preferences.selected.as_ref());
                }
                let available = ui.available_size();
                let canvas = Vec2::new(
                    available.x,
                    (available.y
                        - if self.fullscreen_video.is_some() {
                            0.
                        } else {
                            56.
                        })
                    .max(80.),
                );
                let single = self.preferences.single || self.fullscreen_video.is_some();
                if sources.is_empty() {
                    let (area, _) = ui.allocate_exact_size(canvas, Sense::hover());
                    let rect = if single {
                        super::layout::single(area)
                    } else {
                        Rect::from_min_size(area.min, super::layout::grid(canvas.x, 1).1)
                    };
                    if empty_camera_tile(ui, rect).clicked() {
                        self.open_camera_dialog();
                    }
                    return;
                }
                if single {
                    let (area, _) = ui.allocate_exact_size(canvas, Sense::hover());
                    let rect = super::layout::single(area);
                    self.paint_tile(ui, &sources[0], rect);
                } else {
                    let (columns, size, height) = super::layout::grid(canvas.x, sources.len());
                    egui::ScrollArea::vertical()
                        .id_salt("monitor-grid")
                        .max_height(canvas.y)
                        .auto_shrink([false, false])
                        .scroll_bar_visibility(egui::scroll_area::ScrollBarVisibility::AlwaysHidden)
                        .show(ui, |ui| {
                            let (area, _) =
                                ui.allocate_exact_size(Vec2::new(canvas.x, height), Sense::hover());
                            for (index, source) in sources.iter().enumerate() {
                                let origin = area.min
                                    + Vec2::new(
                                        (index % columns) as f32 * (size.x + 16.),
                                        (index / columns) as f32 * (size.y + 16.),
                                    );
                                let rect = Rect::from_min_size(origin, size);
                                if ui.is_rect_visible(rect) {
                                    self.paint_tile(ui, source, rect);
                                }
                            }
                        });
                }
            });
    }
    fn paint_tile(&mut self, ui: &mut egui::Ui, source: &Source, rect: Rect) {
        let id = ui.make_persistent_id(("monitor", &source.key));
        let response = ui.interact(rect, id, Sense::click());
        let selected = self.preferences.selected.as_ref() == Some(&source.key);
        ui.painter().rect_filled(rect, 10, Color32::BLACK);
        let texture = match &source.key {
            SourceKey::Camera(host) => self.textures.get(host).filter(|texture| {
                texture.at.elapsed() < Duration::from_secs(12)
                    && !matches!(
                        source.status.as_str(),
                        "setup_required" | "authorization_required"
                    )
            }),
            SourceKey::Video(id) => self
                .video_views
                .get(id)
                .and_then(|view| view.texture.as_ref()),
        };
        if let Some(texture) = texture {
            let size = texture.handle.size_vec2();
            let bounds = rect.shrink(1.);
            if matches!(source.key, SourceKey::Camera(_)) {
                egui::Image::new(&texture.handle)
                    .uv(super::layout::cover_uv(size,bounds.size()))
                    .fit_to_exact_size(bounds.size())
                    .corner_radius(9)
                    .paint_at(ui,bounds);
                if texture.at.elapsed() >= LIVE_FRAME_AGE {
                    let status = Rect::from_center_size(
                        bounds.center_bottom() - Vec2::new(0., 18.),
                        Vec2::new(142., 22.),
                    );
                    ui.painter().rect_filled(status, 5, Color32::from_black_alpha(205));
                    ui.painter().text(status.center(), Align2::CENTER_CENTER,
                        "Đang chờ hình mới…", FontId::proportional(11.), Color32::WHITE);
                }
            } else {
                let factor = (bounds.width() / size.x).min(bounds.height() / size.y);
                egui::Image::new(&texture.handle)
                    .fit_to_exact_size(size * factor)
                    .corner_radius(9)
                    .paint_at(ui, Rect::from_center_size(bounds.center(), size * factor));
            }
        } else {
            let error = match &source.key {
                SourceKey::Video(id) => self
                    .video_views
                    .get(id)
                    .and_then(|view| view.player.state.lock().unwrap().error.clone())
                    .unwrap_or_else(|| source.detail.clone()),
                _ => {
                    if source.status == "setup_required" {
                        "Cần thiết lập kết nối Imou từ xa".into()
                    } else if source.status == "authorization_required" {
                        "Cần liên kết lại tài khoản Imou".into()
                    } else if source.status == "connection_failed" {
                        "Chưa mở được luồng Imou · Đang thử lại…".into()
                    } else if source.status == "down" {
                        "Mất tín hiệu — đang thử lại…".into()
                    } else {
                        "Đang kết nối…".into()
                    }
                }
            };
            ui.painter().text(
                rect.center(),
                Align2::CENTER_CENTER,
                error,
                FontId::proportional(12.),
                MUTED,
            );
        }
        let galley = ui
            .painter()
            .layout_no_wrap(source.name.clone(), semibold(12.), TEXT);
        let label = Rect::from_min_size(
            rect.min + Vec2::new(8., 8.),
            Vec2::new((galley.size().x + 16.).min(rect.width() - 32.), 27.),
        );
        ui.painter()
            .rect_filled(label, 6, Color32::from_black_alpha(191));
        ui.painter().rect_stroke(
            label,
            6,
            Stroke::new(1.0_f32, Color32::from_white_alpha(15)),
            egui::StrokeKind::Inside,
        );
        ui.painter()
            .with_clip_rect(label.shrink(4.).intersect(ui.clip_rect()))
            .galley(label.min + Vec2::new(8., 5.), galley, TEXT);
        let mut controlled = false;
        if let SourceKey::Video(video_id) = &source.key {
            controlled = self.video_controls(ui, video_id, rect);
        } else {
            ui.painter().circle_filled(
                rect.right_top() + Vec2::new(-12., 12.),
                4.,
                if texture.is_some_and(|frame| frame.at.elapsed() < LIVE_FRAME_AGE) {
                    GREEN
                } else if source.status == "down" {
                    RED
                } else {
                    MUTED
                },
            );
        }
        ui.painter().rect_stroke(
            rect,
            10,
            Stroke::new(
                1.0_f32,
                if selected {
                    MUTED
                } else if response.hovered() {
                    Color32::from_gray(70)
                } else {
                    BORDER
                },
            ),
            egui::StrokeKind::Inside,
        );
        if response.clicked() && !controlled {
            self.preferences.selected = Some(source.key.clone());
        }
        if response.double_clicked() && !controlled {
            self.preferences.selected = Some(source.key.clone());
            self.preferences.single = true;
        }
    }
    fn video_controls(&mut self, ui: &mut egui::Ui, id: &str, rect: Rect) -> bool {
        let Some(view) = self.video_views.get_mut(id) else {
            return false;
        };
        let (playing, position, duration, looping, speed, volume, audio_error) = {
            let state = view.player.state.lock().unwrap();
            (
                state.playing,
                state.position,
                state.duration,
                state.looping,
                state.speed,
                state.volume,
                state.audio_error.clone(),
            )
        };
        let stable = ui.make_persistent_id(("video-controls", id));
        let hovered = ui.rect_contains_pointer(rect);
        let menu_open = egui::Popup::is_id_open(ui.ctx(), stable.with("options").with("popup"));
        let opacity = ui.ctx().animate_bool_with_time(
            stable.with("visible"),
            hovered || !playing || menu_open,
            0.15,
        );
        if opacity <= 0.001 {
            return false;
        }
        let base = rect.shrink(1.);
        let panel = Rect::from_min_max(
            egui::pos2(base.left(), (base.bottom() - 78.).max(base.top())),
            base.max,
        );
        let mut mesh = egui::Mesh::default();
        for (point, color) in [
            (panel.left_top(), Color32::TRANSPARENT),
            (panel.right_top(), Color32::TRANSPARENT),
            (
                panel.right_bottom(),
                Color32::from_black_alpha((210. * opacity) as u8),
            ),
            (
                panel.left_bottom(),
                Color32::from_black_alpha((210. * opacity) as u8),
            ),
        ] {
            mesh.colored_vertex(point, color);
        }
        mesh.add_triangle(0, 1, 2);
        mesh.add_triangle(0, 2, 3);
        ui.painter().add(egui::Shape::mesh(mesh));
        let ink = Color32::from_white_alpha((255. * opacity) as u8);
        let y = rect.bottom() - 46.;
        let mut action = false;
        let button = Rect::from_center_size(egui::pos2(rect.left() + 28., y), Vec2::splat(28.));
        let play = ui.interact(button, stable.with("play"), Sense::click());
        paint_media_icon(
            ui.painter(),
            button,
            if playing {
                MediaIcon::Pause
            } else {
                MediaIcon::Play
            },
            ink,
        );
        if play
            .on_hover_text(if playing {
                "Tạm dừng"
            } else {
                "Phát video"
            })
            .clicked()
        {
            self.preferences.selected = Some(SourceKey::Video(id.into()));
            let _ = view.player.commands.send(Control::Playing(!playing));
            action = true;
        }
        ui.painter().text(
            egui::pos2(rect.left() + 48., y),
            Align2::LEFT_CENTER,
            if rect.width() > 420. {
                format!("{} / {}", time_label(position), time_label(duration))
            } else {
                time_label(position)
            },
            FontId::proportional(12.),
            ink,
        );
        let mute_rect = Rect::from_center_size(egui::pos2(rect.right() - 84., y), Vec2::splat(28.));
        let mute = ui.interact(mute_rect, stable.with("mute"), Sense::click());
        paint_media_icon(
            ui.painter(),
            mute_rect,
            if volume == 0. {
                MediaIcon::Muted
            } else {
                MediaIcon::Volume
            },
            ink,
        );
        if mute
            .on_hover_text(audio_error.as_deref().unwrap_or(if volume == 0. {
                "Bật âm thanh"
            } else {
                "Tắt âm thanh"
            }))
            .clicked()
        {
            let _ = view
                .player
                .commands
                .send(Control::Volume(if volume == 0. { 1. } else { 0. }));
            action = true;
        }
        let full_rect = Rect::from_center_size(egui::pos2(rect.right() - 54., y), Vec2::splat(28.));
        let full = ui.interact(full_rect, stable.with("fullscreen"), Sense::click());
        paint_media_icon(ui.painter(), full_rect, MediaIcon::Fullscreen, ink);
        if full.on_hover_text("Toàn màn hình").clicked() {
            self.fullscreen_video = if self.fullscreen_video.as_deref() == Some(id) {
                None
            } else {
                Some(id.into())
            };
            ui.ctx()
                .send_viewport_cmd(egui::ViewportCommand::Fullscreen(
                    self.fullscreen_video.is_some(),
                ));
            action = true;
        }
        let menu_rect = Rect::from_center_size(egui::pos2(rect.right() - 24., y), Vec2::splat(28.));
        let menu = ui.interact(menu_rect, stable.with("options"), Sense::click());
        paint_media_icon(ui.painter(), menu_rect, MediaIcon::More, ink);
        let mut export = false;
        egui::Popup::menu(&menu).show(|ui| {
            ui.set_min_width(168.);
            ui.label(small("Tốc độ phát"));
            for value in [0.5, 1., 1.5, 2.] {
                if ui
                    .selectable_label(
                        (speed - value).abs() < 0.01,
                        if value == 1. {
                            "Bình thường".into()
                        } else {
                            format!("{value}×")
                        },
                    )
                    .clicked()
                {
                    let _ = view.player.commands.send(Control::Speed(value));
                    ui.close();
                }
            }
            ui.separator();
            if ui.selectable_label(looping, "Lặp video").clicked() {
                let _ = view.player.commands.send(Control::Loop(!looping));
                ui.close();
            }
            if ui.button("Tải video xuống").clicked() {
                export = true;
                ui.close();
            }
        });
        if export {
            if let Some(path) = rfd::FileDialog::new()
                .set_title("Lưu video")
                .set_file_name("video.mp4")
                .add_filter("MP4", &["mp4"])
                .save_file()
            {
                let _ = self.client.commands.send(Command::Export {
                    source: self.root.join("data/videos").join(id).join("result.mp4"),
                    destination: path,
                });
            }
        }
        let track = Rect::from_min_max(
            egui::pos2(rect.left() + 16., rect.bottom() - 21.),
            egui::pos2(rect.right() - 16., rect.bottom() - 7.),
        );
        let seek = ui.interact(track, stable.with("seek"), Sense::click_and_drag());
        let display = view.seek_drag.unwrap_or(position);
        let fraction = (display / duration.max(0.01)).clamp(0., 1.) as f32;
        ui.painter().line_segment(
            [track.left_center(), track.right_center()],
            Stroke::new(4.0_f32, Color32::from_white_alpha((80. * opacity) as u8)),
        );
        ui.painter().line_segment(
            [
                track.left_center(),
                egui::pos2(track.left() + track.width() * fraction, track.center().y),
            ],
            Stroke::new(4.0_f32, Color32::from_white_alpha((220. * opacity) as u8)),
        );
        if hovered {
            ui.painter().circle_filled(
                egui::pos2(track.left() + track.width() * fraction, track.center().y),
                4.,
                ink,
            );
        }
        if seek.clicked() || seek.dragged() {
            if let Some(pointer) = seek.interact_pointer_pos() {
                view.seek_drag = Some(
                    (((pointer.x - track.left()) / track.width()).clamp(0., 1.) as f64) * duration,
                );
            }
        }
        if seek.clicked() || seek.drag_stopped() {
            if let Some(value) = view.seek_drag.take() {
                let _ = view.player.commands.send(Control::Seek(value));
            }
            action = true;
        }
        action || menu.clicked() || seek.dragged()
    }
    fn capture(&mut self, ctx: &egui::Context) {
        if self.last_telemetry.elapsed() > Duration::from_secs(1) {
            self.last_telemetry = Instant::now();
            if let Some(path) = &self.telemetry {
                let temporary = path.with_extension("tmp");
                if let Ok(bytes) = serde_json::to_vec_pretty(&self.playback_report()) {
                    if std::fs::write(&temporary, bytes).is_ok() {
                        let _ = std::fs::rename(temporary, path);
                    }
                }
            }
        }
        let ready = !self.smoke
            || (!self.video_views.is_empty()
                && self.video_views.values().all(|view| view.texture.is_some()))
            || self.started.elapsed() > Duration::from_secs(12);
        if self.screenshot.is_some()
            && !self.screenshot_sent
            && self.started.elapsed() > Duration::from_secs(4)
            && ready
        {
            self.screenshot_sent = true;
            ctx.send_viewport_cmd(egui::ViewportCommand::Screenshot(egui::UserData::default()));
        }
        for event in ctx.input(|input| input.events.clone()) {
            if let egui::Event::Screenshot { image, .. } = event {
                if let Some(path) = &self.screenshot {
                    if let Some(parent) = path.parent() {
                        let _ = std::fs::create_dir_all(parent);
                    }
                    let pixels: Vec<u8> = image
                        .pixels
                        .iter()
                        .flat_map(|pixel| pixel.to_array())
                        .collect();
                    let saved = image::RgbaImage::from_raw(
                        image.width() as u32,
                        image.height() as u32,
                        pixels,
                    )
                    .map(|image| image.save(path));
                    {
                        let mut report = self.playback_report();
                        report["screenshot_saved"] = matches!(saved, Some(Ok(()))).into();
                        let _ = std::fs::write(
                            path.with_extension("json"),
                            serde_json::to_vec_pretty(&report).unwrap(),
                        );
                        if self.smoke {
                            ctx.send_viewport_cmd(egui::ViewportCommand::Close);
                        }
                    }
                }
            }
        }
        if self.smoke && self.started.elapsed() > Duration::from_secs(35) {
            ctx.send_viewport_cmd(egui::ViewportCommand::Close);
        }
    }
    fn playback_report(&self) -> serde_json::Value {
        serde_json::json!({"native_ui":"egui/glow", "zalo_open":self.zalo_open,"zalo_pair_present":self.zalo_pair.is_some(), "seconds_running":self.started.elapsed().as_secs_f64(),
            "cameras":self.snapshot.cameras.len(), "camera_live":self.snapshot.cameras.iter().filter(|camera|camera.status=="live").count(), "videos":self.snapshot.videos.len(),
            "verify_seconds":self.snapshot.settings.as_ref().map(|s|s.settings.verify_seconds),
            "preview_count":self.video_views.values().filter(|view|view.texture.is_some()).count(),"single":self.preferences.single,
            "video_frame_sequence":self.video_views.values().filter_map(|view|view.texture.as_ref().map(|t|t.sequence)).max(),
            "video_playback":self.video_views.iter().map(|(id,view)| { let state=view.player.state.lock().unwrap(); serde_json::json!({"id":id,"playing":state.playing,"position":state.position,"sequence":state.sequence,"size":state.output_size,"decoder":state.decoder_mode,"fps_limit":state.profile.fps}) }).collect::<Vec<_>>(),
            "video_errors":self.video_views.values().filter_map(|view|view.player.state.lock().unwrap().error.clone()).collect::<Vec<_>>()})
    }
}
impl eframe::App for FallGuardApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.sync(ctx);
        if self.fullscreen_video.is_none() {
            self.header(ctx);
            self.left(ctx);
            self.right(ctx);
        }
        self.center(ctx);
        self.settings(ctx);
        self.zalo_dialog(ctx);
        self.dialog(ctx);
        self.capture(ctx);
        if !self.settings_open
            && self.dialog.is_none()
            && !ctx.wants_keyboard_input()
            && ctx.input(|input| input.key_pressed(egui::Key::Space))
        {
            if let Some(SourceKey::Video(id)) = &self.preferences.selected {
                if let Some(view) = self.video_views.get(id) {
                    let playing = view.player.state.lock().unwrap().playing;
                    let _ = view.player.commands.send(Control::Playing(!playing));
                }
            }
        }
        if ctx.input(|input| input.key_pressed(egui::Key::Escape))
            && self.fullscreen_video.take().is_some()
        {
            ctx.send_viewport_cmd(egui::ViewportCommand::Fullscreen(false));
        }
        ctx.request_repaint_after(Duration::from_millis(250));
    }
    fn save(&mut self, storage: &mut dyn eframe::Storage) {
        if !self.smoke {
            eframe::set_value(storage, "fallguard_preferences", &self.preferences);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn empty_camera_button_stays_compact_inside_video_geometry() {
        let ctx = egui::Context::default();
        FallGuardApp::configure(&ctx);
        for size in [Vec2::new(794., 560.), Vec2::new(468., 470.)] {
            for single in [false, true] {
                let canvas = Rect::from_min_size(egui::pos2(16., 16.), size);
                let tile = if single {
                    super::super::layout::single(canvas)
                } else {
                    Rect::from_min_size(canvas.min, super::super::layout::grid(size.x, 1).1)
                };
                let mut button = Rect::NOTHING;
                let _ = ctx.run(
                    egui::RawInput {
                        screen_rect: Some(Rect::from_min_size(
                            egui::Pos2::ZERO,
                            size + Vec2::splat(32.),
                        )),
                        ..Default::default()
                    },
                    |ctx| {
                        egui::CentralPanel::default().show(ctx, |ui| {
                            button = empty_camera_tile(ui, tile).rect;
                        });
                    },
                );
                assert!((tile.width() / tile.height() - 16. / 9.).abs() < 0.001);
                assert!(canvas.contains_rect(tile));
                assert_eq!(button.center(), tile.center());
                assert_eq!(button.size(), Vec2::new(180., 38.));
                assert!(tile.contains_rect(button));
            }
        }
    }
    struct RowTrace {
        id: egui::Id,
        rect: Rect,
        edit: Rect,
        delete: Rect,
        hovered: bool,
        action: Option<RowAction>,
    }
    fn row_sources() -> Vec<Source> {
        ["Video 1", "video7", "video10", "test"]
            .into_iter()
            .enumerate()
            .map(|(index, name)| Source {
                key: SourceKey::Video(format!("video-{index}")),
                name: name.into(),
                detail: "Video test".into(),
                status: "ready".into(),
            })
            .collect()
    }
    fn render_rows(
        ctx: &egui::Context,
        sources: &[Source],
        events: Vec<egui::Event>,
        time: f64,
    ) -> (Vec<RowTrace>, egui::FullOutput) {
        let mut rows = vec![];
        let output = ctx.run(
            egui::RawInput {
                screen_rect: Some(Rect::from_min_size(egui::Pos2::ZERO, Vec2::new(220., 320.))),
                time: Some(time),
                events,
                ..Default::default()
            },
            |ctx| {
                rows.clear();
                egui::CentralPanel::default()
                    .frame(Frame::NONE)
                    .show(ctx, |ui| {
                        ui.spacing_mut().item_spacing.y = 2.;
                        for source in sources {
                            let row = source_row(ui, source, false);
                            rows.push(RowTrace {
                                id: row.response.id,
                                rect: row.response.rect,
                                edit: row.edit_rect,
                                delete: row.delete_rect,
                                hovered: row.hovered,
                                action: row.action,
                            });
                        }
                    });
            },
        );
        (rows, output)
    }
    #[test]
    fn hovering_controls_preserves_row_geometry_ids_and_subtitles() {
        let ctx = egui::Context::default();
        let sources = row_sources();
        let (initial, _) = render_rows(&ctx, &sources, vec![], 0.);
        let targets = [
            initial[0].rect.left_center() + Vec2::new(20., 0.),
            initial[0].edit.center(),
            initial[0].delete.center(),
            initial[1].rect.center(),
            initial[1].edit.center(),
        ];
        let mut time = 0.;
        for target in targets {
            for _ in 0..8 {
                time += 1. / 60.;
                let (rows, output) = render_rows(
                    &ctx,
                    &sources,
                    vec![egui::Event::PointerMoved(target)],
                    time,
                );
                for (row, previous) in rows.iter().zip(&initial) {
                    assert_eq!(
                        row.rect, previous.rect,
                        "hover must never move or shrink a source row"
                    );
                    assert_eq!(
                        row.id, previous.id,
                        "controls must not change following widget identities"
                    );
                    assert_eq!(row.rect.height(), 52.);
                }
                assert!(
                    rows.iter()
                        .find(|row| row.rect.contains(target))
                        .unwrap()
                        .hovered,
                    "hover must remain active over a child button"
                );
                let subtitles=output.shapes.iter().filter(|shape|matches!(&shape.shape,egui::Shape::Text(text) if text.galley.job.text=="Video test")).count();
                assert_eq!(subtitles, 4, "hovering must not hide video subtitles");
            }
        }
    }
    #[test]
    fn action_clicks_are_stable_and_do_not_select_the_video() {
        for (rename, expected) in [(true, RowAction::Rename), (false, RowAction::Delete)] {
            let ctx = egui::Context::default();
            let sources = row_sources();
            let (initial, _) = render_rows(&ctx, &sources, vec![], 0.);
            let point = if rename {
                initial[1].edit.center()
            } else {
                initial[1].delete.center()
            };
            render_rows(&ctx, &sources, vec![egui::Event::PointerMoved(point)], 0.02);
            for (pressed, time) in [(true, 0.04), (false, 0.06)] {
                let (rows, _) = render_rows(
                    &ctx,
                    &sources,
                    vec![egui::Event::PointerButton {
                        pos: point,
                        button: egui::PointerButton::Primary,
                        pressed,
                        modifiers: egui::Modifiers::NONE,
                    }],
                    time,
                );
                if !pressed {
                    assert_eq!(rows[1].action, Some(expected));
                    assert!(rows
                        .iter()
                        .enumerate()
                        .all(|(index, row)| index == 1 || row.action.is_none()));
                }
            }
        }
    }
    #[test]
    fn source_widget_identity_survives_reorder_and_title_update() {
        let ctx = egui::Context::default();
        let mut sources = row_sources();
        let (initial, _) = render_rows(&ctx, &sources, vec![], 0.);
        sources[1].name = "Tên video mới".into();
        sources.swap(0, 1);
        let (updated, _) = render_rows(&ctx, &sources, vec![], 0.02);
        assert_eq!(updated[0].id, initial[1].id);
        assert_eq!(updated[1].id, initial[0].id);
    }
    #[test]
    fn all_settings_pages_fit_the_same_shell_without_overflow() {
        let ctx = egui::Context::default();
        let mut fonts = egui::FontDefinitions::default();
        fonts.families.insert(
            egui::FontFamily::Name("semibold".into()),
            fonts.families[&egui::FontFamily::Proportional].clone(),
        );
        ctx.set_fonts(fonts);
        let mut app = FallGuardApp::with_client(
            std::env::temp_dir().join("fg-layout-only"),
            NativeClient::offline(),
            Preferences::default(),
            None,
            true,
        );
        app.draft = Some(Settings::default());
        app.settings_open = true;
        for tab in 0..4 {
            app.settings_tab = tab;
            let mut rect = Rect::NOTHING;
            for _ in 0..3 {
                let _ = ctx.run(
                    egui::RawInput {
                        screen_rect: Some(Rect::from_min_size(
                            egui::Pos2::ZERO,
                            Vec2::new(1366., 768.),
                        )),
                        ..Default::default()
                    },
                    |ctx| {
                        rect = app.settings(ctx).unwrap();
                    },
                );
            }
            assert!(
                rect.width() <= 762.,
                "tab {tab} overflowed horizontally: {rect:?}"
            );
            assert!(
                rect.height() <= 524.,
                "tab {tab} overflowed vertically: {rect:?}"
            );
            assert!(rect.min.x >= 0. && rect.min.y >= 0.);
        }
    }
    #[test]
    #[ignore = "Set FG_TEST_VIDEO to a processed MP4; exercises real native decoders"]
    fn grid_videos_play_together_and_focus_never_overrides_individual_pause() {
        use super::super::client::Video;
        let source = PathBuf::from(std::env::var_os("FG_TEST_VIDEO").expect("FG_TEST_VIDEO"));
        let root = std::env::temp_dir().join(format!(
            "fg-multi-{}-{}",
            std::process::id(),
            chrono::Utc::now().timestamp_micros()
        ));
        let ids = [
            "11111111111111111111111111111111",
            "22222222222222222222222222222222",
        ];
        for id in ids {
            let directory = root.join("data/videos").join(id);
            std::fs::create_dir_all(&directory).unwrap();
            std::fs::copy(&source, directory.join("result.mp4")).unwrap();
        }
        let ctx = egui::Context::default();
        let mut app = FallGuardApp::with_client(
            root.clone(),
            NativeClient::offline(),
            Preferences::default(),
            None,
            true,
        );
        app.qa_applied = true;
        let snapshot = Snapshot {
            videos: ids
                .into_iter()
                .map(|id| Video {
                    id: id.into(),
                    title: id.into(),
                    status: "ready".into(),
                    duration: 16.295,
                    ..Default::default()
                })
                .collect(),
            reachable: true,
            ..Default::default()
        };
        *app.client.snapshot.lock().unwrap() = snapshot;
        fn wait(
            app: &mut FallGuardApp,
            ctx: &egui::Context,
            condition: impl Fn(&FallGuardApp) -> bool,
        ) {
            let started = Instant::now();
            loop {
                app.sync(ctx);
                if condition(app) {
                    break;
                }
                assert!(
                    started.elapsed() < Duration::from_secs(12),
                    "Playback transition timed out"
                );
                std::thread::sleep(Duration::from_millis(20));
            }
        }
        wait(&mut app, &ctx, |app| {
            app.video_views.len() == 2
                && app.video_views.values().all(|view| {
                    let state = view.player.state.lock().unwrap();
                    state.playing && state.position > 0.2
                })
        });
        app.preferences.selected = Some(SourceKey::Video(ids[1].into()));
        app.sync(&ctx);
        assert!(app
            .video_views
            .values()
            .all(|view| view.player.state.lock().unwrap().playing));
        app.video_views[ids[0]]
            .player
            .commands
            .send(Control::Playing(false))
            .unwrap();
        wait(&mut app, &ctx, |app| {
            !app.video_views[ids[0]].player.state.lock().unwrap().playing
        });
        let paused = app.video_views[ids[0]]
            .player
            .state
            .lock()
            .unwrap()
            .position;
        let second = app.video_views[ids[1]]
            .player
            .state
            .lock()
            .unwrap()
            .position;
        app.preferences.selected = Some(SourceKey::Video(ids[0].into()));
        wait(&mut app, &ctx, |app| {
            app.video_views[ids[1]]
                .player
                .state
                .lock()
                .unwrap()
                .position
                > second + 0.2
        });
        assert_eq!(
            app.video_views[ids[0]]
                .player
                .state
                .lock()
                .unwrap()
                .position,
            paused
        );
        app.preferences.single = true;
        wait(&mut app, &ctx, |app| {
            app.video_views[ids[0]].player.state.lock().unwrap().playing
                && !app.video_views[ids[1]].player.state.lock().unwrap().playing
        });
        app.preferences.single = false;
        wait(&mut app, &ctx, |app| {
            app.video_views
                .values()
                .all(|view| view.player.state.lock().unwrap().playing)
        });
        drop(app);
        for _ in 0..20 {
            for id in ids {
                let directory = root.join("data/videos").join(id);
                let _ = std::fs::remove_file(directory.join("result.mp4"));
                let _ = std::fs::remove_dir(directory);
            }
            let _ = std::fs::remove_dir(root.join("data/videos"));
            let _ = std::fs::remove_dir(root.join("data"));
            if std::fs::remove_dir(&root).is_ok() {
                return;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        panic!("Native decoders did not release the temporary test files");
    }
    #[test]
    fn native_defaults_keep_verification_at_one_and_half_seconds() {
        assert_eq!(Settings::default().verify_seconds, 1.5);
        assert!(!Settings::default().alert_on_lying);
    }
    #[test]
    fn native_lying_alert_setting_roundtrips_and_reads_legacy_settings() {
        let legacy = serde_json::json!({"verify_seconds":0.8,"overlay_skeleton":true,
            "overlay_bbox":false,"overlay_confidence":false});
        let mut settings: Settings = serde_json::from_value(legacy).unwrap();
        assert!(!settings.alert_on_lying);
        settings.alert_on_lying = true;
        let saved = serde_json::to_value(&settings).unwrap();
        assert_eq!(saved["alert_on_lying"], true);
        assert_eq!(serde_json::from_value::<Settings>(saved).unwrap(), settings);
    }
    #[test]
    fn saved_camera_login_check_stays_in_dialog_and_masks_password() {
        let ctx = egui::Context::default();
        let mut fonts = egui::FontDefinitions::default();
        fonts.families.insert(
            egui::FontFamily::Name("semibold".into()),
            fonts.families[&egui::FontFamily::Proportional].clone(),
        );
        ctx.set_fonts(fonts);
        let mut app = FallGuardApp::with_client(
            std::env::temp_dir().join("fg-camera-check-layout"),
            NativeClient::offline(),
            Preferences::default(),
            None,
            true,
        );
        app.dialog = Some(Dialog::Camera);
        app.scan_finished = true;
        app.camera_host = "192.168.1.68".into();
        app.camera_password = "FixturePasswordOnly".into();
        app.scan_results = vec![
            "192.168.1.68".into(),
            "192.168.1.69".into(),
            "192.168.1.71".into(),
        ];
        app.snapshot.cameras.push(super::super::client::Camera {
            host: app.camera_host.clone(),
            name: "Phòng Ngủ".into(),
            status: "live".into(),
            ..Default::default()
        });
        for screen_height in [900., 650.] {
            let mut painted = String::new();
            for _ in 0..3 {
                let output = ctx.run(
                    egui::RawInput {
                        screen_rect: Some(Rect::from_min_size(
                            egui::Pos2::ZERO,
                            Vec2::new(1040., screen_height),
                        )),
                        ..Default::default()
                    },
                    |ctx| app.dialog(ctx),
                );
                painted.clear();
                for shape in output.shapes {
                    if let egui::Shape::Text(text) = shape.shape {
                        painted.push_str(&text.galley.job.text);
                        painted.push('\n');
                    }
                }
            }
            assert!(!painted.contains("FixturePasswordOnly"));
            if screen_height > 800. {
                assert!(
                    painted.contains("Kiểm tra đăng nhập"),
                    "content {:?}, area {:?}, painted labels: {painted}",
                    ctx.content_rect(),
                    ctx.memory(|m| m.area_rect(egui::Id::new("source-dialog")))
                );
            }
            let bounds = ctx
                .memory(|memory| memory.area_rect(egui::Id::new("source-dialog")))
                .unwrap();
            assert!(bounds.height() <= screen_height - 20., "{bounds:?}");
            assert!(bounds.width() <= 442.);
            assert!(app.dialog.is_some());
        }
    }
    #[test]
    fn imou_dialog_states_fit_and_never_paint_authorization_code() {
        let ctx = egui::Context::default();
        let mut fonts = egui::FontDefinitions::default();
        fonts.families.insert(
            egui::FontFamily::Name("semibold".into()),
            fonts.families[&egui::FontFamily::Proportional].clone(),
        );
        ctx.set_fonts(fonts);
        let mut app = FallGuardApp::with_client(
            std::env::temp_dir().join("fg-imou-layout-only"),
            NativeClient::offline(),
            Preferences::default(),
            None,
            true,
        );
        app.camera_remote = true;
        app.camera_password = "never-display-raw-code".into();
        for (decoded, busy) in [(false,false),(true,false),(true,true)] {
            app.imou_serial=if decoded {"FIXTURE12345678".into()} else {String::new()};
            app.busy=busy;
            app.dialog = Some(Dialog::Camera);
            for _ in 0..3 {
                let output = ctx.run(
                    egui::RawInput {
                        screen_rect: Some(Rect::from_min_size(
                            egui::Pos2::ZERO,
                            Vec2::new(1040., 650.),
                        )),
                        ..Default::default()
                    },
                    |ctx| app.dialog(ctx),
                );
                for shape in output.shapes {
                    if let egui::Shape::Text(text) = shape.shape {
                        assert!(!text.galley.job.text.contains("never-display-raw-code"));
                        assert!(
                            shape.clip_rect.right() <= 1040. && shape.clip_rect.bottom() <= 650.,
                            "dialog should fit minimum app window"
                        );
                    }
                }
            }
            assert!(app.dialog.is_some());
            let bounds = ctx
                .memory(|memory| memory.area_rect(egui::Id::new("source-dialog")))
                .unwrap();
            assert!(
                bounds.width() <= 442. && bounds.height() <= 620.,
                "Imou dialog overflow: {bounds:?}"
            );
            assert!(bounds.min.x >= 0. && bounds.min.y >= 0.);
        }
    }
    #[test]
    fn playback_clock_formats_minutes_and_seconds() {
        assert_eq!(time_label(16.29), "0:16");
        assert_eq!(time_label(435.1), "7:15");
    }
    #[test]
    fn notice_card_shows_ack_on_hover_and_clicks_to_dismiss() {
        let ctx = egui::Context::default();
        FallGuardApp::configure(&ctx);
        let mut hovered = None;
        let mut clicked = false;
        let mut card_center = egui::pos2(80., 30.);
        let paint_text = |output: &egui::FullOutput| -> String {
            let mut out = String::new();
            for shape in &output.shapes {
                if let egui::Shape::Text(text) = &shape.shape {
                    out.push_str(&text.galley.job.text);
                    out.push('\n');
                }
            }
            out
        };
        let idle = ctx.run(
            egui::RawInput {
                screen_rect: Some(Rect::from_min_size(egui::Pos2::ZERO, Vec2::new(320., 200.))),
                ..Default::default()
            },
            |ctx| {
                egui::CentralPanel::default().show(ctx, |ui| {
                    let prev = hovered.clone();
                    let mut next = None;
                    let resp = notice_card(ui, "inc-1", "PHÁT HIỆN NGÃ", "20:00:00", "Sân nhà", RED, prev.as_deref(), &mut next);
                    clicked = resp.clicked();
                    hovered = next;
                    card_center = resp.rect.center();
                });
            },
        );
        assert!(!paint_text(&idle).contains("Đã xác nhận"));
        assert!(!clicked);

        for _ in 0..2 {
            let prev = hovered.clone();
            let out = ctx.run(
                egui::RawInput {
                    screen_rect: Some(Rect::from_min_size(egui::Pos2::ZERO, Vec2::new(320., 200.))),
                    events: vec![egui::Event::PointerMoved(card_center)],
                    ..Default::default()
                },
                |ctx| {
                    egui::CentralPanel::default().show(ctx, |ui| {
                        let mut next = None;
                        clicked = notice_card(ui, "inc-1", "PHÁT HIỆN NGÃ", "20:00:00", "Sân nhà", RED, prev.as_deref(), &mut next).clicked();
                        hovered = next;
                    });
                },
            );
            if prev.as_deref() == Some("inc-1") {
                assert!(paint_text(&out).contains("Đã xác nhận"));
            }
        }
        assert_eq!(hovered.as_deref(), Some("inc-1"));

        let _ = ctx.run(
            egui::RawInput {
                screen_rect: Some(Rect::from_min_size(egui::Pos2::ZERO, Vec2::new(320., 200.))),
                events: vec![
                    egui::Event::PointerMoved(card_center),
                    egui::Event::PointerButton {
                        pos: card_center,
                        button: egui::PointerButton::Primary,
                        pressed: true,
                        modifiers: egui::Modifiers::NONE,
                    },
                    egui::Event::PointerButton {
                        pos: card_center,
                        button: egui::PointerButton::Primary,
                        pressed: false,
                        modifiers: egui::Modifiers::NONE,
                    },
                ],
                ..Default::default()
            },
            |ctx| {
                egui::CentralPanel::default().show(ctx, |ui| {
                    let prev = hovered.clone();
                    let mut next = None;
                    clicked = notice_card(ui, "inc-1", "PHÁT HIỆN NGÃ", "20:00:00", "Sân nhà", RED, prev.as_deref(), &mut next).clicked();
                    hovered = next;
                });
            },
        );
        assert!(clicked);
    }
}
