use eframe::egui::{Rect, Vec2};
pub const GAP: f32 = 16.;
pub fn columns(count: usize) -> usize {
    if count > 4 {
        3
    } else {
        2
    }
}
pub fn single(viewport: Rect) -> Rect {
    let width = viewport.width().min(viewport.height() * 16. / 9.).max(0.);
    Rect::from_center_size(viewport.center(), Vec2::new(width, width * 9. / 16.))
}
pub fn cover_uv(image: Vec2, target: Vec2) -> Rect {
    let scale=(target.x/image.x).max(target.y/image.y);
    Rect::from_center_size(eframe::egui::pos2(0.5,0.5),target/(image*scale))
}
pub fn grid(width: f32, count: usize) -> (usize, Vec2, f32) {
    let columns = columns(count);
    let tile_width = ((width - GAP * (columns - 1) as f32) / columns as f32).max(1.);
    let size = Vec2::new(tile_width, tile_width * 9. / 16.);
    let rows = count.div_ceil(columns);
    (
        columns,
        size,
        rows as f32 * size.y + rows.saturating_sub(1) as f32 * GAP,
    )
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn camera_cover_fills_fixed_frame_without_stretching() {
        let target=Vec2::new(800.,450.);
        for image in [Vec2::new(640.,480.),Vec2::new(1920.,1080.),Vec2::new(480.,640.),Vec2::new(2560.,1080.)] {
            let uv=cover_uv(image,target);
            assert!((uv.center()-eframe::egui::pos2(0.5,0.5)).length()<0.001);
            assert!(uv.min.x>=0. && uv.min.y>=0. && uv.max.x<=1. && uv.max.y<=1.);
            let visible=image*uv.size();
            assert!((visible.x/visible.y-target.x/target.y).abs()<0.001);
        }
        let uv=cover_uv(Vec2::new(640.,480.),target);
        assert_eq!(uv.min,eframe::egui::pos2(0.,0.125));
        assert_eq!(uv.max,eframe::egui::pos2(1.,0.875));
    }
    #[test]
    fn single_is_centered_on_both_axes_and_fits() {
        for size in [Vec2::new(812., 650.), Vec2::new(440., 280.)] {
            let area = Rect::from_min_size(eframe::egui::pos2(16., 16.), size);
            let tile = single(area);
            assert_eq!(tile.center(), area.center());
            assert!(area.contains_rect(tile));
            assert!((tile.width() / tile.height() - 16. / 9.).abs() < 0.001);
        }
    }
    #[test]
    fn grid_contains_every_source_in_three_columns() {
        let (columns, tile, height) = grid(794., 8);
        assert_eq!(columns, 3);
        assert!((3. * tile.x + 2. * GAP - 794.).abs() < 0.01);
        assert!((height - (3. * tile.y + 2. * GAP)).abs() < 0.01);
        assert_eq!(self::columns(4), 2);
    }
}
