[FallGuard](../../../README.md)　/　[src](../README.md)　/　`imou`

# Đọc nhãn Imou

<img src="../../../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![Rust](https://img.shields.io/badge/Rust-1d4ed8?style=flat-square)

Ứng dụng lấy số sê-ri từ nhãn thiết bị. Mật khẩu camera được xử lý ở bước kết nối.

```mermaid
flowchart LR
  N0["Ảnh nhãn"] --> N1["Giải mã QR"] --> N2["Số sê-ri"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N2 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [routes.rs](routes.rs) | Nhận ảnh qua POST /api/cameras/qr/decode với giới hạn 8 MiB |
| [qr.rs](qr.rs) | Đọc và phân tích dữ liệu QR |
| [scanner.rs](../native/scanner.rs) | Quét từ giao diện Windows |
| [bridge.rs](../bridge.rs) | Kết nối từ xa |

Nếu mã không đọc được, kiểm tra ảnh có đủ bốn góc. Nếu đã hiện số sê-ri, chuyển sang [kiểm tra kết nối](../../../bridge/README.md).
