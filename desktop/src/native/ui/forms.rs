use super::super::preferences::{Alerts, Contact};
use super::*;

fn field(
    ui: &mut egui::Ui,
    value: &mut String,
    hint: &str,
    secret: bool,
    width: f32,
) -> egui::Response {
    super::super::inputs::show(
        ui,
        super::super::inputs::singleline(value, hint)
            .password(secret)
            .background_color(HOVER)
            .desired_width((width - 24.).max(0.))
            .min_size(Vec2::new(width, 36.)),
    )
    .response
}
fn subtle(ui: &mut egui::Ui, label: &str) -> egui::Response {
    ui.add(
        egui::Button::new(strong(label))
            .fill(SURFACE)
            .stroke(Stroke::new(1.0_f32, BORDER))
            .corner_radius(6)
            .min_size(Vec2::new(64., 28.)),
    )
}
fn scan_row(ui: &mut egui::Ui, host: &str, selected: bool) -> egui::Response {
    let (rect, _) = ui.allocate_exact_size(Vec2::new(ui.available_width(), 44.), Sense::hover());
    let response = ui.interact(
        rect,
        ui.make_persistent_id(("scan-camera", host)),
        Sense::click(),
    );
    ui.painter().rect_filled(
        rect,
        6,
        if selected || response.hovered() {
            HOVER
        } else {
            SURFACE
        },
    );
    ui.painter().rect_stroke(
        rect,
        6,
        Stroke::new(1.0_f32, if selected { TEXT } else { BORDER }),
        egui::StrokeKind::Inside,
    );
    ui.painter().text(
        rect.left_center() + Vec2::new(12., 0.),
        Align2::LEFT_CENTER,
        format!("{host}:554"),
        semibold(12.),
        TEXT,
    );
    let button = Rect::from_center_size(
        rect.right_center() - Vec2::new(40., 0.),
        Vec2::new(54., 26.),
    );
    ui.painter().rect_filled(button, 6, HOVER);
    ui.painter().rect_stroke(
        button,
        6,
        Stroke::new(1.0_f32, BORDER),
        egui::StrokeKind::Inside,
    );
    ui.painter().text(
        button.center(),
        Align2::CENTER_CENTER,
        "Chọn",
        semibold(12.),
        TEXT,
    );
    response.on_hover_cursor(egui::CursorIcon::PointingHand)
}
fn settings_card() -> Frame {
    Frame::new()
        .fill(HOVER)
        .stroke(Stroke::new(1.0_f32, BORDER))
        .corner_radius(6)
        .inner_margin(Margin::symmetric(16, 14))
}
fn section(ui: &mut egui::Ui, label: &str) {
    ui.label(strong(label).size(12.5));
    ui.add_space(2.);
}
fn divider(ui: &mut egui::Ui, width: f32) {
    let (rect, _) = ui.allocate_exact_size(Vec2::new(width, 1.), Sense::hover());
    ui.painter().line_segment(
        [rect.left_center(), rect.right_center()],
        Stroke::new(1.0_f32, BORDER),
    );
}

impl FallGuardApp {
    pub(super) fn open_settings(&mut self, tab: usize) {
        if let Some(local) = super::super::preferences::LocalSettings::load(&self.root) {
            if let Some(notifications) = &local.notifications {
                self.preferences.sound = notifications.sound;
                self.preferences.notices = notifications.notices;
            }
            self.local = local;
        }
        self.settings_open = true;
        self.settings_tab = tab;
        self.show_emergency_contacts = false;
        self.draft = self.snapshot.settings.as_ref().map(|s| s.settings.clone());
        self.local_draft = self.local.clone();
        self.notification_draft = [self.preferences.sound, self.preferences.notices];
        self.settings_error = None;
        self.contact_name.clear();
        self.contact_phone.clear();
        self.log("Mở cài đặt hệ thống");
    }
    pub(super) fn start_scan(&mut self) {
        if self.scanning {
            return;
        }
        self.scanning = true;
        self.scan_finished = false;
        self.dialog_error = None;
        self.log("Bắt đầu quét LAN");
        if self.client.commands.send(Command::Scan).is_err() {
            self.scanning = false;
            self.dialog_error = Some("Không kết nối được dịch vụ quét camera.".into());
        }
    }
    pub(super) fn open_camera_dialog(&mut self) {
        self.qr_scanner=None;self.qr_texture=None;self.qr_attempted=false;self.imou_serial.clear();
        self.dialog = Some(Dialog::Camera);
        self.dialog_error = None;
        self.scan_results.clear();
        self.camera_host.clear();
        self.camera_serial.clear();
        self.camera_password.clear();
        self.camera_remote_enabled = false;
        self.camera_check_result = None;
        self.log("Mở kết nối camera");
        if !self.camera_remote {
            self.start_scan();
        }
    }
    fn save_form(&mut self) {
        if self.busy {
            return;
        }
        self.local_draft.notifications = Some(super::super::preferences::Notifications {
            sound: self.notification_draft[0],
            notices: self.notification_draft[1],
        });
        self.pending_ai_save = self.draft.clone().filter(|settings| {
            self.snapshot.settings.as_ref().map(|s| &s.settings) != Some(settings)
        });
        self.settings_error = None;
        self.send(Command::SaveLocal {
            settings: self.local_draft.clone(),
        });
    }
    pub(super) fn settings(&mut self, ctx: &egui::Context) -> Option<Rect> {
        if !self.settings_open {
            return None;
        }
        let frame = Frame::new()
            .fill(SURFACE)
            .stroke(Stroke::new(1.0_f32, BORDER))
            .corner_radius(10)
            .inner_margin(0);
        let response = egui::Modal::new(egui::Id::new("settings-modal"))
            .frame(frame)
            .backdrop_color(Color32::from_black_alpha(166))
            .show(ctx, |ui| {
                ui.set_width(758.);
                ui.spacing_mut().item_spacing = Vec2::ZERO;
                Frame::new()
                    .inner_margin(Margin::symmetric(20, 16))
                    .show(ui, |ui| {
                        ui.set_min_height(24.);
                        ui.horizontal(|ui| {
                            ui.spacing_mut().item_spacing.x = 10.;
                            let (icon, _) =
                                ui.allocate_exact_size(Vec2::splat(24.), Sense::hover());
                            ui.painter().rect_filled(icon, 6, HOVER);
                            ui.painter().rect_stroke(
                                icon,
                                6,
                                Stroke::new(1.0_f32, BORDER),
                                egui::StrokeKind::Inside,
                            );
                            ui.painter().text(
                                icon.center(),
                                Align2::CENTER_CENTER,
                                "⚙",
                                FontId::proportional(16.),
                                MUTED,
                            );
                            ui.label(strong("Cài đặt hệ thống").size(14.));
                            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                if ui
                                    .add_enabled(
                                        !self.busy,
                                        egui::Button::new(text("×").size(18.).color(MUTED))
                                            .frame(false),
                                    )
                                    .clicked()
                                {
                                    self.settings_open = false;
                                    self.log("Đóng cài đặt hệ thống");
                                }
                            });
                        });
                    });
                divider(ui, 758.);
                ui.allocate_ui_with_layout(
                    Vec2::new(758., 404.),
                    Layout::left_to_right(Align::Min),
                    |ui| {
                        ui.spacing_mut().item_spacing = Vec2::ZERO;
                        ui.allocate_ui_with_layout(
                            Vec2::new(200., 404.),
                            Layout::top_down(Align::Min),
                            |ui| {
                                Frame::new()
                                    .fill(BG)
                                    .inner_margin(Margin::symmetric(10, 16))
                                    .show(ui, |ui| {
                                        ui.set_width(180.);
                                        ui.set_min_height(372.);
                                        ui.spacing_mut().item_spacing.y = 8.;
                                        for (index, label) in [
                                            "Độ nhạy & AI",
                                            "Cảnh báo & Khẩn cấp",
                                            "Cài đặt chất lượng",
                                            "Liên kết",
                                        ]
                                        .into_iter()
                                        .enumerate()
                                        {
                                            if nav_button(
                                                ui,
                                                index,
                                                label,
                                                self.settings_tab == index,
                                            )
                                            .clicked()
                                            {
                                                self.settings_tab = index;
                                                self.log(format!("Mở cài đặt: {label}"));
                                            }
                                        }
                                    });
                            },
                        );
                        let (line, _) = ui.allocate_exact_size(Vec2::new(1., 404.), Sense::hover());
                        ui.painter().line_segment(
                            [line.center_top(), line.center_bottom()],
                            Stroke::new(1.0_f32, BORDER),
                        );
                        ui.allocate_ui_with_layout(
                            Vec2::new(557., 404.),
                            Layout::top_down(Align::Min),
                            |ui| {
                                Frame::new().inner_margin(Margin::symmetric(24, 20)).show(
                                    ui,
                                    |ui| {
                                        ui.set_width(509.);
                                        ui.spacing_mut().item_spacing = Vec2::new(8., 8.);
                                        let scroll = egui::ScrollArea::vertical()
                                    .id_salt(("settings-page", self.settings_tab))
                                    .max_height(364.)
                                    .auto_shrink([false, false])
                                    .scroll_bar_visibility(
                                        egui::scroll_area::ScrollBarVisibility::AlwaysHidden,
                                    )
                                    ;
                                        let scroll = if self.smoke
                                            && std::env::args()
                                                .any(|a| a == "--settings-scroll-preview")
                                        {
                                            scroll.vertical_scroll_offset(190.)
                                        } else if self.settings_tab == 1
                                            && std::mem::take(&mut self.show_emergency_contacts)
                                        {
                                            scroll.vertical_scroll_offset(0.)
                                        } else {
                                            scroll
                                        };
                                        scroll.show(ui, |ui| {
                                            ui.set_width(509.);
                                            if let Some(error) = &self.settings_error {
                                                ui.with_layout(Layout::top_down(Align::Center),|ui| {ui.add(egui::Label::new(text(error).color(RED)).wrap());});
                                                ui.add_space(4.);
                                            }
                                            ui.add_enabled_ui(!self.busy, |ui| {
                                                match self.settings_tab {
                                                    0 => self.ai_form(ui),
                                                    1 => self.alerts_form(ui),
                                                    2 => self.quality_form(ui),
                                                    _ => self.links_form(ui),
                                                }
                                            });
                                        });
                                    },
                                );
                            },
                        );
                    },
                );
                divider(ui, 758.);
                Frame::new()
                    .inner_margin(Margin::symmetric(20, 12))
                    .show(ui, |ui| {
                        ui.set_min_height(32.);
                        ui.horizontal(|ui| {
                            if ui
                                .add_enabled(
                                    !self.busy && self.settings_tab != 3,
                                    egui::Button::new(small("Đặt lại mặc định")).frame(false),
                                )
                                .clicked()
                            {
                                match self.settings_tab {
                                    0 => self.draft = Some(Settings::default()),
                                    1 => {
                                        self.local_draft.alerts = Alerts::default();
                                        self.notification_draft = [true, true];
                                    }
                                    _ => self.local_draft.quality = crate::quality::Quality::default(),
                                };
                                self.settings_error = None;
                            }
                            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                ui.spacing_mut().item_spacing.x = 8.;
                                if ui
                                    .add_enabled(
                                        !self.busy
                                            && self.settings_tab != 3
                                            && (self.settings_tab != 0 || self.draft.is_some()),
                                        egui::Button::new(
                                            strong(if self.busy {
                                                "Đang lưu…"
                                            } else {
                                                "Lưu cài đặt"
                                            })
                                            .color(BG),
                                        )
                                        .fill(TEXT)
                                        .corner_radius(6)
                                        .min_size(Vec2::new(114., 32.)),
                                    )
                                    .clicked()
                                {
                                    self.save_form();
                                }
                                if ui
                                    .add_enabled(
                                        !self.busy,
                                        egui::Button::new(strong("Đóng"))
                                            .fill(HOVER)
                                            .stroke(Stroke::new(1.0_f32, BORDER))
                                            .corner_radius(6)
                                            .min_size(Vec2::new(56., 32.)),
                                    )
                                    .clicked()
                                {
                                    self.settings_open = false;
                                    self.log("Đóng cài đặt hệ thống");
                                }
                            });
                        });
                    });
            });
        if response.should_close() && !self.busy && !self.zalo_open {
            self.settings_open = false;
            self.log("Đóng cài đặt hệ thống");
        }
        Some(response.response.rect)
    }
    fn ai_form(&mut self, ui: &mut egui::Ui) {
        let Some(draft) = &mut self.draft else {
            ui.label(small("Đang tải cài đặt AI…"));
            return;
        };
        settings_card().show(ui, |ui| {
            ui.set_width(ui.available_width());
            overlay_row(ui, "Cảnh báo khi nằm", &mut draft.alert_on_lying);
            ui.label(small("Báo ngay, kể cả trên ghế hoặc giường."));
        });
        ui.add_space(12.);
        section(ui, "Thời gian xác minh ngã");
        settings_card().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.spacing_mut().item_spacing.y = 4.;
            ui.horizontal(|ui| {
                ui.label(strong("Ngưỡng thời gian xác nhận:"));
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    Frame::new()
                        .fill(SURFACE)
                        .stroke(Stroke::new(1.0_f32, BORDER))
                        .corner_radius(4)
                        .inner_margin(Margin::symmetric(6, 2))
                        .show(ui, |ui| {
                            ui.label(strong(if draft.verify_seconds == 0. {
                                "Báo ngay".into()
                            } else {
                                format!("{:.1} giây", draft.verify_seconds)
                            }));
                        });
                });
            });
            ui.scope(|ui| {
                ui.spacing_mut().slider_width = ui.available_width();
                ui.visuals_mut().selection.bg_fill = TEXT;
                ui.visuals_mut().widgets.inactive.bg_fill = BORDER;
                let slider = ui.add(
                    egui::Slider::new(&mut draft.verify_seconds, 0.0..=2.5)
                        .step_by(0.1)
                        .show_value(false)
                        .trailing_fill(true),
                );
                let radius = slider.rect.height() / 2.5;
                let x = slider.rect.left()
                    + radius
                    + (slider.rect.width() - 2. * radius) * (draft.verify_seconds / 2.5) as f32;
                ui.painter().circle_filled(
                    egui::pos2(x, slider.rect.center().y),
                    radius + 0.5,
                    TEXT,
                );
            });
            ui.columns(3, |cols| {
                cols[0].label(small("0s (Báo ngay)"));
                cols[1].with_layout(Layout::top_down(Align::Center), |ui| {
                    ui.label(small("1.5s (Tiêu chuẩn)"));
                });
                cols[2].with_layout(Layout::right_to_left(Align::Min), |ui| {
                    ui.label(small("2.5s (Chặt chẽ)"));
                });
            });
            ui.horizontal(|ui| {
                ui.spacing_mut().item_spacing.x = 6.;
                ui.add_space(((ui.available_width() - 314.) / 2.).max(0.));
                for (value, label, width) in [
                    (0., "Báo ngay", 64.),
                    (0.8, "0.8s (Nhạy)", 82.),
                    (1.5, "1.5s", 46.),
                    (2.5, "2.5s (Chặt chẽ)", 104.),
                ] {
                    let active = (draft.verify_seconds - value).abs() < 0.01;
                    if ui
                        .add_sized(
                            Vec2::new(width, 22.),
                            egui::Button::new(small(label).color(if active {
                                TEXT
                            } else {
                                MUTED
                            }))
                            .fill(SURFACE)
                            .corner_radius(4)
                            .stroke(Stroke::new(1.0_f32, if active { TEXT } else { BORDER })),
                        )
                        .clicked()
                    {
                        draft.verify_seconds = value;
                    }
                }
            });
        });
        ui.add_space(12.);
        section(ui, "Lớp phủ hình ảnh AI");
        settings_card().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.spacing_mut().item_spacing.y = 0.;
            overlay_row(ui, "Khung xương", &mut draft.overlay_skeleton);
            ui.separator();
            overlay_row(ui, "Khung bao người", &mut draft.overlay_bbox);
            ui.separator();
            overlay_row(
                ui,
                "Độ tin cậy nhận diện người",
                &mut draft.overlay_confidence,
            );
        });
    }
    fn alerts_form(&mut self, ui: &mut egui::Ui) {
        section(ui, "Danh bạ khẩn cấp (Emergency Contacts)");
        settings_card().show(ui, |ui| {
            ui.set_width(ui.available_width());
            if self.local_draft.alerts.contacts.is_empty() {
                let (rect, _) =
                    ui.allocate_exact_size(Vec2::new(ui.available_width(), 56.), Sense::hover());
                for (start, end) in [
                    (rect.left_top(), rect.right_top()),
                    (rect.right_top(), rect.right_bottom()),
                    (rect.right_bottom(), rect.left_bottom()),
                    (rect.left_bottom(), rect.left_top()),
                ] {
                    let direction = (end - start).normalized();
                    let length = (end - start).length();
                    let mut at = 0.;
                    while at < length {
                        ui.painter().line_segment(
                            [
                                start + direction * at,
                                start + direction * (at + 4.).min(length),
                            ],
                            Stroke::new(1.0_f32, BORDER),
                        );
                        at += 8.;
                    }
                }
                ui.painter().text(
                    rect.center(),
                    Align2::CENTER_CENTER,
                    "Chưa có liên hệ khẩn cấp nào",
                    FontId::proportional(12.),
                    MUTED,
                );
            } else {
                let mut remove = None;
                for (index, contact) in self.local_draft.alerts.contacts.iter().enumerate() {
                    Frame::new()
                        .fill(SURFACE)
                        .corner_radius(6)
                        .inner_margin(10)
                        .show(ui, |ui| {
                            ui.horizontal(|ui| {
                                ui.vertical(|ui| {
                                    ui.label(strong(&contact.name));
                                    ui.label(small(&contact.phone));
                                });
                                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                    if ui.small_button("×").clicked() {
                                        remove = Some(index);
                                    }
                                });
                            });
                        });
                }
                if let Some(index) = remove {
                    self.local_draft.alerts.contacts.remove(index);
                }
            }
            ui.horizontal(|ui| {
                let width = ((ui.available_width() - 90.) / 2.).max(80.);
                field(ui, &mut self.contact_name, "Họ và tên...", false, width);
                field(
                    ui,
                    &mut self.contact_phone,
                    "Số điện thoại...",
                    false,
                    width,
                );
                if ui
                    .add_sized(
                        Vec2::new(74., 34.),
                        egui::Button::new(strong("+  Thêm"))
                            .fill(SURFACE)
                            .corner_radius(6),
                    )
                    .clicked()
                {
                    if self.contact_name.trim().is_empty() || self.contact_phone.trim().is_empty() {
                        self.settings_error =
                            Some("Nhập họ tên và số điện thoại của liên hệ.".into());
                    } else {
                        self.local_draft.alerts.contacts.push(Contact {
                            name: self.contact_name.trim().into(),
                            phone: self.contact_phone.trim().into(),
                        });
                        self.contact_name.clear();
                        self.contact_phone.clear();
                        self.settings_error = None;
                    }
                }
            });
        });
        ui.add_space(12.);
        section(ui, "Thông báo trên ứng dụng");
        settings_card().show(ui, |ui| {
            overlay_row(
                ui,
                "Âm thanh khi phát hiện ngã",
                &mut self.notification_draft[0],
            );
            overlay_row(
                ui,
                "Thông báo trong ứng dụng",
                &mut self.notification_draft[1],
            );
        });
    }
    fn quality_form(&mut self, ui: &mut egui::Ui) {
        section(ui, "Chất lượng hình ảnh");
        for (quality, label, detail) in [
            (crate::quality::Quality::Low, "Yếu", "480 px · 30 FPS"),
            (crate::quality::Quality::Balanced, "Bình thường", "640 px · 30 FPS"),
            (crate::quality::Quality::High, "Cao", "960 px · 30 FPS"),
        ] {
            let selected = self.local_draft.quality == quality;
            let (rect, response) =
                ui.allocate_exact_size(Vec2::new(ui.available_width(), 48.), Sense::click());
            response.widget_info(|| {
                egui::WidgetInfo::selected(
                    egui::WidgetType::SelectableLabel,
                    ui.is_enabled(),
                    selected,
                    label,
                )
            });
            let fill = if selected || response.hovered() {
                Color32::from_gray(23)
            } else {
                HOVER
            };
            let border = if response.has_focus() {
                TEXT
            } else if selected {
                Color32::from_gray(199)
            } else {
                Color32::from_gray(41)
            };
            let painter = ui.painter();
            painter.rect_filled(rect, 10, fill);
            painter.rect_stroke(rect, 10, Stroke::new(1_f32, border), egui::StrokeKind::Inside);
            painter.text(
                rect.left_center() + Vec2::new(16., 0.),
                Align2::LEFT_CENTER,
                label,
                semibold(12.),
                TEXT,
            );
            painter.text(
                rect.right_center() - Vec2::new(16., 0.),
                Align2::RIGHT_CENTER,
                detail,
                FontId::proportional(11.),
                Color32::from_gray(146),
            );
            if response.on_hover_cursor(egui::CursorIcon::PointingHand).clicked() {
                self.local_draft.quality = quality;
            }
        }
    }
    fn imou_form(&mut self, ui: &mut egui::Ui) {
        if self.imou_serial.is_empty() && !self.qr_attempted && !self.smoke && !self.busy {
            self.qr_attempted=true;
            self.qr_scanner=Some(super::super::scanner::Scanner::start(ui.ctx().clone()));
        }
        let result=self.qr_scanner.as_ref().and_then(|scanner|{
            scanner.result.lock().unwrap().take().or_else(||
                (scanner.frame.lock().unwrap().is_none() && self.qr_texture.is_none() && scanner.started.elapsed()>Duration::from_secs(12))
                    .then(||Err("Camera chưa sẵn sàng. Tải ảnh lên.".into())))
        });
        if let Some(result)=result {
            self.qr_scanner=None;self.qr_texture=None;
            match result {
                Ok(serial)=>{self.imou_serial=serial;self.camera_password.clear();self.remote_password_focus=true;self.dialog_error=None;},
                Err(error)=>self.dialog_error=Some(error),
            }
        }
        if let Some(scanner)=&self.qr_scanner {
            if let Some((sequence,image))=scanner.frame.lock().unwrap().take() {
                if let Some(texture)=&mut self.qr_texture {texture.handle.set(image,egui::TextureOptions::LINEAR);texture.sequence=sequence;texture.at=Instant::now();}
                else {self.qr_texture=Some(Texture{handle:ui.ctx().load_texture("qr-webcam",image,egui::TextureOptions::LINEAR),sequence,at:Instant::now()});}
            }
            ui.ctx().request_repaint_after(Duration::from_millis(100));
        }
        ui.vertical_centered(|ui| {
            ui.add_space(8.);
            if !self.imou_serial.is_empty() {
                ui.add_space(12.);
                if let Some(logo)=&self.brand_logo {ui.image((logo.id(),Vec2::splat(32.)));}
                ui.add_space(6.);
                ui.label(text("F A L L G U A R D").size(9.).color(MUTED));
                ui.add_space(16.);
                let mut connect=false;
                ui.scope(|ui| {
                    ui.set_max_width(336.);
                    egui::Frame::new().fill(Color32::from_rgba_unmultiplied(18,18,18,220))
                        .stroke(Stroke::new(1_f32,Color32::from_white_alpha(24))).corner_radius(12.)
                        .inner_margin(egui::Margin::symmetric(10,0)).show(ui,|ui| {
                            ui.spacing_mut().item_spacing.x=0.;
                            ui.horizontal(|ui| {
                                let response=super::super::inputs::show(ui,super::super::inputs::singleline(&mut self.camera_password,"Mật khẩu thiết bị")
                                    .char_limit(256).frame(false).desired_width(220.).min_size(Vec2::new(220.,44.))).response;
                                if self.remote_password_focus {response.request_focus();self.remote_password_focus=false;}
                                let ready=!self.busy && !self.camera_password.is_empty();
                                connect|=ready && response.lost_focus() && ui.input(|i|i.key_pressed(egui::Key::Enter));
                                if self.busy {ui.add_space(12.);ui.spinner();}
                                else {connect|=ui.add_enabled(ready,egui::Button::new(strong("Kết nối")).frame(false).min_size(Vec2::new(84.,44.))).clicked();}
                            });
                        });
                });
                ui.add_space(8.);
                if ui.add_enabled(!self.busy,egui::Button::new(small("Quét lại")).frame(false)).clicked() {
                    self.imou_serial.clear();self.camera_password.clear();self.dialog_error=None;self.qr_attempted=false;
                }
                if connect {self.send(Command::BridgeConnect{serial:self.imou_serial.clone(),password:self.camera_password.clone()});}
                return;
            }
            let side=220_f32.min(ui.available_width()-20.);
            let (rect,response)=ui.allocate_exact_size(Vec2::splat(side),egui::Sense::click());
            let painter=ui.painter();
            painter.rect_filled(rect,16,Color32::BLACK);
            for (x,y,sx,sy) in [(rect.left(),rect.top(),1.,1.),(rect.right(),rect.top(),-1.,1.),(rect.left(),rect.bottom(),1.,-1.),(rect.right(),rect.bottom(),-1.,-1.)] {
                painter.line_segment([egui::pos2(x+sx*24.,y),egui::pos2(x,y)],Stroke::new(2_f32,TEXT));
                painter.line_segment([egui::pos2(x,y),egui::pos2(x,y+sy*24.)],Stroke::new(2_f32,TEXT));
            }
            if let Some(texture)=&self.qr_texture {
                let size=texture.handle.size_vec2();
                let fraction=Vec2::new((size.y/size.x).min(1.),(size.x/size.y).min(1.));
                let uv=Rect::from_center_size(egui::pos2(0.5,0.5),fraction);
                painter.image(texture.handle.id(),rect.shrink(2.),uv,Color32::WHITE);
            }
            let lens=Rect::from_center_size(rect.center(),Vec2::new(42.,32.));
            if self.qr_texture.is_none() {
                if self.qr_scanner.is_some() {
                     
                     
                    let spinner_rect = Rect::from_center_size(rect.center(), Vec2::splat(22.));
                    egui::Spinner::new().paint_at(ui, spinner_rect);
                } else {
                    painter.rect_stroke(lens, 7, Stroke::new(1.3_f32, MUTED), egui::StrokeKind::Inside);
                    painter.circle_stroke(lens.center(), 8., Stroke::new(1.3_f32, MUTED));
                }
            }
            if response.clicked() && self.qr_scanner.is_none() && !self.busy {self.qr_attempted=false;self.dialog_error=None;}
            let mut upload=false;
            ui.add_space(12.);
            upload |= ui.add_enabled_ui(!self.busy,|ui|ui.add_sized(Vec2::new(260.,40.),egui::Button::new(strong("Tải ảnh lên")).fill(Color32::from_rgba_unmultiplied(18,18,18,220)).stroke(Stroke::new(1_f32,BORDER)).corner_radius(12))).inner.clicked();
            if upload {
                self.qr_scanner=None;self.qr_texture=None;
                if let Some(path)=rfd::FileDialog::new().add_filter("Ảnh QR",&["jpg","jpeg","png"]).pick_file() {self.send(Command::ImouQr(path));}
            }
            if self.busy {ui.spinner();}
        });
    }
    pub(super) fn dialog(&mut self, ctx: &egui::Context) {
        let Some(mut dialog) = self.dialog.take() else {
            self.qr_scanner=None;self.qr_texture=None;
            return;
        };
        let mut keep = true;
        let response = egui::Modal::new(egui::Id::new("source-dialog"))
            .frame(card().inner_margin(20))
            .backdrop_color(Color32::from_black_alpha(166))
            .show(ctx, |ui| {
                ui.set_width(398.);
                ui.set_max_height((ctx.content_rect().height()-80.).max(240.));
                ui.spacing_mut().item_spacing = Vec2::new(8., 10.);
                let heading = match dialog {
                    Dialog::Camera => "Kết nối camera",
                    Dialog::Rename(ref source, _) => {
                        if matches!(source.key, SourceKey::Video(_)) {
                            "Đổi tên video"
                        } else {
                            "Đổi tên camera"
                        }
                    }
                    Dialog::Delete(ref source) => {
                        if matches!(source.key, SourceKey::Video(_)) {
                            "Xác nhận xóa video"
                        } else {
                            "Xác nhận xóa camera"
                        }
                    }
                };
                let (heading_rect,_) = ui.allocate_exact_size(Vec2::new(398.,24.),egui::Sense::hover());
                ui.painter().text(heading_rect.center(),egui::Align2::CENTER_CENTER,heading,semibold(13.),TEXT);
                ui.scope(|ui| {
                    if self.busy {ui.disable();}
                    if ui.put(Rect::from_min_size(egui::pos2(heading_rect.right()-24.,heading_rect.top()),Vec2::splat(24.)),egui::Button::new(text("×").size(19.).color(MUTED)).frame(false)).clicked(){keep=false;}
                });
                egui::ScrollArea::vertical()
                    .id_salt("source-dialog-body")
                    .max_height((ctx.content_rect().height()-140.).max(220.))
                    .auto_shrink([false,true])
                    .scroll_bar_visibility(egui::scroll_area::ScrollBarVisibility::AlwaysHidden)
                    .show(ui, |ui| {
                match &mut dialog {
                    Dialog::Camera => {
                        ui.horizontal(|ui| {
                            for (remote, label) in [(false, "Mạng LAN"), (true, "Quét QR")] {
                                if ui
                                    .add_sized(
                                        Vec2::new(195., 30.),
                                        egui::Button::new(strong(label))
                                            .fill(if self.camera_remote == remote {
                                                HOVER
                                            } else {
                                                SURFACE
                                            })
                                            .stroke(Stroke::new(
                                                1.0_f32,
                                                if self.camera_remote == remote {
                                                    TEXT
                                                } else {
                                                    BORDER
                                                },
                                            )),
                                    )
                                    .clicked()
                                {
                                    if self.camera_remote!=remote {self.qr_scanner=None;self.qr_texture=None;self.qr_attempted=false;}
                                    self.camera_remote = remote;
                                    self.dialog_error = None;
                                    self.camera_password.clear();
                                    if !remote && !self.scan_finished && !self.scanning {
                                        self.start_scan();
                                    }
                                }
                            }
                        });
                        if self.camera_remote {
                            self.imou_form(ui);
                        } else {
                            ui.add_space(2.);
                            if ui
                                .add_enabled_ui(!self.scanning, |ui| {
                                    primary_button(
                                        ui,
                                        if self.scanning {
                                            "Đang quét mạng LAN…"
                                        } else if self.scan_finished {
                                            "Quét lại mạng LAN"
                                        } else {
                                            "Quét mạng LAN"
                                        },
                                        398.,
                                        46.,
                                    )
                                })
                                .inner
                                .clicked()
                            {
                                self.start_scan();
                            }
                            if self.scanning {
                                ui.label(small("Đang quét các thiết bị RTSP trong mạng cục bộ…"));
                            } else if !self.scan_results.is_empty() {
                                ui.label(small("Chọn camera từ danh sách:"));
                                let hosts = self.scan_results.clone();
                                egui::ScrollArea::vertical()
                                    .id_salt("scan-results")
                                    .max_height(148.)
                                    .auto_shrink([false, true])
                                    .scroll_bar_visibility(
                                        egui::scroll_area::ScrollBarVisibility::AlwaysHidden,
                                    )
                                    .show(ui, |ui| {
                                        for host in hosts {
                                            if scan_row(ui, &host, self.camera_host == host)
                                                .clicked()
                                            {
                                                self.camera_host = host;
                                                self.camera_check_result = None;
                                                self.dialog_error = None;
                                            }
                                        }
                                    });
                            } else if self.scan_finished {
                                ui.label(small("Không tìm thấy camera nào trên mạng LAN"));
                            }
                            divider(ui, 398.);
                            ui.label(small(if self.camera_host.is_empty() {
                                "Chưa chọn camera".into()
                            } else {
                                format!("Camera đã chọn: {}:554", self.camera_host)
                            }));
                            let existing = self.snapshot.cameras.iter().any(|camera| camera.host == self.camera_host && camera.provider != "imou");
                            let password_changed = field(ui, &mut self.camera_password, "Mật khẩu / Safety Code", false, 398.).changed();
                            if !existing {
                                ui.checkbox(&mut self.camera_remote_enabled, small("Kết nối từ xa luôn"));
                                if self.camera_remote_enabled {
                                    field(ui, &mut self.camera_serial, "S/N camera", false, 398.);
                                }
                            }
                            if password_changed {
                                self.camera_check_result = None;
                                self.dialog_error = None;
                            }
                            if existing {
                                ui.add(egui::Label::new(small("Camera đã có trong danh sách. Kiểm tra không thay đổi thông tin đang lưu.")).wrap());
                            }
                            if ui
                                .add_enabled_ui(
                                    !self.busy
                                        && !self.scanning
                                        && !self.camera_host.is_empty()
                                        && !self.camera_password.is_empty()
                                        && (existing || !self.camera_remote_enabled || crate::imou::qr::serial(&self.camera_serial).is_ok()),
                                    |ui| {
                                        primary_button(
                                            ui,
                                            if self.busy {
                                                "Đang kiểm tra…"
                                            } else if existing {
                                                "Kiểm tra đăng nhập"
                                            } else {
                                                "Thêm camera"
                                            },
                                            398.,
                                            46.,
                                        )
                                    },
                                )
                                .inner
                                .clicked()
                            {
                                self.camera_check_result = None;
                                self.dialog_error = None;
                                if existing {
                                    self.send(Command::CheckCamera { host:self.camera_host.clone(), user:"admin".into(), password:self.camera_password.clone() });
                                } else { self.send(Command::AddCamera {
                                    host: self.camera_host.clone(),
                                    name: self.camera_name.trim().into(),
                                    user: "admin".into(),
                                    password: self.camera_password.clone(),
                                    serial: if self.camera_remote_enabled { self.camera_serial.trim().into() } else { String::new() },
                                }); }
                            }
                            if let Some(message) = &self.camera_check_result {
                                ui.add(egui::Label::new(text(message).color(GREEN)).wrap());
                            }
                        }
                    }
                    Dialog::Rename(source, name) => {
                        ui.label(small("Tên hiển thị"));
                        field(ui, name, "Ví dụ: Phòng khách, Sân trước...", false, 398.);
                        ui.horizontal(|ui| {
                            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                if ui
                                    .add_enabled(
                                        !self.busy && !name.trim().is_empty(),
                                        egui::Button::new(strong("Lưu thay đổi").color(BG))
                                            .fill(TEXT)
                                            .min_size(Vec2::new(120., 34.)),
                                    )
                                    .clicked()
                                {
                                    self.send(Command::Rename(
                                        source.key.clone(),
                                        name.trim().into(),
                                    ));
                                }
                                if subtle(ui, "Hủy").clicked() {
                                    keep = false;
                                }
                            });
                        });
                    }
                    Dialog::Delete(source) => {
                        ui.label(strong(&source.name));
                        ui.add_space(8.);
                        ui.horizontal(|ui| {
                            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                if ui
                                    .add_enabled(
                                        !self.busy,
                                        egui::Button::new(
                                            strong(if matches!(source.key, SourceKey::Video(_)) {
                                                "Xóa video"
                                            } else {
                                                "Xóa camera"
                                            })
                                            .color(RED),
                                        )
                                        .stroke(Stroke::new(1.0_f32, RED))
                                        .min_size(Vec2::new(96., 34.)),
                                    )
                                    .clicked()
                                {
                                    self.send(Command::Delete(source.key.clone()));
                                }
                                if subtle(ui, "Hủy").clicked() {
                                    keep = false;
                                }
                            });
                        });
                    }
                }
                if let Some(error) = &self.dialog_error {
                    ui.vertical_centered(|ui|{ui.colored_label(RED, error);});
                }
                });
            });
        if response.should_close() && !self.busy {
            keep = false;
        }
        if keep {
            self.dialog = Some(dialog);
        } else {
            self.qr_scanner=None;self.qr_texture=None;self.qr_attempted=false;
            self.camera_password.clear();
            self.camera_serial.clear();
            self.camera_remote_enabled = false;
            self.camera_check_result = None;
            self.imou_serial.clear();
            self.log("Đóng hộp thoại");
        }
    }
}
