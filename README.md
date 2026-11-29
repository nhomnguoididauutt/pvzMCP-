# PvZ Portable MCP

Python MCP server (stdio) để AI điều khiển **PvZ Portable Local API** qua
`http://127.0.0.1:7878`. Repository này chỉ chứa lớp tích hợp MCP: không chứa
mã nguồn game, asset, file save hay profile.

## An toàn và giới hạn

- Server chỉ gửi `GET /health`, `GET /state` và `POST /action` đến loopback.
- Không đọc/ghi bộ nhớ game, không dùng chuột, phím, tọa độ pixel hoặc sửa save.
- Các giới hạn an toàn của Local API vẫn giữ nguyên, gồm dialog nguy hiểm bị khóa
  nếu game không được chạy với cờ riêng.
- `retry_level` có thể tạo attempt mới/thay save giữa màn; `back` trong board có
  thể lưu và rời màn. Chỉ dùng hai tool này khi thật sự cần.

## Yêu cầu

- Python 3.10+ trên Windows.
- PvZ Portable đã build có Local API và đang bind `127.0.0.1:7878`.
- MCP Python SDK 2.3.0 (được ghim trong `requirements.txt`).

## Cài đặt

```powershell
git clone https://github.com/nhomnguoididauutt/pvzMCP-.git
cd pvzMCP-
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Khởi động game trước, ví dụ:

```powershell
D:\game\PvZ-Portable\build\pvz-portable.exe -skip_title
```

Sau đó kiểm tra `http://127.0.0.1:7878/health` trả `{"ok":true}` trước khi mở
host AI.

## Cấu hình Codex

Thêm block sau vào `C:\Users\<user>\.codex\config.toml`, rồi restart Codex:

```toml
[mcp_servers.pvz]
command = 'D:\game\pvzMCP-\.venv\Scripts\python.exe'
args = ['D:\game\pvzMCP-\pvz_mcp_server.py']
startup_timeout_sec = 30
```

Xác nhận bằng `codex mcp list`. Khi server hiển thị `enabled`, mở một chat mới và
gọi `health_check` trước.

### JSON cho Claude Desktop hoặc host khác

```json
{
  "mcpServers": {
    "pvz": {
      "command": "D:\\game\\pvzMCP-\\.venv\\Scripts\\python.exe",
      "args": ["D:\\game\\pvzMCP-\\pvz_mcp_server.py"]
    }
  }
}
```

## Tool

Server xuất 21 tool:

| Nhóm | Tool |
| --- | --- |
| Quan sát | `health_check`, `get_state`, `wait_seconds`, `get_plantable_cells` |
| Menu/dialog | `start_adventure`, `dialog_select`, `back` |
| Board | `plant`, `collect`, `collect_all_now`, `shovel` |
| Thời gian | `pause`, `resume`, `step`, `set_speed` |
| Chọn seed | `choose_seed`, `unchoose_seed`, `start_level` |
| Sau màn | `continue_after_level`, `next_level`, `retry_level` |

`get_state()` mặc định trả state gọn: thay `valid_cells` bằng
`valid_cell_count` và ẩn zombie `preview:true`. Gọi `get_state(detail="full")`
khi cần raw state; gọi `get_plantable_cells(packet_index)` để lấy các ô hợp lệ.

Mọi tool action trả `ok`, `http_status`, lỗi dễ đọc khi Local API trả 400/409/503,
và state tóm tắt ngay sau action. Lỗi HTTP không trở thành MCP exception.

## Transition và chờ cutscene

Các tool `start_adventure`, `dialog_select`, `start_level`,
`continue_after_level`, `next_level`, `retry_level`, và `back` tự poll
`GET /state` mỗi 300 ms, tối đa 10 giây. Tool chờ cho tới khi screen đổi,
dialog hiện ra, hoặc state có `available_actions` và menu không còn
`starting_game/loading`.

Response có:

```json
{
  "ok": true,
  "waited_ms": 2400,
  "state": {"screen": "board", "available_actions": ["plant", "pause"]}
}
```

Nếu transition chưa ổn định sau 10 giây, response thêm
`"transition_timeout": true`; khi đó gọi `wait_seconds(seconds)` (0–15), rồi
`get_state`. Nếu action bị từ chối ngay, transition tool vẫn trả
`"waited_ms": 0`.

`step(ticks)` tự pause khi cần, chia request thành tối đa 120 tick/API, giới hạn
1–600 tick, và để board paused khi hoàn tất. `collect_all_now` tự resume →
collect_all → pause lại nếu board ban đầu đang pause.

## Test server qua stdio

```powershell
.\.venv\Scripts\python.exe test_mcp_server.py
```

Lệnh test khởi động server qua stdio, list tool, rồi gọi `health_check` và
`get_state`. Thêm `--enter-board` để gọi `start_adventure`. Dùng
`--transition-test` để chỉ kiểm tra transition; không gọi back/retry tự động.

## Khắc phục sự cố

1. `http_status: 0`: game chưa chạy, Local API chưa listen, hoặc loopback bị
   process khác giữ/kẹt. Gọi `health_check` trước khi gửi action.
2. Host không thấy tool: kiểm tra `codex mcp list`, xác nhận Python/đường dẫn
   tuyệt đối còn tồn tại, sau đó restart host hoặc mở chat mới.
3. `409`: đọc `error` và `available_actions`; đây là trạng thái game không hợp
   lệ, không nên gửi lại cùng action mù quáng.
4. `transition_timeout`: gọi `wait_seconds(2)` rồi `get_state`; không dùng
   `back` hoặc `retry_level` chỉ để thoát transition.

## Ghi chú về tick

`tick` trong response Local API là lúc game thread hoàn tất action. Game có thể
chạy thêm frame trước lần đọc state kế tiếp, nên `response.tick` và
`state.board.tick` đôi lúc lệch. MCP giữ nguyên cả hai giá trị thay vì che giấu
sự khác biệt này.
