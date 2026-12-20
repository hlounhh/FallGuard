[FallGuard](../../../README.md)　/　[functions](../README.md)　/　`fallguard-identity`

# API đăng nhập

<img src="../../../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![Deno](https://img.shields.io/badge/Deno-047857?style=flat-square)

Gửi POST với Content-Type application/json. Hàm giới hạn phần thân yêu cầu ở 2.048 byte.

```mermaid
flowchart LR
  N0["Đọc JSON"] --> N1["Kiểm tra action"] --> N2["Gọi fg_identity"] --> N3["Trả JSON"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [index.ts](index.ts) | Kiểm tra yêu cầu, tạo khóa và phiên |
| [deno.json](deno.json) | Cấu hình chạy |
| [access-key.sql](../../../database/access-key.sql) | Các thao tác lưu trữ |

Khóa và phiên là thông tin riêng. Khi ghi nhận lỗi, chỉ lưu tên thao tác và mã phản hồi.

| `action` | Tác vụ |
| --- | --- |
| `register` | Tạo Access Key và phiên |
| `login` | Đổi Access Key hợp lệ lấy phiên |
| `session` | Kiểm tra phiên |
| `logout` | Kết thúc phiên |
| `revoke` | Thu hồi khóa |
