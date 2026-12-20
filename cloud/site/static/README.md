[FallGuard](../../../README.md)　/　[site](../README.md)　/　`static`

# Điều khiển dashboard

<img src="icon-192.png" width="52" align="right" alt="FallGuard">

![JavaScript](https://img.shields.io/badge/JavaScript-c2410c?style=flat-square)

Chọn tệp theo thao tác đang gặp vấn đề. Thứ tự tải script nằm cuối [index.html](../index.html).

```mermaid
flowchart LR
  N0["Đọc QR"] --> N1["Đăng ký camera"] --> N2["Nhận hình"] --> N3["Vẽ kết quả AI"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [connections.js](connections.js) | Quét QR và đăng ký camera |
| [media.js](media.js) | Nhận hình, phát video và vẽ lớp phủ |
| [videos.js](videos.js) | Quản lý danh sách video |
| [video-ai.js](video-ai.js) | Phân tích video |
| [settings.js](settings.js) | Cài đặt tài khoản và AI |
| [style.css](style.css) | Màu, khoảng cách và bố cục |
| [mobile.css](mobile.css) | Bố cục trên điện thoại |

[Biểu tượng tích hợp](integrations/README.md) · [Thư viện quét QR](vendor/README.md)
