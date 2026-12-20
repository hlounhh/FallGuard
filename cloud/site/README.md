[FallGuard](../../README.md)　/　[cloud](../README.md)　/　`site`

# Giao diện web

<img src="static/icon-192.png" width="52" align="right" alt="FallGuard">

![HTML](https://img.shields.io/badge/HTML-c2410c?style=flat-square)

Đây là phần người dùng thấy khi mở FallGuard trên trình duyệt. Vite lấy tài nguyên công khai từ thư mục này.

```mermaid
flowchart LR
  N0["Đăng nhập"] --> N1["Dashboard"] --> N2["Chọn camera"] --> N3["Xem trực tiếp"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [auth.html](auth.html) | Màn hình đăng nhập |
| [index.html](index.html) | Bố cục dashboard và các hộp thoại |
| [static](static/README.md) | JavaScript, CSS và hình ảnh |
| [mobile.css](static/mobile.css) | Điều chỉnh bố cục điện thoại |
| [site.webmanifest](site.webmanifest) | Tên và biểu tượng khi thêm lối tắt |

Để xem giao diện có xác thực, chạy `npm run dev` từ [cloud](../README.md) với cấu hình dịch vụ phù hợp.
