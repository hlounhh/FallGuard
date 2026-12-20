[FallGuard](../../README.md)　/　[cloud](../README.md)　/　`src`

# Dịch vụ web

<img src="../../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![TypeScript](https://img.shields.io/badge/TypeScript-c2410c?style=flat-square)

Worker tiếp nhận yêu cầu của trình duyệt. Mỗi nhánh dưới đây dẫn đến phần mã chịu trách nhiệm xử lý.

```mermaid
flowchart LR
  N0["Yêu cầu"] --> N1["Worker"] --> N2["Kiểm tra phiên"] --> N3["Xử lý tác vụ"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [index.ts](index.ts) | Điểm vào và điều phối yêu cầu |
| [website.ts](website.ts) | Trang web, phiên và API của dashboard |
| [camera-relay.ts](camera-relay.ts) | Kết nối người xem với nguồn hình và GPU |
| [video-alerts.ts](video-alerts.ts) | Cảnh báo từ video |
| [alert-photos.ts](alert-photos.ts) | Ảnh sự cố |
| [security.ts](security.ts) | Kiểm tra dữ liệu và bảo vệ thông tin |
| [emergency-contacts.ts](emergency-contacts.ts) | Danh bạ khẩn cấp |

**Kênh gửi** · [Zalo](zalo.ts) · [Contiguity](contiguity.ts) · [eSMS](esms.ts) · [eVoice](evoice.ts) · [Twilio](twilio.ts)
