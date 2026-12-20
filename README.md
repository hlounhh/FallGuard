<div align="center">

<img src="desktop/assets/fallguard-banner.svg" width="100%" alt="FallGuard — Phát hiện té ngã qua camera gia đình">

[![Windows x64](https://img.shields.io/badge/T%E1%BA%A3i_Windows-x64-047857?style=for-the-badge&logo=github)](https://github.com/hlounhh/FallGuard/releases/latest)
[![Rust](https://img.shields.io/badge/Rust-egui-1f2937?style=for-the-badge&logo=rust)](desktop/)
[![Python](https://img.shields.io/badge/Python-3.12-2563eb?style=for-the-badge&logo=python&logoColor=white)](gpu/)
[![Cloudflare](https://img.shields.io/badge/Cloudflare-Workers-c2410c?style=for-the-badge&logo=cloudflare&logoColor=white)](cloud/)

**[Cài trên Windows](#windows)　·　[Luồng xử lý](#flow)　·　[Kết nối GPU](#gpu)　·　[Mã nguồn](#source)**

</div>

Khi người cao tuổi ở nhà một mình, gia đình có thể mất nhiều thời gian mới phát hiện sự cố qua camera. FallGuard theo dõi tư thế trong video và gửi cảnh báo kèm tên camera để người thân biết cần kiểm tra ở đâu.

| Theo dõi | Nhận diện | Cảnh báo |
| :--- | :--- | :--- |
| Xem một camera hoặc nhiều camera theo lưới trên Windows và web. | Quan sát khung người, các điểm khớp và sự thay đổi tư thế theo thời gian. | Xem sự cố trên ứng dụng, nhận ảnh qua Zalo hoặc tin nhắn qua nhà cung cấp SMS đã cấu hình. |

<a id="windows"></a>
## Cài trên Windows

Tải **[FallGuard-Windows-x64.zip](https://github.com/hlounhh/FallGuard/releases/latest/download/FallGuard-Windows-x64.zip)**, giải nén và mở PowerShell trong thư mục chứa `FallGuard.exe`. Cài Python 3.12 trước khi chạy các lệnh sau.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r bridge/requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

Điền `SUPABASE_URL` của dự án đã triển khai [fallguard-identity](supabase/functions/fallguard-identity/). Với camera từ xa, đặt `FG_BRIDGE_URL` theo [cấu hình Bridge](bridge/README.md). Mở `FallGuard.exe`, đăng nhập bằng Access Key rồi chọn **Camera → Thêm**.

> [!IMPORTANT]
> Bản Windows cần các tệp Python đi kèm và dịch vụ xác thực đã cấu hình. Video có thể lên hình khi AI vẫn ngoại tuyến. Hãy kiểm tra trạng thái **AI đang online** trước khi sử dụng tính năng phát hiện ngã.

<a id="flow"></a>
## Từ hình ảnh đến cảnh báo

```mermaid
flowchart LR
    A[Camera IP] -->|LAN| B[Windows]
    A -->|Từ xa| C[Bridge]
    C --> B
    C --> D[Cloudflare]
    D <--> E[Web]
    B <--> F[GPU · YOLO26]
    D <--> F
    B -->|Sự cố| D
    D --> G[Zalo / SMS]
    classDef ai fill:#103d3a,stroke:#5eead4,color:#fff
    classDef alert fill:#50242b,stroke:#ff776d,color:#fff
    class F ai
    class G alert
```

**Vì sao cúi người và ngã dễ bị nhầm?** Trong một khung hình, cả hai tư thế đều có thể làm thân người gần nằm ngang. FallGuard kết hợp nhiều dấu hiệu để quyết định khi nào cần báo.

1. **Xác minh người.** YOLO26x-pose ước lượng 17 điểm khớp. FallGuard đối chiếu vùng người với kết quả của YOLO26m qua tỷ lệ giao trên hợp (IoU).
2. **Đọc tư thế.** Thuật toán xét hướng vai–hông, vị trí chân và khoảng cách tới mốc sàn ước lượng khi đủ dữ liệu.
3. **Xác nhận sự cố.** Hệ thống theo dõi từng người qua nhiều khung hình. Người dùng có thể chỉnh thời gian xác nhận hoặc bật cảnh báo ngay khi phát hiện tư thế nằm.

> [!NOTE]
> Góc máy thấp, thiếu sáng hoặc đồ vật che khuất cơ thể có thể làm hệ thống bỏ sót. Chế độ cảnh báo khi nằm cũng có thể báo khi người trong hình đang nghỉ trên giường.

<a id="gpu"></a>
## Kết nối GPU

Trên máy điều phối, chuẩn bị `uvx`, một phiên MoLab có GPU và `cloudflared.exe` ở thư mục gốc nếu cần tạo đường hầm. Mở ứng dụng Windows trước khi kết nối.

```powershell
.\.venv\Scripts\python.exe gpu/build_gpu_runtime.py
.\.venv\Scripts\python.exe connect.py --no-web
```

Dán nội dung **Pair** khi được hỏi. Để nối cả web, cấu hình `FALLGUARD_HUB_URL` và `FALLGUARD_HUB_TOKEN` trên máy điều phối, rồi chạy `connect.py` không kèm `--no-web`. Giữ token trên máy quản trị.

<a id="source"></a>
## Mã nguồn

| Thành phần | Điểm bắt đầu |
| --- | --- |
| Windows | [Giao diện Rust](desktop/src/native/) · [Hướng dẫn build](desktop/README.md) |
| Camera | [Kết nối LAN](camera/) · [Bridge từ xa](bridge/) |
| AI | [Xác minh người](ai/person_verifier.py) · [Nhận diện ngã trên GPU](gpu/runtime/ai/instant_fall.py) |
| Web | [Giao diện](cloud/site/) · [Worker](cloud/src/) · [Migration](cloud/migrations/) |
| Dữ liệu | [Supabase](supabase/) · [SQL](database/) · [Lưu sự cố](alerts/) |

<details>
<summary><strong>Build Windows và web từ mã nguồn</strong></summary>

Windows cần Rust với MinGW-w64 (windres) hoặc MSVC (rc.exe). Chọn phiên bản Node.js theo [package.json](cloud/package.json).

```powershell
cargo build --release --locked --manifest-path desktop/Cargo.toml
Copy-Item desktop/target/release/fallguard-desktop.exe FallGuard.exe
Set-Location cloud
npm ci
npm run build
```

Khi tự triển khai, cấu hình riêng các dịch vụ theo [.env.example](.env.example) và [cloud/.dev.vars.example](cloud/.dev.vars.example). Khóa API, dữ liệu camera và tài khoản không đi kèm bản phân phối.

</details>
