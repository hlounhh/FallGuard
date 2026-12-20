use super::*;

impl FallGuardApp {
    pub(super) fn zalo_command(&mut self, action: &str, body: serde_json::Value) {
        if self.smoke
            && std::env::args().any(|arg| arg == "--zalo-preview" || arg == "--zalo-linked-preview")
        {
            return;
        }
        if self.zalo_loading {
            return;
        }
        self.zalo_loading = true;
        let _ = self.client.commands.send(Command::Zalo {
            action: action.into(),
            body,
            generation: self.zalo_generation,
        });
    }

    fn integration_button(
        &mut self,
        ui: &mut egui::Ui,
        name: &'static str,
        subtitle: Option<&str>,
        icon_bytes: &[u8],
    ) -> egui::Response {
        let icon = self.link_icons.entry(name).or_insert_with(|| {
            let image = image::load_from_memory(icon_bytes)
                .expect("embedded integration icon")
                .into_rgba8();
            ui.ctx().load_texture(
                name,
                egui::ColorImage::from_rgba_unmultiplied(
                    [image.width() as usize, image.height() as usize],
                    image.as_raw(),
                ),
                egui::TextureOptions::LINEAR,
            )
        });
        let (rect, response) =
            ui.allocate_exact_size(Vec2::new(ui.available_width(), 70.), Sense::click());
        response.widget_info(|| {
            egui::WidgetInfo::labeled(egui::WidgetType::Button, ui.is_enabled(), name)
        });
        ui.painter()
            .rect_filled(rect, 8, if response.hovered() { HOVER } else { SURFACE });
        ui.painter().rect_stroke(
            rect,
            8,
            Stroke::new(1.0_f32, if response.hovered() { MUTED } else { BORDER }),
            egui::StrokeKind::Inside,
        );
        let icon_rect =
            Rect::from_center_size(rect.left_center() + Vec2::new(32., 0.), Vec2::splat(30.));
        ui.painter().image(
            icon.id(),
            icon_rect,
            Rect::from_min_max(egui::Pos2::ZERO, egui::pos2(1., 1.)),
            TEXT,
        );
        let x = rect.left() + 64.;
        ui.painter().text(
            egui::pos2(
                x,
                rect.center().y - if subtitle.is_some() { 9. } else { 0. },
            ),
            Align2::LEFT_CENTER,
            name,
            semibold(13.),
            TEXT,
        );
        if let Some(subtitle) = subtitle {
            ui.painter().text(
                egui::pos2(x, rect.center().y + 12.),
                Align2::LEFT_CENTER,
                subtitle,
                FontId::proportional(12.),
                MUTED,
            );
        }
        ui.painter().text(
            rect.right_center() - Vec2::new(18., 0.),
            Align2::CENTER_CENTER,
            "›",
            FontId::proportional(18.),
            MUTED,
        );
        response.on_hover_cursor(egui::CursorIcon::PointingHand)
    }

    pub(super) fn links_form(&mut self, ui: &mut egui::Ui) {
        ui.label(strong("Liên kết tài khoản").size(12.5));
        ui.add_space(14.);
        if self
            .integration_button(
                ui,
                "Zalo",
                Some("Liên kết tài khoản"),
                include_bytes!("../../../assets/integrations/zalo.png"),
            )
            .clicked()
        {
            self.zalo_open = true;
            self.zalo_opening = true;
            self.zalo_generation += 1;
            self.zalo_pair = None;
            self.zalo_message.clear();
            self.zalo_value["state"] = serde_json::Value::Null;
            self.zalo_command("pair", serde_json::json!({}));
        }
        ui.add_space(10.);
        if self
            .integration_button(
                ui,
                "SMS",
                None,
                include_bytes!("../../../assets/integrations/sms.png"),
            )
            .clicked()
        {
            self.settings_tab = 1;
            self.show_emergency_contacts = true;
        }
    }

    pub(super) fn zalo_dialog(&mut self, ctx: &egui::Context) {
        if !self.zalo_open {
            return;
        }
        if !self.settings_open {
            self.zalo_open = false;
            self.zalo_generation += 1;
            self.zalo_loading = false;
            return;
        }
        let fixture = self.smoke
            && std::env::args()
                .any(|arg| arg == "--zalo-preview" || arg == "--zalo-linked-preview");
        if !fixture
            && !self.zalo_loading
            && self.zalo_last_poll.elapsed() > Duration::from_secs(3)
            && self.zalo_value["state"] != "linked"
            && self.zalo_value["state"] != "expired"
        {
            if let Some(code) = self
                .zalo_pair
                .as_ref()
                .and_then(|p| p["code"].as_str())
                .map(str::to_owned)
            {
                self.zalo_command(&format!("pair?code={code}"), serde_json::json!({}));
            }
        }
        let matrix = self
            .zalo_pair
            .as_ref()
            .and_then(|v| v["qr_matrix"].as_array())
            .cloned()
            .unwrap_or_default();
        let pending = self.zalo_pair.is_some() && self.zalo_value["state"] != "linked";
        let recipients = self.zalo_value["recipients"]
            .as_array()
            .cloned()
            .unwrap_or_default();
        let mut close = false;
        let response = egui::Modal::new(egui::Id::new("zalo-link-modal"))
            .frame(
                Frame::new()
                    .fill(SURFACE)
                    .stroke(Stroke::new(1.0_f32, BORDER))
                    .corner_radius(12)
                    .inner_margin(20),
            )
            .backdrop_color(Color32::from_black_alpha(130))
            .show(ctx, |ui| {
                ui.set_width(300.);
                
                if pending || (self.zalo_loading && self.zalo_pair.is_none()) {
                    ui.set_min_height(312.);
                }
                ui.horizontal(|ui| {
                    ui.label(strong("Liên kết Zalo").size(15.));
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        if ui.button("×").clicked() {
                            close = true;
                        }
                    });
                });
                ui.add_space(12.);
                if !recipients.is_empty() {
                    egui::ScrollArea::vertical()
                        .id_salt("zalo-recipients")
                        .max_height(84.)
                        .scroll_bar_visibility(egui::scroll_area::ScrollBarVisibility::AlwaysHidden)
                        .show(ui, |ui| {
                            for recipient in &recipients {
                                ui.horizontal(|ui| {
                                    ui.label(strong(
                                        recipient["name"].as_str().unwrap_or("Tài khoản Zalo"),
                                    ));
                                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                        if ui
                                            .add_enabled(
                                                !self.zalo_loading,
                                                egui::Button::new("Hủy liên kết"),
                                            )
                                            .clicked()
                                        {
                                            self.zalo_command(
                                                "unlink",
                                                serde_json::json!({"id":recipient["id"]}),
                                            );
                                        }
                                    });
                                });
                                ui.separator();
                            }
                        });
                }
                if pending && !matrix.is_empty() {
                    ui.add_space(8.);
                    ui.horizontal(|ui| {
                        ui.add_space(((ui.available_width() - 220.) / 2.).max(0.));
                        let (rect, _) = ui.allocate_exact_size(Vec2::splat(220.), Sense::hover());
                        #[cfg(test)]
                        {
                            self.zalo_qr_bounds = Some((rect, ui.clip_rect()));
                        }
                        ui.painter().rect_filled(rect, 8, Color32::WHITE);
                        let module = 220. / (matrix.len() + 8) as f32;
                        for (y, row) in matrix.iter().enumerate() {
                            for (x, bit) in row.as_str().unwrap_or_default().bytes().enumerate() {
                                if bit == b'1' {
                                    ui.painter().rect_filled(
                                        Rect::from_min_size(
                                            rect.min
                                                + Vec2::new(
                                                    (x + 4) as f32 * module,
                                                    (y + 4) as f32 * module,
                                                ),
                                            Vec2::splat(module + 0.1),
                                        ),
                                        0,
                                        Color32::BLACK,
                                    );
                                }
                            }
                        }
                    });
                } else if self.zalo_loading && self.zalo_pair.is_none() {
                    ui.add_space(100.);
                    ui.vertical_centered(|ui| {
                        ui.spinner();
                        ui.label(small("Đang tạo QR…"));
                    });
                }
                self.zalo_actions(ui, !recipients.is_empty(), pending);
                if !self.zalo_message.is_empty() {
                    ui.add_space(12.);
                    ui.vertical_centered(|ui| {
                        ui.label(small(if self.zalo_value["state"] == "expired" {
                            "QR đã hết hạn"
                        } else {
                            &self.zalo_message
                        }));
                    });
                }
            });
        ctx.move_to_top(response.response.layer_id);
        let dismiss = !self.zalo_opening && response.should_close() && !fixture;
        self.zalo_opening = false;
        if close || dismiss {
            self.zalo_open = false;
            self.zalo_generation += 1;
            self.zalo_loading = false;
        }
    }

    fn zalo_actions(&mut self, ui: &mut egui::Ui, has_recipients: bool, pending: bool) {
        let create = (!pending || self.zalo_value["state"] == "expired")
            && !(self.zalo_loading && !has_recipients && self.zalo_pair.is_none());
        let count = usize::from(has_recipients) + usize::from(create);
        if count == 0 {
            return;
        }
        ui.add_space(12.);
        ui.horizontal(|ui| {
            ui.spacing_mut().item_spacing.x = 8.;
            let width = 136.;
            let total = width * count as f32 + 8. * count.saturating_sub(1) as f32;
            ui.add_space(((ui.available_width() - total) / 2.).max(0.));
            if has_recipients
                && ui
                    .add_enabled(
                        !self.zalo_loading,
                        egui::Button::new("Gửi tin thử").min_size(Vec2::new(width, 30.)),
                    )
                    .clicked()
            {
                self.zalo_command("test", serde_json::json!({}));
            }
            if create
                && ui
                    .add_enabled(
                        !self.zalo_loading,
                        egui::Button::new(if has_recipients {
                            "Liên kết thêm"
                        } else {
                            "Tạo QR mới"
                        })
                        .min_size(Vec2::new(width, 30.)),
                    )
                    .clicked()
            {
                self.zalo_value["state"] = serde_json::Value::Null;
                self.zalo_command("pair", serde_json::json!({}));
            }
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn qr_stays_fully_visible_after_loading_at_both_window_sizes() {
        for size in [Vec2::new(1040., 650.), Vec2::new(1366., 768.)] {
            let ctx = egui::Context::default();
            let mut fonts = egui::FontDefinitions::default();
            fonts.families.insert(
                egui::FontFamily::Name("semibold".into()),
                fonts.families[&egui::FontFamily::Proportional].clone(),
            );
            ctx.set_fonts(fonts);
            let mut app = FallGuardApp::with_client(
                std::env::temp_dir().join("fg-qr-layout"),
                NativeClient::offline(),
                Preferences::default(),
                None,
                true,
            );
            app.settings_open = true;
            app.settings_tab = 3;
            app.zalo_open = true;
            app.zalo_loading = true;
            app.draft = Some(Settings::default());
            let render = |app: &mut FallGuardApp| {
                let _ = ctx.run(
                    egui::RawInput {
                        screen_rect: Some(Rect::from_min_size(egui::Pos2::ZERO, size)),
                        ..Default::default()
                    },
                    |ctx| {
                        app.settings(ctx);
                        app.zalo_dialog(ctx);
                    },
                );
            };
            for _ in 0..3 {
                render(&mut app);
            }
            app.zalo_loading = false;
            app.zalo_pair = Some(
                serde_json::json!({"qr_matrix":crate::cloud_hub::qr_matrix("https://fallguard.example/link/zalo#preview").unwrap()}),
            );
            for _ in 0..4 {
                render(&mut app);
            }
            let (qr, clip) = app.zalo_qr_bounds.expect("QR painted after loading");
            assert_eq!(qr.size(), Vec2::splat(220.));
            assert!(
                clip.contains_rect(qr),
                "QR clipped after loading at {size:?}: qr={qr:?}, clip={clip:?}"
            );
            assert!(Rect::from_min_size(egui::Pos2::ZERO, size).contains_rect(qr));
        }
    }
}
