"""Smoke-test the PvZ MCP server through its stdio transport."""

from __future__ import annotations

import anyio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
SERVER = ROOT / "pvz_mcp_server.py"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def as_json(value: object) -> str:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


async def call(session: ClientSession, name: str, arguments: dict[str, object] | None = None) -> object:
    result = await session.call_tool(name, arguments or {})
    print(f"\n--- {name} ---")
    print(as_json(result))
    return result


def structured(result: object) -> dict[str, object]:
    value = getattr(result, "structured_content", None)
    return value if isinstance(value, dict) else {}


async def main() -> None:
    parameters = StdioServerParameters(command=str(PYTHON), args=[str(SERVER)], cwd=str(ROOT))
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print("--- tools ---")
            print(f"count={len(tools.tools)}")
            print(", ".join(tool.name for tool in tools.tools))
            await call(session, "health_check")
            await call(session, "get_state")
            if "--enter-board" in sys.argv:
                entered = await call(session, "start_adventure")
                await anyio.sleep(2)
                state_after_menu = await session.call_tool("get_state", {})
                dialog = structured(state_after_menu).get("dialog")
                if isinstance(dialog, dict) and "continue" in dialog.get("buttons", []):
                    await call(session, "dialog_select", {"name": "continue"})
                    await anyio.sleep(2)
            if "--transition-test" in sys.argv:
                await call(session, "get_state")
                return
            # If this is an active board, exercise the requested harmless sequence.
            state_result = await session.call_tool("get_state", {})
            state = structured(state_result)
            if state.get("has_board") is True:
                if "--plant-test" in sys.argv:
                    board = state.get("board") if isinstance(state.get("board"), dict) else {}
                    if board.get("paused"):
                        await call(session, "resume")
                    cells_result = await call(session, "get_plantable_cells", {"packet_index": 1})
                    cells = structured(cells_result).get("valid_cells", [])
                    if isinstance(cells, list) and cells and isinstance(cells[0], list) and len(cells[0]) == 2:
                        await call(session, "plant", {"packet_index": 1, "row": cells[0][0], "col": cells[0][1]})
                    else:
                        print("\nKhông có valid_cells cho Sunflower; bỏ qua plant.")
                await call(session, "pause")
                await call(session, "step", {"ticks": 30})
                await call(session, "get_state")
                await call(session, "collect_all_now")
                if "--menu-409" in sys.argv:
                    await call(session, "back")
                    await call(session, "plant", {"packet_index": 1, "row": 1, "col": 0})
            else:
                print("\nKhông ở board; bỏ qua pause/step/plant/collect_all_now.")


if __name__ == "__main__":
    anyio.run(main)
