use eframe::egui::{
    self, Align2, Color32, FontId, Frame, Margin, Rect, RichText, Sense, Stroke, Vec2,
};

#[derive(Default)]
pub struct Actions {
    pub logout: bool,
    pub revoke: bool,
    pub close: bool,
}

fn action(ui: &mut egui::Ui, label: &str, danger: bool, enabled: bool) -> bool {
    let response = ui.add_enabled(
        enabled,
        egui::Button::new("")
            .frame(false)
            .min_size(Vec2::new(232., 38.)),
    );
    response.widget_info(|| egui::WidgetInfo::labeled(egui::WidgetType::Button, enabled, label));
    let rect = response.rect;
    if response.hovered() || response.has_focus() {
        ui.painter()
            .rect_filled(rect, 8., Color32::from_white_alpha(9));
    }
    let color = if danger {
        Color32::from_rgb(232, 130, 130)
    } else {
        Color32::from_gray(240)
    };
    let color = if enabled {
        color
    } else {
        color.gamma_multiply(0.4)
    };
    let c = rect.left_center() + Vec2::new(17., 0.);
    let stroke = Stroke::new(1.2_f32, color);
    if danger {
        ui.painter().circle_stroke(c, 6., stroke);
        ui.painter()
            .line_segment([c + Vec2::new(-4., 4.), c + Vec2::new(4., -4.)], stroke);
    } else {
        ui.painter().add(egui::Shape::line(
            vec![
                c + Vec2::new(-1., -6.),
                c + Vec2::new(-6., -6.),
                c + Vec2::new(-6., 6.),
                c + Vec2::new(-1., 6.),
            ],
            stroke,
        ));
        ui.painter()
            .line_segment([c + Vec2::new(-1., 0.), c + Vec2::new(7., 0.)], stroke);
        ui.painter().add(egui::Shape::line(
            vec![
                c + Vec2::new(3., -4.),
                c + Vec2::new(7., 0.),
                c + Vec2::new(3., 4.),
            ],
            stroke,
        ));
    }
    ui.painter().text(
        rect.left_center() + Vec2::new(36., 0.),
        Align2::LEFT_CENTER,
        label,
        FontId::proportional(12.),
        color,
    );
    response
        .on_hover_cursor(egui::CursorIcon::PointingHand)
        .clicked()
}

pub fn show(
    ctx: &egui::Context,
    anchor: Rect,
    hint: &str,
    busy: bool,
    confirm: &mut bool,
    message: &str,
) -> Actions {
    let mut actions = Actions::default();
    let bounds = ctx.content_rect();
    let width = 260.;
    let pos = egui::pos2(
        (anchor.right() - width).clamp(bounds.left() + 12., bounds.right() - width - 12.),
        anchor.bottom() + 9.,
    );
    let popup = egui::Area::new(egui::Id::new("identity-menu"))
        .fixed_pos(pos)
        .order(egui::Order::Foreground)
        .movable(false)
        .show(ctx, |ui| {
            Frame::new()
                .fill(Color32::from_rgba_unmultiplied(8, 8, 8, 250))
                .stroke(Stroke::new(1.0_f32, Color32::from_white_alpha(23)))
                .corner_radius(14)
                .inner_margin(Margin::same(13))
                .shadow(egui::epaint::Shadow {
                    offset: [0, 8],
                    blur: 24,
                    spread: 0,
                    color: Color32::from_black_alpha(170),
                })
                .show(ui, |ui| {
                    ui.set_width(232.);
                    ui.spacing_mut().item_spacing = Vec2::new(8., 4.);
                    ui.horizontal(|ui| {
                        let (badge, _) = ui.allocate_exact_size(Vec2::splat(34.), Sense::hover());
                        ui.painter().circle_stroke(
                            badge.center(),
                            16.,
                            Stroke::new(1.0_f32, Color32::from_white_alpha(28)),
                        );
                        ui.painter().circle_stroke(
                            badge.center() - Vec2::new(0., 4.),
                            4.,
                            Stroke::new(1.2_f32, Color32::from_gray(230)),
                        );
                        ui.painter().add(egui::Shape::line(
                            vec![
                                badge.center() + Vec2::new(-7., 8.),
                                badge.center() + Vec2::new(-5., 3.),
                                badge.center() + Vec2::new(5., 3.),
                                badge.center() + Vec2::new(7., 8.),
                            ],
                            Stroke::new(1.2_f32, Color32::from_gray(230)),
                        ));
                        ui.vertical(|ui| {
                            ui.label(RichText::new("Tài khoản").size(13.).strong());
                            ui.label(RichText::new(hint).size(11.).color(Color32::from_gray(138)));
                        });
                    });
                    ui.add_space(9.);
                    ui.separator();
                    ui.add_space(5.);
                    actions.logout = action(ui, "Đăng xuất", false, !busy);
                    if action(ui, "Thu hồi Access Key", true, !busy) {
                        *confirm = true;
                    }
                    if *confirm {
                        ui.add_space(8.);
                        ui.separator();
                        ui.add_space(8.);
                        ui.add(
                            egui::Label::new(
                                RichText::new(
                                    "Key sẽ không dùng được nữa và mọi phiên sẽ đăng xuất.",
                                )
                                .size(11.)
                                .color(Color32::from_gray(156)),
                            )
                            .wrap(),
                        );
                        ui.add_space(8.);
                        ui.horizontal(|ui| {
                            if ui
                                .add_sized(
                                    [112., 30.],
                                    egui::Button::new("Hủy")
                                        .fill(Color32::from_gray(12))
                                        .stroke(Stroke::new(
                                            1.0_f32,
                                            Color32::from_white_alpha(24),
                                        )),
                                )
                                .clicked()
                            {
                                *confirm = false;
                            }
                            actions.revoke = ui
                                .add_enabled(
                                    !busy,
                                    egui::Button::new("Thu hồi")
                                        .min_size(Vec2::new(112., 30.))
                                        .fill(Color32::from_rgb(55, 15, 15))
                                        .stroke(Stroke::new(
                                            1.0_f32,
                                            Color32::from_rgb(120, 50, 50),
                                        )),
                                )
                                .clicked();
                        });
                    }
                    if !message.is_empty() {
                        ui.add_space(8.);
                        ui.vertical_centered(|ui| {
                            ui.add(
                                egui::Label::new(
                                    RichText::new(message)
                                        .size(11.)
                                        .color(Color32::from_rgb(190, 165, 135)),
                                )
                                .wrap(),
                            );
                        });
                    }
                });
        });
    if ctx.input(|i| i.key_pressed(egui::Key::Escape)) {
        actions.close = true;
    }
    if ctx.input(|i| i.pointer.any_click())
        && ctx
            .input(|i| i.pointer.interact_pos())
            .is_some_and(|p| !popup.response.rect.contains(p) && !anchor.contains(p))
    {
        actions.close = true;
    }
    ctx.move_to_top(popup.response.layer_id);
    actions
}

#[cfg(test)]
mod tests {
    use super::*;
    fn draw(
        ctx: &egui::Context,
        confirm: &mut bool,
        events: Vec<egui::Event>,
    ) -> (Actions, Vec<(String, egui::Pos2)>) {
        let mut actions = Actions::default();
        let output = ctx.run(
            egui::RawInput {
                screen_rect: Some(Rect::from_min_size(
                    egui::Pos2::ZERO,
                    Vec2::new(1040., 650.),
                )),
                events,
                ..Default::default()
            },
            |ctx| {
                actions = show(
                    ctx,
                    Rect::from_min_size(egui::pos2(860., 16.), Vec2::new(90., 25.)),
                    "FGK_…fixture",
                    false,
                    confirm,
                    "",
                );
            },
        );
        let labels = output
            .shapes
            .into_iter()
            .filter_map(|shape| {
                if let egui::Shape::Text(t) = shape.shape {
                    Some((t.galley.job.text.clone(), t.pos + t.galley.size() / 2.))
                } else {
                    None
                }
            })
            .collect();
        (actions, labels)
    }
    fn click(
        ctx: &egui::Context,
        confirm: &mut bool,
        pos: egui::Pos2,
    ) -> (Actions, Vec<(String, egui::Pos2)>) {
        let _ = draw(
            ctx,
            confirm,
            vec![
                egui::Event::PointerMoved(pos),
                egui::Event::PointerButton {
                    pos,
                    button: egui::PointerButton::Primary,
                    pressed: true,
                    modifiers: egui::Modifiers::NONE,
                },
            ],
        );
        draw(
            ctx,
            confirm,
            vec![egui::Event::PointerButton {
                pos,
                button: egui::PointerButton::Primary,
                pressed: false,
                modifiers: egui::Modifiers::NONE,
            }],
        )
    }
    #[test]
    fn popover_aligns_with_trigger_and_requires_revoke_confirmation() {
        let ctx = egui::Context::default();
        crate::native::ui::FallGuardApp::configure(&ctx);
        let mut confirm = false;
        let mut labels = Vec::new();
        for _ in 0..3 {
            labels = draw(&ctx, &mut confirm, vec![]).1;
        }
        let rect = ctx
            .memory(|m| m.area_rect(egui::Id::new("identity-menu")))
            .unwrap();
        assert!((rect.right() - 950.).abs() < 1.);
        assert!(rect.width() <= 262.);
        assert!(rect.bottom() < 650.);
        let revoke = labels
            .iter()
            .find(|(s, _)| s == "Thu hồi Access Key")
            .unwrap()
            .1;
        let (action, labels) = click(&ctx, &mut confirm, revoke);
        assert!(confirm);
        assert!(!action.revoke);
        let cancel = labels.iter().find(|(s, _)| s == "Hủy").unwrap().1;
        let (action, _) = click(&ctx, &mut confirm, cancel);
        assert!(!confirm);
        assert!(!action.revoke);
        let (_, labels) = click(&ctx, &mut confirm, revoke);
        let approve = labels.iter().find(|(s, _)| s == "Thu hồi").unwrap().1;
        assert!(click(&ctx, &mut confirm, approve).0.revoke);
        assert!(click(&ctx, &mut confirm, egui::pos2(10., 600.)).0.close);
    }
}
