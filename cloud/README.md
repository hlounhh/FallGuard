[FallGuard](../README.md)　/　`cloud`

# FallGuard trên web

<img src="../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![Cloudflare](https://img.shields.io/badge/Cloudflare-c2410c?style=flat-square)

Muốn đổi giao diện? Mở [site/index.html](site/index.html). Muốn đổi cách máy chủ xử lý yêu cầu? Bắt đầu từ [src/index.ts](src/index.ts).

```mermaid
flowchart LR
  N0["Trình duyệt"] <-->|HTTPS| N1["Worker"]
  N1 <--> D["D1 · Cài đặt và sự cố"]
  N1 <--> S["Supabase · Phiên"]
  N0 <-->|WebSocket| R["Camera Relay"]
  R <--> N3["GPU"]
  R <--> B["Bridge"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [site](site/README.md) | Trang đăng nhập, dashboard và giao diện di động |
| [src](src/README.md) | API, phiên truy cập, luồng hình và cảnh báo |
| [migrations](migrations/README.md) | Lịch sử thay đổi dữ liệu D1 |
| [web_gpu_agent.py](web_gpu_agent.py) | Tác nhân GPU của bản web |
| [cloudflare.config.ts](cloudflare.config.ts) | Cấu hình Worker, tài nguyên và dịch vụ liên kết |
| [package.json](package.json) | Phiên bản Node.js và các lệnh npm |

Chạy các lệnh dưới đây trong thư mục cloud sau khi cấu hình dịch vụ theo [.dev.vars.example](.dev.vars.example).

```powershell
npm ci
npm run dev
```

[Build và cấu hình dịch vụ](../README.md#source)
