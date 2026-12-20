[FallGuard](../../../README.md)　/　[src](../README.md)　/　`native`

# Cửa sổ Windows

<img src="../../../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![egui](https://img.shields.io/badge/egui-1d4ed8?style=flat-square)

Để thay bố cục chính, bắt đầu ở ui.rs. Các hộp thoại và thao tác liên kết tài khoản nằm trong thư mục ui.

```mermaid
flowchart LR
  N0["Thao tác"] --> N1["Giao diện egui"] --> N2["Client"] --> N3["Dịch vụ cục bộ"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N3 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [mod.rs](mod.rs) | Mở cửa sổ và quản lý vòng đời ứng dụng |
| [ui.rs](ui.rs) | Vẽ dashboard và xử lý thao tác |
| [ui](ui/README.md) | Biểu mẫu và liên kết |
| [client.rs](client.rs) | Trao đổi với máy chủ cục bộ |
| [media.rs](media.rs) | Giải mã video bằng Media Foundation |
| [preferences.rs](preferences.rs) | Tùy chọn đã lưu |
| [auth_shell.rs](auth_shell.rs) | Giao diện đăng nhập |

[Kho biểu tượng](../../assets/README.md) · [Cách build Windows](../../README.md)
