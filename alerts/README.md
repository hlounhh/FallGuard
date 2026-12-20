[FallGuard](../README.md)　/　`alerts`

# Lưu và chuyển cảnh báo

<img src="../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![SQLite](https://img.shields.io/badge/SQLite-087e73?style=flat-square)

Khi điều tra một cảnh báo bị thiếu, hãy kiểm tra xem sự cố đã được lưu và đã vào hàng đợi hay chưa.

```mermaid
flowchart LR
  N0["Xác nhận ngã"] --> N1["Lưu sự cố"] --> N2["Hàng đợi gửi"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N2 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [incident_store.py](incident_store.py) | Lưu sự cố theo mã định danh |
| [evidence.py](evidence.py) | Ghi ảnh JPEG của sự cố |
| [outbox.py](outbox.py) | Quản lý hàng đợi thông báo |
| [health_probe.py](health_probe.py) | Đọc trạng thái giám sát |
| [backup.py](backup.py) | Sao lưu cơ sở dữ liệu sự cố |

Một mục trong hàng đợi chưa xác nhận điện thoại đã nhận tin. Xem tiếp [khâu gửi trên Windows](../desktop/src/cloud_hub/README.md).
