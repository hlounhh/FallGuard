[FallGuard](../../../README.md)　/　[src](../README.md)　/　`cloud_hub`

# Chuyển cảnh báo từ Windows

<img src="../../../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![Rust](https://img.shields.io/badge/Rust-1d4ed8?style=flat-square)

Mở alerts.rs để lần theo đường đi của một sự cố từ ứng dụng đến dịch vụ gửi tin.

```mermaid
flowchart LR
  N0["Sự cố"] --> N1["Đọc ảnh"] --> N2["Chọn kênh"] --> N3["Gửi yêu cầu"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [cloud_hub.rs](../cloud_hub.rs) | Đọc cấu hình và tạo máy khách HTTP |
| [alerts.rs](alerts.rs) | Gửi ảnh, tin nhắn và yêu cầu cuộc gọi |
| [src](../../../cloud/src/README.md) | Các dịch vụ phía Worker |

Trong `send_job`, nếu yêu cầu gửi ảnh bị từ chối, ứng dụng thử gửi phần chữ. Trạng thái `sent_without_photo` cho biết lần gửi chữ được chấp nhận.
