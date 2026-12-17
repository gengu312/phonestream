import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from phonestream import mcp_server


def test_stdio():
    async def run():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "phonestream.cli", "mcp"]
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert {
                "phone_" + n
                for n in (
                    "doctor",
                    "frame",
                    "tree",
                    "ocr",
                    "tap_text",
                    "open_url",
                    "wait_idle",
                    "run",
                    "resume",
                    "interrupt",
                    "act",
                )
            } <= {t.name for t in tools.tools}
            res = await session.call_tool("phone_interrupt", {"session_id": "../invalid"})
            assert res.structuredContent, res
            assert res.structuredContent["status"] == "failed"
            assert not res.isError

    asyncio.run(asyncio.wait_for(run(), 20))


def test_tool_mapping(monkeypatch):
    monkeypatch.setattr(mcp_server, "invoke", lambda **kw: kw)
    result = asyncio.run(mcp_server.phone_act("swipe", [1, 2, 3, 4]))
    assert result == dict(command="swipe", device=None, points=[1, 2, 3, 4], auto_confirm=False)
    goal = asyncio.run(mcp_server.phone_run("hello"))
    assert not goal["allow_cloud_sensitive"] and not goal["auto_confirm"]
