<div align="center">

<img src="assets/fallguard-logo.png" width="76" alt="FallGuard">

# FallGuard cho Windows

![Windows](https://img.shields.io/badge/Windows-x64-2563eb?style=flat-square)
![Rust](https://img.shields.io/badge/Rust-egui-f97316?style=flat-square&logo=rust)
![Video](https://img.shields.io/badge/Video-Media_Foundation-087e73?style=flat-square)

[**Tải bản Windows**](https://github.com/hlounhh/FallGuard/releases/latest) · [Cài đặt](../README.md#windows) · [Kết nối GPU](../README.md#gpu) · [Logo và icon](assets/)

</div>

## Bắt đầu theo dõi

| ① Chọn nguồn | ② Xem hình | ③ Bật AI |
| --- | --- | --- |
| Vào **Camera → Thêm** để quét LAN hoặc quét QR. | Chọn **Đơn** để xem một nguồn, **Lưới** để quan sát nhiều nguồn. | Kiểm tra trạng thái AI và xem sự cố tại **Thông báo**. |

> [!TIP]
> Để xem lại một tình huống, chọn **Video test → Thêm**. Với video đã xử lý, bạn có thể tua, đổi tốc độ và xem lại kết quả đã lưu.

## Hình ảnh đi đâu?

```mermaid
flowchart LR
  A[Camera LAN] --> B[Ứng dụng Windows]
  R[Bridge từ xa] --> B
  V[Video đã xử lý] --> M[Media Foundation]
  M --> B
  B <-->|Relay| G[GPU]
  B --> U[Khung hình · egui]
  B --> N[Thông báo]
  classDef focus fill:#103d3a,stroke:#5eead4,color:#fff
  classDef event fill:#50242b,stroke:#ff776d,color:#fff
  class B,U focus
  class N event
```

Ứng dụng ưu tiên khung hình mới khi hiển thị. Cài đặt chất lượng thay đổi ảnh xem trước. Luồng đưa vào AI được xử lý riêng.

## Build từ mã nguồn

Chạy từ thư mục gốc của repo sau khi [chuẩn bị Python và cấu hình đăng nhập](../README.md#windows). Rust cần `windres` với MinGW hoặc `rc.exe` với MSVC.

```powershell
cargo build --release --locked --manifest-path desktop/Cargo.toml
Copy-Item desktop/target/release/fallguard-desktop.exe FallGuard.exe
.\FallGuard.exe
```

Giữ EXE cạnh `main.py`, `cloud_relay.py`, `.env` và `.venv`. Khi mở lần thứ hai, ứng dụng đưa cửa sổ đang chạy lên trước.

<details>
<summary><strong>Chẩn đoán khi mất hình hoặc AI ngoại tuyến</strong></summary>

| Dấu hiệu | Kiểm tra trước |
| --- | --- |
| Không đăng nhập được | Kiểm tra `SUPABASE_URL` và [dịch vụ xác thực](../supabase/functions/fallguard-identity/). |
| Camera từ xa chưa có hình | Kiểm tra [Bridge](../bridge/README.md) và mật khẩu hiện tại của camera. |
| Có hình nhưng AI ngoại tuyến | Kiểm tra relay Python và [phiên GPU](../README.md#gpu). |

Chạy `.\FallGuard.exe --headless` để chỉ mở dịch vụ nền. Dùng `--telemetry <đường-dẫn-JSON>` để ghi thông tin phát hình. Thư mục đích cần tồn tại.

</details>

<details>
<summary><strong>Tìm nhanh trong mã nguồn</strong></summary>

| Tác vụ | Tệp |
| --- | --- |
| Bố cục và tương tác | [ui.rs](src/native/ui.rs) · [layout.rs](src/native/layout.rs) |
| Giải mã video và âm thanh | [media.rs](src/native/media.rs) |
| Nhận luồng camera | [streams.rs](src/streams.rs) · [bridge.rs](src/bridge.rs) |
| Gửi cảnh báo | [alerts.rs](src/cloud_hub/alerts.rs) |
| Quản lý tiến trình Python | [process_job.rs](src/process_job.rs) |

</details>
