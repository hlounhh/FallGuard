[FallGuard](../../../../README.md)　/　[native](../README.md)　/　`ui`

# Hộp thoại và cài đặt

<img src="../../../../desktop/assets/fallguard-logo.png" width="52" align="right" alt="FallGuard">

![egui](https://img.shields.io/badge/egui-1d4ed8?style=flat-square)

Các biểu mẫu mở từ dashboard dùng chung trạng thái FallGuardApp.

```mermaid
flowchart LR
  N0["Dashboard"] --> N1["Hộp thoại"] --> N2["Thao tác người dùng"]
  style N0 fill:#14243a,color:#fff,stroke:#60a5fa
  style N2 fill:#103d3a,color:#fff,stroke:#5eead4
```

| Mở tệp | Nội dung |
| --- | --- |
| [forms.rs](forms.rs) | Trường nhập, danh sách camera và thẻ cài đặt |
| [linking.rs](linking.rs) | Hiển thị liên kết tài khoản và mã QR |
| [ui.rs](../ui.rs) | Điểm mở hộp thoại trên dashboard |
| [inputs.rs](../inputs.rs) | Điều khiển nhập liệu |

Để sửa chức năng quét nhãn camera, mở [scanner.rs](../scanner.rs). Mã QR liên kết tài khoản được xử lý riêng.
