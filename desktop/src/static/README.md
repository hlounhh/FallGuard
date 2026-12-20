[FallGuard](../../../README.md)　/　[src](../README.md)　/　`static`

# Dashboard cục bộ

<img src="../../../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![Axum](https://img.shields.io/badge/Axum-1d4ed8?style=flat-square)

Rust nhúng các tài nguyên này vào ứng dụng khi biên dịch. Sau khi sửa HTML, CSS hoặc JavaScript, cần build lại ứng dụng để nhận thay đổi.

```mermaid
flowchart LR
  N0["Tài nguyên tĩnh"] --> N1["Build Rust"] --> N2["Axum"] --> N3["Trình duyệt"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [index.html](index.html) | Bố cục dashboard |
| [auth.html](auth.html) | Trang đăng nhập |
| [connections.js](connections.js) | Kết nối thiết bị |
| [media.js](media.js) | Điều khiển phát hình |
| [settings.js](settings.js) | Cài đặt |
| [pc-parity.css](pc-parity.css) | Căn chỉnh giao diện theo bản Windows |

[Sửa giao diện egui](../native/README.md) · [Sửa website trên Cloudflare](../../../cloud/site/README.md)
