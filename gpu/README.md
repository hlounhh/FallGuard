[FallGuard](../README.md)　/　`gpu`

# Đóng gói và kết nối GPU

<img src="../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![CUDA](https://img.shields.io/badge/CUDA-6d28d9?style=flat-square)

Bắt đầu từ bản mã đã ghim, tạo gói chạy và kết nối phiên MoLab với FallGuard.

```mermaid
flowchart LR
  N0["Mã nguồn"] --> N1["Đóng gói"] --> N2["Phiên GPU"] --> N3["Ứng dụng"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [runtime](runtime/README.md) | Worker và thuật toán phát hành |
| [runtime-files.json](runtime-files.json) | SHA256 của các tệp được ghim |
| [build_gpu_runtime.py](build_gpu_runtime.py) | Thu thập phụ thuộc và tạo gói ZIP |
| [restore_gpu_models.py](restore_gpu_models.py) | Tải và kiểm tra trọng số YOLO |
| [gpu_supervisor.py](gpu_supervisor.py) | Quản lý tiến trình GPU |
| [connect.py](../connect.py) | Nhận nội dung Pair và nối phiên |

Chạy từ thư mục gốc sau khi [chuẩn bị môi trường](../README.md#gpu). Lệnh build cập nhật BUNDLE_SHA256 trong connect.py.

```powershell
python gpu/build_gpu_runtime.py
python connect.py
```
