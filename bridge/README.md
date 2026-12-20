<div align="center">

<img src="../desktop/assets/fallguard-logo.png" width="76" alt="FallGuard">

# Imou Bridge

![Python](https://img.shields.io/badge/Python-3.12-2563eb?style=flat-square&logo=python&logoColor=white)
![TLS](https://img.shields.io/badge/TLS-HTTPS_%2F_WSS-087e73?style=flat-square)
![Camera](https://img.shields.io/badge/Camera-RTSP_%2F_XAV-f97316?style=flat-square)

[FallGuard](../README.md) · [Windows](../desktop/README.md) · [Máy chủ](app.py) · [Công cụ chẩn đoán](client.py)

</div>

Bridge mở kết nối từ xa tới camera Imou và chuyển hình cho các thiết bị được cấp quyền. Với XAV, nhiều người xem có thể dùng chung một luồng từ camera.

```mermaid
flowchart LR
  C[Camera Imou] <-->|P2P| B[Bridge]
  B <-->|Phiên đăng nhập| I[Supabase Identity]
  B -->|WSS| W[Windows]
  B --> H[Backend web]
  H --> V[Trình duyệt]
  W <-->|Relay| G[GPU]
  classDef hot fill:#103d3a,stroke:#5eead4,color:#fff
  classDef edge fill:#172554,stroke:#60a5fa,color:#fff
  class B hot
  class W,V edge
```

## Khởi động máy chủ

| Bước | Thao tác |
| --- | --- |
| **01 · Mạng** | Mở cổng TCP được cấp và cho phép UDP đi ra cũng như gói trả về. Bridge đọc `SERVER_PORT`, sau đó `PORT`, mặc định `8206`. |
| **02 · Mã nguồn** | Đưa các file Python và [requirements.txt](requirements.txt) trong thư mục này lên máy chủ. |
| **03 · Cấu hình** | Tạo `state/config.json` theo mẫu dưới đây. Đặt chứng chỉ máy chủ và khóa riêng vào `state/`. |
| **04 · Chạy** | Từ thư mục chứa [main.py](main.py), chạy `python main.py`. Thư viện thiếu sẽ được cài vào `.packages/`. |

```json
{
  "identity_url": "https://YOUR_PROJECT.supabase.co/functions/v1/fallguard-identity",
  "max_tunnels": 8
}
```

> [!IMPORTANT]
> Chứng chỉ `state/server.crt` cần khớp tên miền hoặc IP và được ký bởi CA mà ứng dụng tin cậy. Đặt khóa máy chủ tại `state/server.key`. Giữ khóa ký CA ngoại tuyến. Sao lưu `state/vault.key` cùng `state/cameras.sqlite3*` để có thể khôi phục danh sách camera.

## Kiểm tra từng chặng

| Chặng | Dấu hiệu cần xem |
| --- | --- |
| Máy chủ | `GET /health` cho biết Bridge có phản hồi. |
| Mạng P2P | `GET /v1/diagnostics` kiểm tra trao đổi UDP với dịch vụ tìm thiết bị. |
| Camera | `verified: true` cho biết đã nhận SDP sau xác thực hoặc gói DHAV. Mở camera để kiểm tra khung hình mới. |
| AI | Kiểm tra riêng [kết nối GPU](../README.md#gpu) và trạng thái trên ứng dụng. |

<details>
<summary><strong>Lệnh chẩn đoán từ Windows</strong></summary>

Cài thư viện từ `bridge/requirements.txt`. Chạy ở thư mục gốc của repo. Ví dụ dùng cổng chuyển tiếp cục bộ `18206`. Thay địa chỉ và CA theo máy chủ của bạn. Các lệnh riêng tư đọc phiên FallGuard từ biến môi trường `FG_SESSION`.

```powershell
python bridge/client.py --server https://127.0.0.1:18206 --ca bridge/bridge-ca.pem health
python bridge/client.py --server https://127.0.0.1:18206 --ca bridge/bridge-ca.pem diagnostics
python bridge/client.py --server https://127.0.0.1:18206 --ca bridge/bridge-ca.pem add --serial CAMERA_SERIAL --name Camera
python bridge/client.py --server https://127.0.0.1:18206 --ca bridge/bridge-ca.pem tunnel --id CAMERA_UUID
```

Lệnh `add` hỏi mật khẩu camera. Safety Code chỉ dùng được khi thiết bị vẫn chấp nhận mã đó. Lệnh `tunnel` mở RTSP trên loopback, mặc định cổng `18554`.

</details>

<details>
<summary><strong>API và quyền truy cập</strong></summary>

Các lệnh camera dùng `Authorization: Bearer FGS_...`. Dịch vụ xác thực xác định tài khoản từ phiên. Trình duyệt gọi qua backend. Relay GPU dùng token riêng được đăng ký bởi ứng dụng Windows.

| Endpoint | Chức năng |
| --- | --- |
| `GET /v1/cameras` | Liệt kê camera của tài khoản, ẩn mật khẩu |
| `POST /v1/cameras` | Xác minh và lưu camera |
| `PATCH /v1/cameras/{id}` | Đổi tên |
| `DELETE /v1/cameras/{id}` | Gỡ camera |
| `GET /v1/cameras/{id}/connection` | Thông tin kết nối riêng tư, có thông tin xác thực |
| `GET /v1/cameras/{id}/tunnel` | Chuyển RTSP qua WebSocket |
| `GET /v1/native-agent` | Kênh điều khiển của ứng dụng Windows |
| `GET /v1/native-channels/{id}` | Một kênh relay ngược |
| `/v1/native/{owner}/…` | Các đường dẫn relay được phép cho GPU |

Mẫu yêu cầu thêm camera

```json
{"serial":"CAMERA_SERIAL","password":"DEVICE_PASSWORD","name":"Camera","auth_type":0,"mode":"auto"}
```

Không ghi mật khẩu, token hoặc kết quả của `/connection` vào nhật ký. Bridge xác thực qua dịch vụ Identity và không cần khóa Supabase service role.

</details>

<details>
<summary><strong>Chia sẻ luồng và phục hồi khi mất kết nối</strong></summary>

[Engine](engine.py) quản lý phiên P2P. Khi kênh đọc hoặc heartbeat dừng, Bridge đóng các kết nối RTSP liên quan để ứng dụng có thể mở một phiên mới. Nếu camera mất mạng, việc khôi phục phụ thuộc vào thời điểm camera kết nối lại được với dịch vụ Imou.

[XAV](xav.py) chuyển video sang MPEG-TS mà không mã hóa lại. [Web relay](web_relay.py) phục vụ trình xem web. Mỗi người xem có giới hạn bộ đệm riêng để kết nối chậm ít ảnh hưởng đến các luồng khác.

[Trình nạp](upstream.py) lấy hai tệp từ [imou-life tại commit đã ghim](https://github.com/home-assistant-plugins/imou-life/tree/2e5617002637671b478ff6df82f7d615c58f6a40) và kiểm tra SHA256 trước khi nạp. Kiểm tra điều khoản sử dụng của nguồn này trước khi phân phối lại.

</details>
