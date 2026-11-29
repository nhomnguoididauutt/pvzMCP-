"""stdio smoke test, including raw JSON-RPC stdout and optional board step."""
from __future__ import annotations

import anyio
import json
import os
import subprocess
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
SERVER = ROOT / "pvz_mcp_server.py"


def structured(result: object) -> dict[str, object]:
    value = getattr(result, "structured_content", None)
    return value if isinstance(value, dict) else {}


def check_raw_stdout() -> None:
    env = os.environ.copy()
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    requests = [
        {"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"stdout-test","version":"1"}}},
        {"jsonrpc":"2.0","method":"notifications/initialized"},
        {"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}},
    ]
    raw = subprocess.run([str(PYTHON), str(SERVER)], input="\n".join(map(json.dumps, requests))+"\n", text=True, capture_output=True, cwd=ROOT, env=env, timeout=8)
    lines = [line for line in raw.stdout.splitlines() if line.strip()]
    messages = [json.loads(line) for line in lines]
    assert messages and all(isinstance(x, dict) and x.get("jsonrpc") == "2.0" for x in messages), raw.stdout
    print(f"RAW_STDOUT_JSONRPC_ONLY=true lines={len(lines)} stderr_bytes={len(raw.stderr.encode('utf-8'))}")


async def main() -> None:
    check_raw_stdout()
    params = StdioServerParameters(command=str(PYTHON), args=[str(SERVER)], cwd=str(ROOT), env={"PYTHONUTF8":"1","PYTHONIOENCODING":"utf-8"})
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            names = [tool.name for tool in tools]
            assert len(names) == len(set(names))
            assert all(name.startswith("pvz_") for name in names)
            for item in tools:
                schema = json.dumps(item.inputSchema)
                assert "anyOf" not in schema and "null" not in schema, (item.name, schema)
            print(f"TOOL_COUNT={len(names)}")
            print("TOOLS=" + ",".join(names))
            print("SCHEMA_SIMPLE=true")
            for name in ("pvz_health_check", "pvz_get_state"):
                result = structured(await session.call_tool(name, {}))
                print(name.upper() + "=" + json.dumps(result, ensure_ascii=False, separators=(",", ":")))
            if "--board" in sys.argv:
                state = structured(await session.call_tool("pvz_get_state", {}))
                if state.get("has_board") is True:
                    result = structured(await session.call_tool("pvz_step", {"ticks":30,"with_state":True}))
                    print("PVZ_STEP=" + json.dumps(result, ensure_ascii=False, separators=(",", ":")))
                else:
                    print("PVZ_STEP_SKIPPED=no board")


if __name__ == "__main__":
    anyio.run(main)
