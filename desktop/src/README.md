[FallGuard](../../README.md)　/　[desktop](../README.md)　/　`src`

# Bên trong ứng dụng Windows

<img src="../../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![Rust](https://img.shields.io/badge/Rust-1d4ed8?style=flat-square)

Một tiến trình chạy giao diện egui và dịch vụ Axum cục bộ. Chọn đúng phần trước khi sửa giao diện.

```mermaid
flowchart LR
  N0["FallGuard.exe"] --> W["Cửa sổ egui"]
  N0 --> A["Axum"]
  W <--> A
  A <--> N3["Luồng camera"]
  A --> H["Dashboard cục bộ"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [main.rs](main.rs) | Khởi tạo ứng dụng, định tuyến và lưu cấu hình |
| [native](native/README.md) | Cửa sổ Windows bằng egui |
| [static](static/README.md) | Dashboard trình duyệt do Axum phục vụ |
| [imou](imou/README.md) | Đọc nhãn QR |
| [bridge.rs](bridge.rs) | Kết nối camera từ xa |
| [streams.rs](streams.rs) | Điều phối luồng hình |
| [cloud_hub](cloud_hub/README.md) | Gửi cảnh báo |

Website công khai có [mã giao diện riêng](../../cloud/site/README.md).
