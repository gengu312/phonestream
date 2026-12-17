"""Thin stdio API. Blocking device sessions run outside the MCP event loop."""

import asyncio
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from .cli import invoke

mcp = FastMCP("PhoneStream", log_level="ERROR")


async def call(command, **options):
    return await asyncio.to_thread(invoke, command=command, **options)


@mcp.tool()
async def phone_doctor(device: str | None = None, fetch_server: bool = False) -> dict[str, Any]:
    """Inspect host and device dependencies. Download the verified server only on request."""
    return await call("doctor", device=device, fetch_server=fetch_server)


@mcp.tool()
async def phone_frame(device: str | None = None) -> dict[str, Any]:
    """Save a private screenshot locally. Coordinates refer to this frame's pixels."""
    return await call("frame", device=device)


@mcp.tool()
async def phone_ocr(device: str | None = None) -> dict[str, Any]:
    """Read visible text and bounds on the host."""
    return await call("ocr", device=device)


@mcp.tool()
async def phone_tree(device: str | None = None) -> dict[str, Any]:
    """Read non-password accessibility nodes."""
    return await call("tree", device=device)


@mcp.tool()
async def phone_wait_idle(device: str | None = None) -> dict[str, Any]:
    """Wait for two stable frames within the configured timeout."""
    return await call("wait-idle", device=device)


@mcp.tool()
async def phone_open_url(
    uri: str, device: str | None = None, auto_confirm: bool = False
) -> dict[str, Any]:
    """Open a supported Android VIEW URI subject to safety policy."""
    return await call("open-url", text=uri, device=device, auto_confirm=auto_confirm)


@mcp.tool()
async def phone_tap_text(
    text: str, device: str | None = None, auto_confirm: bool = False
) -> dict[str, Any]:
    """Tap a unique exact text match."""
    return await call("tap-text", text=text, device=device, auto_confirm=auto_confirm)


@mcp.tool()
async def phone_act(
    action: Literal["tap", "swipe", "type"],
    points: list[int] | None = None,
    text: str | None = None,
    device: str | None = None,
    auto_confirm: bool = False,
) -> dict[str, Any]:
    """Use [x,y] or [x1,y1,x2,y2] in frame pixels, or text to type. Red actions always pause."""
    if action == "type":
        return await call(action, text=text or "", device=device, auto_confirm=auto_confirm)
    return await call(action, points=points or [], device=device, auto_confirm=auto_confirm)


@mcp.tool()
async def phone_run(
    goal: str,
    device: str | None = None,
    profile: str | None = None,
    max_steps: int = 20,
    no_deeplink: bool = False,
    allow_cloud_sensitive: bool = False,
    auto_confirm: bool = False,
) -> dict[str, Any]:
    """Run an Android goal. Only enable cloud exceptions or yellow actions with user consent."""
    return await call(
        "run",
        goal=goal,
        device=device,
        profile=profile,
        max_steps=max_steps,
        no_deeplink=no_deeplink,
        allow_cloud_sensitive=allow_cloud_sensitive,
        auto_confirm=auto_confirm,
    )


@mcp.tool()
async def phone_resume(session_id: str, auto_confirm: bool = False) -> dict[str, Any]:
    """Resume after manual takeover or explicit yellow-action approval."""
    return await call("resume", session_id=session_id, auto_confirm=auto_confirm)


@mcp.tool()
async def phone_interrupt(session_id: str, goal: str | None = None) -> dict[str, Any]:
    """Interrupt a running session or replace its goal."""
    return await call("interrupt", session_id=session_id, goal=goal)


@mcp.tool()
async def phone_sessions() -> dict[str, Any]:
    """Find session IDs for interrupt and resume without revealing goals."""
    return await call("sessions")
