[FallGuard](../README.md)　/　`supabase`

# Tài khoản và phiên

<img src="../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![Supabase](https://img.shields.io/badge/Supabase-047857?style=flat-square)

Windows và web dùng cùng dịch vụ xác thực. Access Key được dùng để đăng nhập, còn phiên được dùng cho các yêu cầu tiếp theo.

```mermaid
flowchart LR
  N0["Windows hoặc web"] --> N1["Edge Function"] --> N2["Hàm fg_identity"] --> N3["PostgreSQL"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [functions](functions/README.md) | Cấu trúc dịch vụ xác thực |
| [fallguard-identity](functions/fallguard-identity/README.md) | Các thao tác API |
| [migrations](migrations/README.md) | Chính sách thời hạn phiên |
| [access-key.sql](../database/access-key.sql) | Cấu trúc dữ liệu gốc |

Cấu hình SUPABASE_URL của Windows phải trỏ tới dự án chứa hàm fallguard-identity.
