[FallGuard](../../README.md)　/　[supabase](../README.md)　/　`migrations`

# Thời hạn phiên đăng nhập

<img src="../../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![PostgreSQL](https://img.shields.io/badge/PostgreSQL-047857?style=flat-square)

Migration thay đổi chính sách phiên từ 24 giờ sang 30 ngày. Các phiên hiện có phải đáp ứng điều kiện cập nhật của script.

```mermaid
flowchart LR
  N0["Kiểm tra phiên"] --> N1["Cập nhật thời hạn"] --> N2["Đổi chính sách RPC"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N2 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [20261122093000_persistent_access_key_sessions.sql](20261122093000_persistent_access_key_sessions.sql) | Thay đổi giá trị mặc định và hàm xác thực |
| [access-key.sql](../../database/access-key.sql) | Định nghĩa ban đầu |
| [fallguard-identity](../functions/fallguard-identity/README.md) | API quản lý phiên |

Script yêu cầu hàm fg_identity còn chứa chính sách 24 giờ. Đọc định nghĩa hàm hiện tại trước khi áp dụng lại.

| Điều kiện để cập nhật phiên cũ | Yêu cầu |
| --- | --- |
| Khóa và phiên | Chưa bị thu hồi |
| Thời hạn hiện tại | Chưa hết hạn |
| Hoạt động gần nhất | Trong 24 giờ qua |
