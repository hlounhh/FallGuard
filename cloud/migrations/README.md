[FallGuard](../../README.md)　/　[cloud](../README.md)　/　`migrations`

# Lịch sử dữ liệu web

<img src="../../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![D1](https://img.shields.io/badge/D1-c2410c?style=flat-square)

Mỗi số đầu tên file xác định vị trí của thay đổi trong chuỗi migration D1.

```mermaid
flowchart LR
  N0["Tích hợp"] --> N1["Tài khoản"] --> N2["Camera dùng chung"] --> N3["Kênh cảnh báo"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [0001_integrations.sql](0001_integrations.sql) | Cấu hình tích hợp ban đầu |
| [0003_accounts.sql](0003_accounts.sql) | Tách dữ liệu theo tài khoản |
| [0006_web_settings.sql](0006_web_settings.sql) | Cài đặt và sự cố trên web |
| [0009_shared_cameras.sql](0009_shared_cameras.sql) | Chia sẻ camera |
| [0010_shared_incidents.sql](0010_shared_incidents.sql) | Chia sẻ sự cố |
| [0012_sms_provider.sql](0012_sms_provider.sql) | Chọn nhà cung cấp SMS |
| [0013_esms_voice.sql](0013_esms_voice.sql) | Cấu hình eSMS Voice |

Bảng trên chỉ đánh dấu các mốc chính. Khi triển khai, đối chiếu toàn bộ các file theo thứ tự số. Dữ liệu đăng nhập nằm ở [Supabase](../../supabase/README.md).
