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
MAX_STEP_TICKS = 600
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
        with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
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
    """Small state attached to action outputs; never invent missing fields."""
    board = state.get("board") if isinstance(state.get("board"), dict) else None
    summary: dict[str, Any] = {
        "screen": state.get("screen"),
        "has_board": state.get("has_board"),
        "available_actions": state.get("available_actions", []),
    }
    if board is not None:
        summary["board"] = {
            key: board.get(key)
            for key in ("tick", "sun", "result", "paused", "speed", "wave")
            if key in board
        }
        for key in ("plants", "zombies", "pickups"):
            value = board.get(key)
            if isinstance(value, list):
                summary["board"][f"{key}_count"] = len(value)
    return summary


def _state_after(result: dict[str, Any]) -> dict[str, Any]:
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


def _action(payload: dict[str, Any]) -> dict[str, Any]:
    """Execute one API action and attach state, waiting after scene transitions."""
    before = _full_state()
    previous_screen = before.get("screen")
    result = _request("POST", "/action", payload)
    if not result.get("ok"):
        result = _state_after(result)
        if payload.get("type") in TRANSITION_ACTIONS:
            result["waited_ms"] = 0
        return result
    if payload.get("type") not in TRANSITION_ACTIONS:
        return _state_after(result)
    state, waited_ms, transition_timeout = _wait_for_transition(previous_screen)
    result = dict(result)
    result["waited_ms"] = waited_ms
    result["state"] = state if state.get("ok", True) is False and "screen" not in state else _state_summary(state)
    if transition_timeout:
        result["transition_timeout"] = True
    return result


def _full_state() -> dict[str, Any]:
    return _request("GET", "/state")


def _public_state(detail: str) -> dict[str, Any]:
    state = _full_state()
    if state.get("ok", True) is False and "screen" not in state:
        return state
    if detail == "full":
        return state
    if detail != "summary":
        return {"ok": False, "http_status": 400, "error": "detail phải là 'summary' hoặc 'full'"}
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
    return state


@server.tool(name="health_check", description="Kiểm tra xem Local API trong game còn chạy. Không thay đổi trạng thái game.")
def health_check() -> dict[str, Any]:
    return _request("GET", "/health")


@server.tool(name="get_state", description="Đọc state hiện tại. detail='summary' (mặc định) bỏ valid_cells và ẩn zombie preview; detail='full' giữ nguyên JSON API.")
def get_state(detail: str = "summary") -> dict[str, Any]:
    return _public_state(detail)


@server.tool(name="wait_seconds", description="Chờ từ 0 đến 15 giây rồi trả state hiện tại. Dùng sau transition_timeout=true trước khi gọi get_state lại.")
def wait_seconds(seconds: float) -> dict[str, Any]:
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 0 <= seconds <= 15:
        return {"ok": False, "http_status": 400, "error": "seconds phải là số từ 0 đến 15"}
    started = time.monotonic()
    time.sleep(float(seconds))
    state = _public_state("summary")
    return {
        "ok": state.get("ok", True),
        "http_status": state.get("http_status", 200),
        "waited_ms": round((time.monotonic() - started) * 1000),
        "state": state,
    }


@server.tool(name="get_plantable_cells", description="Trả valid_cells cho packet_index từ snapshot đầy đủ. Chỉ đọc; packet_index phải tồn tại trên board.")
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


@server.tool(name="start_adventure", description="Chọn Adventure ở game selector. Tool tự chờ cutscene; nếu transition_timeout=true thì gọi wait_seconds rồi get_state. Chỉ hợp lệ khi menu selector hiển thị, rảnh và Adventure khả dụng.")
def start_adventure() -> dict[str, Any]:
    return _action({"type": "menu_select", "name": "adventure"})


@server.tool(name="dialog_select", description="Chọn nút của dialog đang mở. name phải có trong dialog.buttons. Dialog nguy hiểm vẫn bị game khóa mặc định.")
def dialog_select(name: str) -> dict[str, Any]:
    return _action({"type": "dialog_select", "name": name})


@server.tool(name="plant", description="Trồng packet_index tại row, col (chỉ số 0-based). Cần board, thẻ ready, đủ sun và ô nằm trong valid_cells.")
def plant(packet_index: int, row: int, col: int) -> dict[str, Any]:
    return _action({"type": "plant", "packet_index": packet_index, "row": row, "col": col})


@server.tool(name="collect", description="Thu một pickup theo id ổn định từ state. Chỉ hợp lệ khi pickup còn thu được trên board đang chạy.")
def collect(id: int) -> dict[str, Any]:
    return _action({"type": "collect", "id": id})


@server.tool(name="collect_all_now", description="Thu tất cả pickup hiện thu được. Nếu board đang pause, server resume tạm, collect_all, rồi pause lại; không dùng tọa độ.")
def collect_all_now() -> dict[str, Any]:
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
    result["actions"] = actions
    return result


@server.tool(name="pause", description="Tạm dừng board hiện tại. Chỉ hợp lệ khi game đang ở board.")
def pause() -> dict[str, Any]:
    return _action({"type": "pause"})


@server.tool(name="resume", description="Tiếp tục board đang pause. Chỉ hợp lệ khi game đang ở board đã pause.")
def resume() -> dict[str, Any]:
    return _action({"type": "resume"})


@server.tool(name="step", description="Chạy đúng số tick rồi pause. Tự pause nếu cần, chia tối đa 120 tick/API; ticks trong 1..600. Sau lệnh board sẽ pause.")
def step(ticks: int) -> dict[str, Any]:
    if not isinstance(ticks, int) or isinstance(ticks, bool) or not 1 <= ticks <= MAX_STEP_TICKS:
        return {"ok": False, "http_status": 400, "error": f"ticks phải là số nguyên từ 1 đến {MAX_STEP_TICKS}"}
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
    return {"ok": True, "http_status": 200, "action": "step", "requested_ticks": ticks, "chunks": [min(STEP_CHUNK_TICKS, ticks - index * STEP_CHUNK_TICKS) for index in range((ticks + STEP_CHUNK_TICKS - 1) // STEP_CHUNK_TICKS)], "tick": actions[-1].get("tick"), "paused": actions[-1].get("paused"), "actions": actions, "state": actions[-1].get("state")}


@server.tool(name="set_speed", description="Đặt tốc độ update của board, ví dụ 1, 2 hoặc 5. Chỉ hợp lệ khi board chấp nhận action.")
def set_speed(speed: float) -> dict[str, Any]:
    return _action({"type": "set_speed", "speed": speed})


@server.tool(name="choose_seed", description="Chọn thẻ trước màn ở seed chooser. type_name phải là tên seed API, ví dụ peashooter.")
def choose_seed(type_name: str) -> dict[str, Any]:
    return _action({"type": "choose_seed", "type_name": type_name})


@server.tool(name="unchoose_seed", description="Bỏ thẻ đã chọn ở seed chooser. type_name phải nằm trong selected.")
def unchoose_seed(type_name: str) -> dict[str, Any]:
    return _action({"type": "unchoose_seed", "type_name": type_name})


@server.tool(name="start_level", description="Nhấn Let's Rock ở seed chooser. Chỉ hợp lệ khi selection đã ổn định và đủ điều kiện của màn.")
def start_level() -> dict[str, Any]:
    return _action({"type": "start_level"})


@server.tool(name="continue_after_level", description="Tiếp tục qua award/màn phần thưởng sau khi thắng. Chỉ gọi khi action đang khả dụng.")
def continue_after_level() -> dict[str, Any]:
    return _action({"type": "continue_after_level"})


@server.tool(name="next_level", description="Đi sang màn kế từ award khi game cho phép. Chỉ gọi khi available_actions có next_level.")
def next_level() -> dict[str, Any]:
    return _action({"type": "next_level"})


@server.tool(name="retry_level", description="Chơi lại sau thua. Cảnh báo: tạo attempt mới và có thể thay save giữa màn; chỉ dùng khi game cho phép, không tự xác nhận dialog nguy hiểm.")
def retry_level() -> dict[str, Any]:
    return _action({"type": "retry_level"})


@server.tool(name="back", description="Thoát màn/hộp thoại con về màn trước. Cảnh báo: gọi back giữa board sẽ lưu rồi rời màn, có thể ảnh hưởng tiến trình.")
def back() -> dict[str, Any]:
    return _action({"type": "back"})


@server.tool(name="shovel", description="Xúc cây tại row, col (0-based). Chỉ hợp lệ khi ô có cây; không dùng chuột hay tọa độ pixel.")
def shovel(row: int, col: int) -> dict[str, Any]:
    return _action({"type": "shovel", "row": row, "col": col})


def main() -> None:
    # MCP protocol is stdout; diagnostics must stay on stderr.
    anyio.run(server.run_stdio_async)


if __name__ == "__main__":
    main()
