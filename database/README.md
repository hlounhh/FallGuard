[FallGuard](../README.md)　/　`database`

# Cấu trúc tài khoản

<img src="../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![PostgreSQL](https://img.shields.io/badge/PostgreSQL-087e73?style=flat-square)

Dữ liệu định danh được đặt trong schema fg_private. Ứng dụng gọi dịch vụ xác thực để làm việc với khóa và phiên.

```mermaid
flowchart LR
  N0["Tài khoản"] --> N1["Access Key"] --> N2["Phiên đăng nhập"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N2 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [access-key.sql](access-key.sql) | Tạo bảng tài khoản, khóa, phiên, giới hạn yêu cầu và hàm fg_identity |
| [close-legacy-public-access.sql](close-legacy-public-access.sql) | Thu hồi quyền và gỡ chính sách cũ trên các bảng có sẵn |
| [migrations](../supabase/migrations/README.md) | Thay đổi thời hạn phiên |

Kiểm tra các bảng và hàm hiện có trước khi áp dụng script thu hồi quyền. Phần web dùng [D1](../cloud/migrations/README.md) cho dữ liệu riêng.
