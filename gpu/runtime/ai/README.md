[FallGuard](../../../README.md)　/　[runtime](../README.md)　/　`ai`

# Quyết định cảnh báo

<img src="../../../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![Python](https://img.shields.io/badge/Python-6d28d9?style=flat-square)

Một khung người nằm ngang có thể xuất hiện khi nghỉ hoặc ngã. Thuật toán theo dõi thêm hướng thân, chân, mốc sàn và thời gian duy trì.

```mermaid
flowchart LR
  N0["Điểm khớp"] --> P["Xét tư thế"]
  P -->|Nghi ngờ| V["Xác nhận theo thời gian"]
  P -->|Bật báo khi nằm| A["Cảnh báo"]
  V -->|Đủ điều kiện| A
  A -->|Ngồi hoặc đứng dậy| N3["Hồi phục"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [instant_fall.py](instant_fall.py) | Xét tư thế, chân chồng lên nhau, ngồi dậy và đứng dậy |
| [floor_context.py](floor_context.py) | Ước lượng vị trí sàn |
| [fall_confirmation.py](fall_confirmation.py) | Theo dõi thời gian xác nhận |
| [runtime_settings.py](runtime_settings.py) | Đọc cài đặt AI |
| [rtsp_ingest.py](rtsp_ingest.py) | Nhận luồng RTSP |
| [preview_quality.py](preview_quality.py) | Giới hạn chất lượng ảnh xem trước |

Các mức dưới đây là cấu hình ảnh xem trước. Tốc độ hiển thị thực tế còn phụ thuộc camera, mạng và máy nhận.

| Mức | Chiều rộng tối đa | Ngân sách JPEG |
| --- | ---: | ---: |
| Yếu | 480 px | 16 KiB |
| Bình thường | 640 px | 24 KiB |
| Cao | 960 px | 36 KiB |
