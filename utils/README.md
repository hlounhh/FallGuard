[FallGuard](../README.md)　/　`utils`

# Video và dữ liệu cục bộ

<img src="../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![Python](https://img.shields.io/badge/Python-087e73?style=flat-square)

Khi video tải lên bị xử lý lại, bắt đầu từ mã băm nguồn và bản ghi trong thư viện video.

```mermaid
flowchart LR
  N0["Tải video"] --> S["Tra mã băm"]
  S -->|Đã có kết quả| N3["Phát lại"]
  S -->|Chưa có| G["Phân tích trên GPU"]
  G --> L["Lưu kết quả"]
  L --> N3
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [video_routes.py](video_routes.py) | Các thao tác qua API |
| [video_library.py](video_library.py) | Quản lý video và tìm kết quả có thể dùng lại |
| [event_recorder.py](event_recorder.py) | Ghi dữ liệu sự cố |
| [ai_settings_store.py](ai_settings_store.py) | Đọc và lưu cài đặt AI |
| [metrics.py](metrics.py) | Thu thập chỉ số xử lý |
| [preview.py](preview.py) | Tạo ảnh xem trước |

Để lần tiếp phần phân tích, mở [video_jobs.py](../ai/video_jobs.py).
