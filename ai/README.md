[FallGuard](../README.md)　/　`ai`

# Phân tích tư thế

<img src="../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![Python](https://img.shields.io/badge/Python-087e73?style=flat-square)

Từ một khung hình, FallGuard cần xác định đâu là người, tư thế thay đổi ra sao và khi nào đủ căn cứ để cảnh báo.

```mermaid
flowchart LR
  N0["Khung hình"] --> P["YOLO26x-pose · 17 điểm"]
  N0 --> D["YOLO26m · Hộp người"]
  P --> M["Ghép theo IoU"]
  D --> M
  M --> N3["Theo dõi tư thế"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [pose_input.py](pose_input.py) | Chuẩn bị ảnh cho mô hình |
| [person_verifier.py](person_verifier.py) | Ghép hộp tư thế với hộp người theo độ chồng lấp |
| [pose_recovery.py](pose_recovery.py) | Tìm lại tư thế khi mất dấu |
| [pose_overlay.py](pose_overlay.py) | Vẽ khung và các điểm khớp |
| [video_jobs.py](video_jobs.py) | Phân tích video đã tải lên |

Khi sửa thuật toán đang chạy trên máy chủ, xem [bản GPU](../gpu/runtime/ai/README.md). Một số file cùng tên ở hai nơi có nội dung khác nhau.
