[FallGuard](../README.md)　/　`camera`

# Nguồn hình

<img src="../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![RTSP](https://img.shields.io/badge/RTSP-087e73?style=flat-square)

Muốn tìm nguyên nhân có camera trong danh sách nhưng chưa lên hình, bắt đầu từ đúng loại nguồn.

```mermaid
flowchart LR
  N0["Tìm thiết bị"] --> N1["Xác minh RTSP"] --> N2["Đọc khung hình"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N2 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [discovery.py](discovery.py) | Tìm thiết bị qua ONVIF và kiểm tra địa chỉ RTSP |
| [auto_camera.py](auto_camera.py) | Chọn nguồn camera tự động |
| [rtsp_reader.py](rtsp_reader.py) | Nhận khung hình trực tiếp |
| [video_reader.py](video_reader.py) | Đọc video từ tệp |
| [gpu_snapshot.py](gpu_snapshot.py) | Yêu cầu ảnh từ GPU |
| [native_tunnel.py](native_tunnel.py) | Nối relay cục bộ với Bridge |

Với camera ngoài mạng LAN, xem [các bước chẩn đoán Bridge](../bridge/README.md).
