"""MCP stdio wrapper for the PvZ Portable loopback Local API.

This process never reads game memory or sends input.  It only calls
http://127.0.0.1:7878, the API owned by the running game.
"""

from __future__ import annotations

import copy
import json
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import anyio
from mcp.server.mcpserver import MCPServer


API_BASE = "http://127.0.0.1:7878"
REQUEST_TIMEOUT_SECONDS = 4.0
STEP_CHUNK_TICKS = 120
MAX_STEP_TICKS = 240
MAX_STATE_ITEMS = 40
TRANSITION_POLL_SECONDS = 0.3
TRANSITION_TIMEOUT_SECONDS = 10.0
TRANSITION_ACTIONS = {
    "menu_select",
    "dialog_select",
    "start_level",
    "continue_after_level",
    "next_level",
    "retry_level",
    "back",
}

server = MCPServer(
    name="pvz-local-api",
    title="PvZ Portable Local API",
    version="1.0.0",
    instructions=(
        "Các tool này chỉ điều khiển PvZ Portable qua Local API loopback. "
        "Luôn đọc get_state trước hành động; tôn trọng available_actions và error trả về. "
        "start_adventure tự chờ cutscene; nếu transition_timeout=true thì gọi wait_seconds rồi get_state."
    ),
)


def _decode_json(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"ok": False, "http_status": 0, "error": "Local API trả dữ liệu không phải JSON hợp lệ"}
    if isinstance(value, dict):
        return value
    return {"ok": False, "http_status": 0, "error": "Local API trả JSON không phải object"}


def _request(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    # LocalApiServer handles one simple HTTP connection at a time; do not leave
    # a keep-alive socket open and block subsequent game-thread requests.
    headers = {"Accept": "application/json", "Connection": "close"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = Request(f"{API_BASE}{path}", data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=min(REQUEST_TIMEOUT_SECONDS, 2.0)) as response:
            result = _decode_json(response.read())
            result.setdefault("http_status", response.status)
            return result
    except HTTPError as exc:
        result = _decode_json(exc.read())
        result["ok"] = False
        result["http_status"] = exc.code
        result.setdefault("error", f"HTTP {exc.code} từ Local API")
        return result
    except (URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return {
            "ok": False,
            "http_status": 0,
            "error": f"Không kết nối được PvZ Local API tại {API_BASE}: {reason}",
        }


def _state_summary(state: dict[str, Any]) -> dict[str, Any]:
    summary = {k: state[k] for k in ("screen", "has_board", "available_actions") if k in state}
    board = state.get("board")
    if isinstance(board, dict):
        short = {k: board[k] for k in ("level", "tick", "sun", "result", "paused", "speed", "wave", "tutorial_state") if k in board}
        for key in ("plants", "zombies"):
            items = board.get(key)
            if isinstance(items, list):
                filtered = [x for x in items if key != "zombies" or not x.get("preview", False)]
                short[key] = filtered[:MAX_STATE_ITEMS]
                short[f"{key}_count"] = len(filtered)
                if len(filtered) > MAX_STATE_ITEMS:
                    short["truncated"] = True
        pickups = board.get("pickups")
        if isinstance(pickups, list):
            short["pickup_count"] = len(pickups)
        summary["board"] = short
    return summary


def _state_after(result: dict[str, Any], with_state: bool = True) -> dict[str, Any]:
    if not with_state:
        return dict(result)
    state = _request("GET", "/state")
    result = dict(result)
    if state.get("ok", True) is False and "screen" not in state:
        result["state"] = state
    else:
        result["state"] = _state_summary(state)
    return result


def _transition_is_stable(state: dict[str, Any], previous_screen: object) -> bool:
    """Return true when a screen transition has visibly reached a useful state."""
    if state.get("screen") != previous_screen:
        return True
    dialog = state.get("dialog")
    if isinstance(dialog, dict) and dialog.get("visible") is True:
        return True
    menu = state.get("menu")
    menu_busy = isinstance(menu, dict) and (menu.get("starting_game") is True or menu.get("loading") is True)
    actions = state.get("available_actions")
    return isinstance(actions, list) and bool(actions) and not menu_busy


def _wait_for_transition(previous_screen: object) -> tuple[dict[str, Any], int, bool]:
    """Poll game state every 300 ms and never raise on a transition timeout."""
    started = time.monotonic()
    state: dict[str, Any] = {}
    while True:
        state = _full_state()
        waited_ms = round((time.monotonic() - started) * 1000)
        if state.get("ok", True) is False and "screen" not in state:
            return state, waited_ms, False
        if _transition_is_stable(state, previous_screen):
            return state, waited_ms, False
        if time.monotonic() - started >= TRANSITION_TIMEOUT_SECONDS:
            return state, waited_ms, True
        time.sleep(TRANSITION_POLL_SECONDS)


def _action(payload: dict[str, Any], with_state: bool = True) -> dict[str, Any]:
    """Execute one API action and attach state, waiting after scene transitions."""
    before = _full_state()
    previous_screen = before.get("screen")
    result = _request("POST", "/action", payload)
    if not result.get("ok"):
        result = _state_after(result, with_state)
        if payload.get("type") in TRANSITION_ACTIONS:
            result["waited_ms"] = 0
        return result
    if payload.get("type") not in TRANSITION_ACTIONS:
        return _state_after(result, with_state)
    state, waited_ms, transition_timeout = _wait_for_transition(previous_screen)
    result = dict(result)
    result["waited_ms"] = waited_ms
    if with_state:
        result["state"] = state if state.get("ok", True) is False and "screen" not in state else _state_summary(state)
    if transition_timeout:
        result["transition_timeout"] = True
    return result


def _full_state() -> dict[str, Any]:
    return _request("GET", "/state")


def _public_state() -> dict[str, Any]:
    state = _full_state()
    if state.get("ok", True) is False and "screen" not in state:
        return state
    state = copy.deepcopy(state)
    board = state.get("board")
    if isinstance(board, dict):
        packets = board.get("seed_packets")
        if isinstance(packets, list):
            for packet in packets:
                if isinstance(packet, dict) and isinstance(packet.get("valid_cells"), list):
                    cells = packet.pop("valid_cells")
                    packet["valid_cell_count"] = len(cells)
        zombies = board.get("zombies")
        if isinstance(zombies, list):
            board["zombies"] = [zombie for zombie in zombies if not isinstance(zombie, dict) or not zombie.get("preview")]
    return _state_summary(state)


@server.tool(name="pvz_health_check", description="Kiểm tra Local API của game.")
def health_check() -> dict[str, Any]:
    return _request("GET", "/health")


@server.tool(name="pvz_get_state", description="Đọc màn, action khả dụng và tóm tắt board hiện tại.")
def get_state() -> dict[str, Any]:
    return _public_state()


@server.tool(name="pvz_wait_seconds", description="Chờ 0–15 giây rồi đọc state tóm tắt.")
def wait_seconds(seconds: float) -> dict[str, Any]:
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 0 <= seconds <= 15:
        return {"ok": False, "http_status": 400, "error": "seconds phải là số từ 0 đến 15"}
    started = time.monotonic()
    time.sleep(float(seconds))
    state = _public_state()
    return {
        "ok": state.get("ok", True),
        "http_status": state.get("http_status", 200),
        "waited_ms": round((time.monotonic() - started) * 1000),
        "state": state,
    }


@server.tool(name="pvz_get_plantable_cells", description="Đọc ô trồng hợp lệ cho packet_index.")
def get_plantable_cells(packet_index: int) -> dict[str, Any]:
    state = _full_state()
    if state.get("ok", True) is False and "screen" not in state:
        return state
    board = state.get("board")
    if not isinstance(board, dict):
        return {"ok": False, "http_status": 409, "error": "Chỉ xem được ô trồng khi đang ở board", "state": _state_summary(state)}
    packets = board.get("seed_packets")
    if not isinstance(packets, list):
        return {"ok": False, "http_status": 409, "error": "Board hiện không có seed packet", "state": _state_summary(state)}
    for packet in packets:
        if isinstance(packet, dict) and packet.get("index") == packet_index:
            return {"ok": True, "http_status": 200, "packet_index": packet_index, "type": packet.get("type"), "valid_cells": packet.get("valid_cells", []), "tick": board.get("tick")}
    return {"ok": False, "http_status": 409, "error": f"Không có packet_index {packet_index}", "state": _state_summary(state)}


@server.tool(name="pvz_start_adventure", description="Chọn Adventure; tự chờ cutscene tối đa 10 giây. Nếu timeout, gọi pvz_wait_seconds rồi pvz_get_state.")
def start_adventure(with_state: bool = True) -> dict[str, Any]:
    return _action({"type": "menu_select", "name": "adventure"}, with_state)


@server.tool(name="pvz_dialog_select", description="Chọn nút hiện có trong dialog an toàn.")
def dialog_select(name: str, with_state: bool = True) -> dict[str, Any]:
    return _action({"type": "dialog_select", "name": name}, with_state)


@server.tool(name="pvz_plant", description="Trồng packet_index tại hàng/cột 0-based hợp lệ, đủ sun và thẻ sẵn sàng.")
def plant(packet_index: int, row: int, col: int, with_state: bool = True) -> dict[str, Any]:
    return _action({"type": "plant", "packet_index": packet_index, "row": row, "col": col}, with_state)


@server.tool(name="pvz_collect", description="Thu pickup còn tồn tại theo id.")
def collect(id: int, with_state: bool = True) -> dict[str, Any]:
    return _action({"type": "collect", "id": id}, with_state)


@server.tool(name="pvz_collect_all_now", description="Thu pickup hiện thu được; nếu đang pause sẽ resume tạm rồi pause lại.")
def collect_all_now(with_state: bool = True) -> dict[str, Any]:
    before = _full_state()
    if before.get("ok", True) is False and "screen" not in before:
        return before
    board = before.get("board") if isinstance(before.get("board"), dict) else None
    was_paused = bool(board and board.get("paused"))
    actions: list[dict[str, Any]] = []
    if was_paused:
        resumed = _action({"type": "resume"})
        actions.append(resumed)
        if not resumed.get("ok"):
            return {"ok": False, "http_status": resumed.get("http_status", 0), "error": resumed.get("error", "Không thể resume để thu vật phẩm"), "actions": actions, "state": resumed.get("state")}
    collected = _action({"type": "collect_all"})
    actions.append(collected)
    if was_paused:
        paused = _action({"type": "pause"})
        actions.append(paused)
    result = dict(collected)
    result["was_paused"] = was_paused
    if with_state:
        result["state"] = _state_summary(_full_state())
    return result


@server.tool(name="pvz_pause", description="Tạm dừng board.")
def pause(with_state: bool = True) -> dict[str, Any]:
    return _action({"type": "pause"}, with_state)


@server.tool(name="pvz_resume", description="Tiếp tục board đang pause.")
def resume(with_state: bool = True) -> dict[str, Any]:
    return _action({"type": "resume"}, with_state)


@server.tool(name="pvz_step", description="Chạy tối đa 240 tick rồi pause; tự pause nếu cần. Nếu ticks lớn hơn 240, cắt còn 240 và báo truncated=true.")
def step(ticks: int, with_state: bool = True) -> dict[str, Any]:
    if not isinstance(ticks, int) or isinstance(ticks, bool) or ticks < 1:
        return {"ok": False, "http_status": 400, "error": "ticks phải là số nguyên dương"}
    requested_ticks = ticks
    ticks = min(ticks, MAX_STEP_TICKS)
    before = _full_state()
    if before.get("ok", True) is False and "screen" not in before:
        return before
    board = before.get("board") if isinstance(before.get("board"), dict) else None
    if board is None:
        return {"ok": False, "http_status": 409, "error": "Chỉ step được khi đang ở board", "state": _state_summary(before)}
    actions: list[dict[str, Any]] = []
    if not board.get("paused"):
        paused = _action({"type": "pause"})
        actions.append(paused)
        if not paused.get("ok"):
            return {"ok": False, "http_status": paused.get("http_status", 0), "error": paused.get("error", "Không thể pause trước step"), "actions": actions, "state": paused.get("state")}
    remaining = ticks
    while remaining:
        chunk = min(remaining, STEP_CHUNK_TICKS)
        response = _action({"type": "step", "ticks": chunk})
        actions.append(response)
        if not response.get("ok"):
            return {"ok": False, "http_status": response.get("http_status", 0), "error": response.get("error", "Step thất bại"), "requested_ticks": ticks, "completed_ticks": ticks - remaining, "actions": actions, "state": response.get("state")}
        remaining -= chunk
    result = {"ok": True, "http_status": 200, "action": "step", "requested_ticks": requested_ticks, "ticks_run": ticks, "tick": actions[-1].get("tick"), "paused": actions[-1].get("paused")}
    if requested_ticks > ticks:
        result["truncated"] = True
    if with_state:
        result["state"] = _state_summary(_full_state())
    return result


@server.tool(name="pvz_set_speed", description="Đặt tốc độ board, ví dụ 1, 2 hoặc 5.")
def set_speed(speed: float, with_state: bool = True) -> dict[str, Any]:
    return _action({"type": "set_speed", "speed": speed}, with_state)


@server.tool(name="pvz_choose_seed", description="Chọn seed theo type_name ở seed chooser.")
def choose_seed(type_name: str, with_state: bool = True) -> dict[str, Any]:
    return _action({"type": "choose_seed", "type_name": type_name}, with_state)


@server.tool(name="pvz_unchoose_seed", description="Bỏ seed đã chọn theo type_name.")
def unchoose_seed(type_name: str, with_state: bool = True) -> dict[str, Any]:
    return _action({"type": "unchoose_seed", "type_name": type_name}, with_state)


@server.tool(name="pvz_start_level", description="Bắt đầu màn từ seed chooser; tự chờ chuyển cảnh.")
def start_level(with_state: bool = True) -> dict[str, Any]:
    return _action({"type": "start_level"}, with_state)


@server.tool(name="pvz_continue_after_level", description="Đi tiếp từ award; tự chờ chuyển cảnh.")
def continue_after_level(with_state: bool = True) -> dict[str, Any]:
    return _action({"type": "continue_after_level"}, with_state)


@server.tool(name="pvz_next_level", description="Sang màn kế từ award; tự chờ chuyển cảnh.")
def next_level(with_state: bool = True) -> dict[str, Any]:
    return _action({"type": "next_level"}, with_state)


@server.tool(name="pvz_retry_level", description="Retry sau thua; có thể thay save/attempt. Tự chờ chuyển cảnh.")
def retry_level(with_state: bool = True) -> dict[str, Any]:
    return _action({"type": "retry_level"}, with_state)


@server.tool(name="pvz_back", description="Quay về màn trước; back trong board lưu rồi rời màn. Tự chờ chuyển cảnh.")
def back(with_state: bool = True) -> dict[str, Any]:
    return _action({"type": "back"}, with_state)


@server.tool(name="pvz_shovel", description="Xúc cây tại row, col 0-based.")
def shovel(row: int, col: int, with_state: bool = True) -> dict[str, Any]:
    return _action({"type": "shovel", "row": row, "col": col}, with_state)


def main() -> None:
    # MCP protocol is stdout; diagnostics must stay on stderr.
    anyio.run(server.run_stdio_async)


if __name__ == "__main__":
    main()
