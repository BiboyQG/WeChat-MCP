from __future__ import annotations

import atexit
import os
import shutil
import tempfile

# Redirect WECHAT_MCP_LOG_DIR to an isolated temporary directory before any
# wechat_mcp module is imported so running pytest never creates or pollutes
# ./logs/wechat_mcp.log in the repository working tree.
if "WECHAT_MCP_LOG_DIR" not in os.environ:
    _PYTEST_LOG_DIR = tempfile.mkdtemp(prefix="wechat_mcp_pytest_")
    os.environ["WECHAT_MCP_LOG_DIR"] = _PYTEST_LOG_DIR
    atexit.register(shutil.rmtree, _PYTEST_LOG_DIR, ignore_errors=True)

import mcp.client.stdio as _mcp_stdio

# Forward WECHAT_MCP_LOG_DIR through MCP's stdio subprocess env allowlist so
# StdioServerParameters child server tests also log into the isolated temp dir.
if "WECHAT_MCP_LOG_DIR" not in _mcp_stdio.DEFAULT_INHERITED_ENV_VARS:
    _mcp_stdio.DEFAULT_INHERITED_ENV_VARS.append("WECHAT_MCP_LOG_DIR")

from PIL import Image, ImageDraw

from wechat_mcp.wechat_vision import Rect, WindowSnapshot


def make_snapshot(
    image_1x: Image.Image,
    bounds: Rect | None = None,
    *,
    window_id: int = 1,
    title: str = "Weixin",
    x: float = 0.0,
    y: float = 0.0,
) -> WindowSnapshot:
    """
    Build a synthetic `WindowSnapshot` wrapping a 1x logical-point PIL image.

    When `bounds` is omitted, defaults to `(x, y, image_1x.width, image_1x.height)`.
    """
    if bounds is None:
        width, height = image_1x.size
        bounds = Rect(x, y, float(width), float(height))
    return WindowSnapshot(
        window_id=window_id,
        title=title,
        bounds=bounds,
        cg_image=None,
        image_1x=image_1x,
    )


def paint_text_box(
    img: Image.Image,
    rect: Rect,
    color: tuple[int, int, int],
) -> None:
    """
    Fill `rect` on a synthetic PIL window image to simulate rendered glyph strokes.
    """
    draw = ImageDraw.Draw(img)
    draw.rectangle(
        (int(rect.x), int(rect.y), int(rect.right), int(rect.bottom)),
        fill=color,
    )
