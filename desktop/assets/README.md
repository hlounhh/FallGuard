# FallGuard identity

Logo khiên và camera được dựng lại bằng đường vector từ ảnh tham chiếu của chủ dự án. Các khoảng trống trong camera và khiên là trong suốt, không dùng hình bitmap nhúng trong SVG.

- `fallguard-mark.svg`: bản vector trắng nền trong suốt, dùng trên nền tối và header web.
- `fallguard-logo.svg`: bản vector có nền đen bo góc, dùng làm favicon SVG.
- `fallguard-mark.png`: bản trong suốt 128 px dùng cho header Rust.
- `fallguard-logo.png`: bản 512 px dùng làm window icon, icon web 512 và logo có thể tải lên console tích hợp.
- `fallguard.ico`: 16, 20, 24, 32, 40, 48, 64, 128, 256 px, được nhúng vào executable bằng `fallguard.rc` và `build.rs`.
- `icon-192.png`, `apple-touch-icon.png`: icon web 192 px và lối tắt iOS 180 px.
- `site.webmanifest`: tên, màu nền và icon cho lối tắt web.

Nguồn chính là `fallguard-mark.svg`. Khi thay logo, chạy:

```powershell
python -m pip install Pillow resvg-py
python desktop/tools/generate_icons.py
cargo build --release --manifest-path desktop/Cargo.toml
```

Các file export được lưu sẵn, nên build Rust thông thường không cần Python hay bộ chuyển SVG. Windows GNU cần `windres` trong PATH; MSVC cần `rc.exe` hoặc biến `RC` trỏ tới resource compiler. Icon window và tài nguyên executable dùng chung thiết kế.
