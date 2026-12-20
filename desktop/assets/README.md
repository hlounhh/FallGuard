<div align="center">

<img src="fallguard-banner.svg" alt="FallGuard — từ tư thế đứng đến cảnh báo ngã" width="100%">

# Logo và biểu tượng

[Ứng dụng Windows](../README.md) · [SVG gốc](fallguard-mark.svg) · [Công cụ xuất icon](../tools/generate_icons.py)

</div>

## Chọn đúng phiên bản

| Windows | Lối tắt web | Màn hình chính iOS |
| :---: | :---: | :---: |
| <img src="fallguard-logo.png" width="88" alt="Logo FallGuard"> | <img src="icon-192.png" width="64" alt="Icon web"> | <img src="apple-touch-icon.png" width="56" alt="Icon iOS"> |
| [PNG · 512 px](fallguard-logo.png) | [PNG · 192 px](icon-192.png) | [PNG · 180 px](apple-touch-icon.png) |

**Trên nền tối**, dùng [hình khiên trắng](fallguard-mark.svg) có nền trong suốt. **Trên nền sáng**, dùng [logo nền đen bo góc](fallguard-logo.svg) để giữ độ tương phản.

## Khi thay logo

```mermaid
flowchart LR
  A[fallguard-mark.svg] --> B[generate_icons.py]
  B --> C[PNG · 128 / 180 / 192 / 512]
  B --> D[SVG nền đen]
  B --> E[ICO · 9 kích thước]
  E --> F[FallGuard.exe]
  style A fill:#103d3a,stroke:#5eead4,color:#fff
  style F fill:#172554,stroke:#60a5fa,color:#fff
```

Sửa [fallguard-mark.svg](fallguard-mark.svg) rồi chạy từ thư mục gốc của repo.

```powershell
python -m pip install Pillow resvg-py
python desktop/tools/generate_icons.py
cargo build --release --locked --manifest-path desktop/Cargo.toml
```

> [!NOTE]
> Script xuất vào `desktop/assets/`. Nếu đổi nhận diện, cập nhật riêng [banner](fallguard-banner.svg) và [tài nguyên web](../../cloud/site/static/). Các icon đã có sẵn cho lần build thông thường.

<details>
<summary><strong>Chi tiết tài nguyên Windows và web</strong></summary>

- [fallguard-mark.png](fallguard-mark.png) là biểu tượng 128 px cho thanh tiêu đề.
- [fallguard.ico](fallguard.ico) chứa các cỡ 16, 20, 24, 32, 40, 48, 64, 128 và 256 px. [fallguard.rc](fallguard.rc) và [build.rs](../build.rs) nhúng icon vào EXE.
- [site.webmanifest](site.webmanifest) khai báo tên ứng dụng, màu nền và icon.
- [Nguồn icon tích hợp](integrations/SOURCES.md) và [giấy phép](integrations/BOOTSTRAP-LICENSE.txt).

</details>
