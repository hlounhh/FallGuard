use eframe::egui::{Align, Color32, FontId, Margin, RichText, TextEdit};

const TEXT_COLOR: Color32 = Color32::from_gray(224);

pub fn show(
    ui: &mut eframe::egui::Ui,
    edit: TextEdit<'_>,
) -> eframe::egui::text_edit::TextEditOutput {
    ui.scope(|ui| {
        ui.visuals_mut().selection.bg_fill = Color32::TRANSPARENT;
        ui.visuals_mut().selection.stroke.color = TEXT_COLOR;
        edit.show(ui)
    })
    .inner
}

pub fn singleline<'a>(value: &'a mut dyn eframe::egui::TextBuffer, hint: &'a str) -> TextEdit<'a> {
    let font = FontId::proportional(12.);
    TextEdit::singleline(value)
        .font(font.clone())
        .text_color(TEXT_COLOR)
        .hint_text(
            RichText::new(hint)
                .font(font)
                .color(Color32::from_gray(104)),
        )
        .vertical_align(Align::Center)
        .margin(Margin::symmetric(12, 0))
}

#[cfg(test)]
mod tests {
    use super::*;
    use eframe::egui::{self, Rect, Vec2};

    #[test]
    fn generated_readonly_key_can_be_copied_but_not_edited() {
        let ctx = egui::Context::default();
        crate::native::ui::FallGuardApp::configure(&ctx);
        let original = "FGK_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA";
        let mut key = original;
        for _ in 0..3 {
            let _ = ctx.run(egui::RawInput::default(), |ctx| {
                egui::CentralPanel::default().show(ctx, |ui| {
                    let mut output = show(
                        ui,
                        singleline(&mut key, "").id(egui::Id::new("readonly-key")),
                    );
                    output.response.request_focus();
                    output
                        .state
                        .cursor
                        .set_char_range(Some(egui::text::CCursorRange::two(
                            egui::text::CCursor::new(0),
                            egui::text::CCursor::new(original.len()),
                        )));
                    output.state.store(ctx, output.response.id);
                });
            });
        }
        let output = ctx.run(
            egui::RawInput {
                events: vec![egui::Event::Copy, egui::Event::Paste("overwrite".into())],
                ..Default::default()
            },
            |ctx| {
                egui::CentralPanel::default().show(ctx, |ui| {
                    show(
                        ui,
                        singleline(&mut key, "").id(egui::Id::new("readonly-key")),
                    );
                });
            },
        );
        assert_eq!(key, original);
        assert!(output.platform_output.commands.iter().any(
            |command| matches!(command,egui::OutputCommand::CopyText(value) if value==original)
        ));
    }

    #[test]
    fn selected_text_stays_centered_and_unclipped_at_windows_scales() {
        for scale in [1., 1.25, 1.5] {
            let ctx = egui::Context::default();
            crate::native::ui::FallGuardApp::configure(&ctx);
            ctx.set_pixels_per_point(scale);
            for value in [
                "WwWqWw 123",
                "Kiểm tra tiếng Việt",
                "FGK_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
            ] {
                let mut text = value.to_owned();
                for _ in 0..3 {
                    let _ = ctx.run(
                        egui::RawInput {
                            screen_rect: Some(Rect::from_min_size(
                                egui::Pos2::ZERO,
                                Vec2::new(640., 480.),
                            )),
                            ..Default::default()
                        },
                        |ctx| {
                            egui::CentralPanel::default().show(ctx, |ui| {
                                let mut output = show(
                                    ui,
                                    singleline(&mut text, "Placeholder")
                                        .id(egui::Id::new("font-regression"))
                                        .min_size(Vec2::new(300., 36.)),
                                );
                                let bounds =
                                    Rect::from_min_size(output.galley_pos, output.galley.size());
                                assert!(
                                    (bounds.center().y - output.response.rect.center().y).abs()
                                        <= 1.,
                                    "scale {scale}: {bounds:?} vs {:?}",
                                    output.response.rect
                                );
                                assert!(bounds.top() >= output.response.rect.top());
                                assert!(bounds.bottom() <= output.response.rect.bottom());
                                if output.cursor_range.is_some_and(|range| !range.is_empty()) {
                                    for row in &output.galley.rows {
                                        assert!(
                                            row.visuals
                                                .mesh
                                                .vertices
                                                .iter()
                                                .skip(row.visuals.glyph_vertex_range.end)
                                                .all(|vertex| vertex.color == Color32::TRANSPARENT),
                                            "Selection must not paint a background"
                                        );
                                    }
                                }
                                output.response.request_focus();
                                output.state.cursor.set_char_range(Some(
                                    egui::text::CCursorRange::two(
                                        egui::text::CCursor::new(0),
                                        egui::text::CCursor::new(text.chars().count()),
                                    ),
                                ));
                                output.state.store(ctx, output.response.id);
                            });
                        },
                    );
                }
                let copied = ctx.run(
                    egui::RawInput {
                        screen_rect: Some(Rect::from_min_size(
                            egui::Pos2::ZERO,
                            Vec2::new(640., 480.),
                        )),
                        events: vec![egui::Event::Copy],
                        ..Default::default()
                    },
                    |ctx| {
                        egui::CentralPanel::default().show(ctx, |ui| {
                            show(
                                ui,
                                singleline(&mut text, "Placeholder")
                                    .id(egui::Id::new("font-regression"))
                                    .min_size(Vec2::new(300., 36.)),
                            );
                        });
                    },
                );
                assert!(copied.platform_output.commands.iter().any(|command|matches!(command,egui::OutputCommand::CopyText(copied) if copied==value)));
                let _ = ctx.run(
                    egui::RawInput {
                        screen_rect: Some(Rect::from_min_size(
                            egui::Pos2::ZERO,
                            Vec2::new(640., 480.),
                        )),
                        events: vec![egui::Event::Paste("replacement".into())],
                        ..Default::default()
                    },
                    |ctx| {
                        egui::CentralPanel::default().show(ctx, |ui| {
                            show(
                                ui,
                                singleline(&mut text, "Placeholder")
                                    .id(egui::Id::new("font-regression"))
                                    .min_size(Vec2::new(300., 36.)),
                            );
                        });
                    },
                );
                assert_eq!(text, "replacement");
            }
        }
    }
}
