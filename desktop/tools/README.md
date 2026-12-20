[FallGuard](../../README.md)　/　[desktop](../README.md)　/　`tools`

# Xuất bộ icon

<img src="../assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![Python](https://img.shields.io/badge/Python-1d4ed8?style=flat-square)

Một tệp SVG gốc tạo ra các biến thể dùng cho tiêu đề, cửa sổ và biểu tượng EXE.

```mermaid
flowchart LR
  N0["SVG gốc"] --> N1["Pillow và resvg"] --> N2["PNG và ICO"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N2 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [fallguard-mark.svg](../assets/fallguard-mark.svg) | Hình khiên gốc |
| [generate_icons.py](generate_icons.py) | Tạo các kích thước và nền |
| [assets](../assets/README.md) | Xem trước các bản xuất |
| [build.rs](../build.rs) | Nhúng icon vào EXE |

Chạy từ thư mục gốc. Script ghi lại các bản xuất trong desktop/assets.

```powershell
python -m pip install Pillow resvg-py
python desktop/tools/generate_icons.py
```
