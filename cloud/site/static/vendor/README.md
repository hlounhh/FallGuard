[FallGuard](../../../../README.md)　/　[static](../README.md)　/　`vendor`

# Đọc mã QR trên web

<img src="../../../../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![JavaScript](https://img.shields.io/badge/JavaScript-c2410c?style=flat-square)

Trình duyệt dùng jsQR để đọc mã từ ảnh nhãn thiết bị hoặc khung hình camera.

```mermaid
flowchart LR
  N0["Ảnh đầu vào"] --> N1["jsQR"] --> N2["Nội dung QR"] --> N3["Số sê-ri"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [jsQR.js](jsQR.js) | Thư viện giải mã QR |
| [LICENSE](LICENSE) | Giấy phép Apache 2.0 |
| [connections.js](../connections.js) | Hàm scanFrame đọc ảnh và qrSerial lấy số sê-ri |

Nếu quét được mã nhưng không kết nối được, xem bước đăng ký trong [connections.js](../connections.js). Đọc được số sê-ri chưa xác minh mật khẩu camera.
