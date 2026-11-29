# PvZ Portable MCP

MCP server qua stdio, bọc Local API chỉ bind `127.0.0.1:7878`. Server không đọc bộ nhớ game, không giả lập input và không sửa save/profile.

## Cài đặt và chạy

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Cần `mcp==2.3.0`. Khởi động game trước host rồi xác nhận `/health` trả `{"ok":true}`.

## Tool

Tất cả 21 tool có tên duy nhất bắt đầu bằng `pvz_`:

`pvz_health_check`, `pvz_get_state`, `pvz_wait_seconds`, `pvz_get_plantable_cells`, `pvz_start_adventure`, `pvz_dialog_select`, `pvz_plant`, `pvz_collect`, `pvz_collect_all_now`, `pvz_pause`, `pvz_resume`, `pvz_step`, `pvz_set_speed`, `pvz_choose_seed`, `pvz_unchoose_seed`, `pvz_start_level`, `pvz_continue_after_level`, `pvz_next_level`, `pvz_retry_level`, `pvz_back`, `pvz_shovel`.

Action tools nhận `with_state=true` mặc định; đặt `false` để chỉ trả kết quả action. State tóm tắt chỉ giữ screen, available actions và dữ liệu board cần thiết. Plants/zombies giới hạn 40 phần tử; khi vượt giới hạn có `truncated:true` và tổng count. Zombie preview bị ẩn. `pvz_get_plantable_cells(packet_index)` đọc valid cells riêng.

`pvz_step(ticks)` tự pause khi cần, chia request thành lô tối đa 120 tick, và chạy tối đa 240 tick mỗi lần gọi. Nếu yêu cầu nhiều hơn, chỉ chạy 240 và báo `truncated:true`, `requested_ticks`, `ticks_run`. `pvz_wait_seconds(seconds)` nhận 0–15 giây. Chờ transition tối đa 10 giây; HTTP request timeout 2 giây để giữ phản hồi dưới 25 giây.

`pvz_collect_all_now` resume tạm → collect_all → pause lại nếu board ban đầu paused. `pvz_retry_level` có thể thay attempt/save giữa màn; `pvz_back` từ board có thể lưu rồi rời màn.

## Codex

```toml
[mcp_servers.pvz]
command = 'D:\game\pvzMCP-\.venv\Scripts\python.exe'
args = ['D:\game\pvzMCP-\pvz_mcp_server.py']
startup_timeout_sec = 60
```

Restart Codex rồi kiểm tra `codex mcp list`.

## Chi Chi: `mcp_servers.json`

```json
{
  "mcp_servers": {
    "pvz": {
      "command": "D:\\game\\pvzMCP-\\.venv\\Scripts\\python.exe",
      "args": ["D:\\game\\pvzMCP-\\pvz_mcp_server.py"],
      "cwd": "D:\\game\\pvzMCP-",
      "env": {
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8"
      },
      "timeout": 60
    }
  }
}
```

## Test stdio

```powershell
.\.venv\Scripts\python.exe test_mcp_server.py
```

Test bắt stdout thô và parse từng dòng JSON-RPC, xác nhận tên tool unique/có prefix, kiểm tra schema không có `anyOf`/`null`, rồi gọi `pvz_health_check` và `pvz_get_state`. Khi game đang ở board, thêm `--board` để thử `pvz_step(30)`. Test script in kết quả ở tiến trình cha; server chỉ dùng stdout cho JSON-RPC.

## Prompt mẫu `play_level`

Gọi `pvz_get_state`, chỉ hành động theo `available_actions`; dùng `pvz_pause`, `pvz_step(10..30)`, `pvz_collect_all_now`, `pvz_get_plantable_cells`, `pvz_plant`. Đọc lại state sau mỗi vòng. Nếu transition trả `transition_timeout:true`, gọi `pvz_wait_seconds(2)` rồi `pvz_get_state`.

## Sự cố thường gặp

- `http_status:0`: game chưa chạy, API chưa listen hoặc kết nối local bị kẹt.
- Tool không hiện: kiểm tra đường dẫn Python/server rồi restart host.
- HTTP 409: đọc `error` và `available_actions`, sau đó chọn action hợp lệ.
- Tick response và tick state có thể lệch một frame theo Local API.
