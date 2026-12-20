[FallGuard](../../README.md)　/　[supabase](../README.md)　/　`functions`

# Edge Functions

<img src="../../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![Deno](https://img.shields.io/badge/Deno-047857?style=flat-square)

Thư mục này có một dịch vụ dùng chung cho đăng ký, đăng nhập và quản lý phiên.

```mermaid
flowchart LR
  N0["Yêu cầu JSON"] --> N1["fallguard-identity"] --> N2["RPC"] --> N3["Phản hồi"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [fallguard-identity](fallguard-identity/README.md) | Tra cứu thao tác hỗ trợ |
| [index.ts](fallguard-identity/index.ts) | Xử lý yêu cầu và gọi RPC |
| [deno.json](fallguard-identity/deno.json) | Cấu hình Deno |
| [access-key.sql](../../database/access-key.sql) | Định nghĩa hàm PostgreSQL |

Đường dẫn gọi từ ứng dụng là `/functions/v1/fallguard-identity`.
