[FallGuard](../../README.md)　/　[gpu](../README.md)　/　`runtime`

# Mã chạy trên máy chủ GPU

<img src="../../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![Python](https://img.shields.io/badge/Python-6d28d9?style=flat-square)

CameraWorker nhận luồng của từng camera, gọi mô hình và chuyển kết quả về ứng dụng. Việc xử lý video tải lên dùng chung một số mô-đun AI.

```mermaid
flowchart LR
  N0["Nhận hình"] --> N1["YOLO26"] --> N2["Xác nhận tư thế"] --> N3["Trả kết quả"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [gpu_worker.py](gpu_worker.py) | Vòng xử lý của CameraWorker |
| [ai](ai/README.md) | Quy tắc ngã và cấu hình phát hành |
| [person_verifier.py](../../ai/person_verifier.py) | Đối chiếu vùng người |
| [video_jobs.py](../../ai/video_jobs.py) | Xử lý video tải lên |
| [runtime-files.json](../runtime-files.json) | Danh sách tệp ghi đè |

Khi đóng gói, các đường dẫn có trong manifest lấy mã ở đây. Các mô-đun AI còn lại được lấy từ [ai ở gốc repo](../../ai/README.md).
