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

# Sanitize inherited shell WECHAT_MCP_DELIVERY_MODE so unit tests run deterministically
# under the default 'auto' mode unless an individual test overrides it explicitly.
os.environ.pop("WECHAT_MCP_DELIVERY_MODE", None)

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


def make_dark_wechat_window(
    width: int,
    height: int,
    nav_x: int = 60,
    sidebar_x: int = 300,
    header_y: int | None = 51,
    composer_y: int | None = None,
    with_bubbles: bool = False,
) -> Image.Image:
    """Synthesize a Dark Mode WeChat 4.x 3-pane window at arbitrary resolution and splitter layout."""
    img = Image.new("RGB", (width, height), (30, 30, 31))
    draw = ImageDraw.Draw(img)

    # Left navigation rail
    draw.rectangle((0, 0, nav_x - 1, height - 1), fill=(69, 69, 71))
    # Session list sidebar + 1px splitter
    draw.rectangle((nav_x, 0, sidebar_x - 1, height - 1), fill=(47, 47, 48))
    draw.line((sidebar_x, 0, sidebar_x, height - 1), fill=(32, 32, 33))

    # Search bar pill in top sidebar
    draw.rectangle((nav_x, 0, sidebar_x - 1, 51), fill=(59, 59, 61))
    draw.rectangle(
        (nav_x + 12, 16, max(nav_x + 24, sidebar_x - 45), 39), fill=(69, 69, 71)
    )

    if header_y is not None and composer_y is not None:
        # Header bottom 1px hairline
        draw.line((sidebar_x + 1, header_y, width - 1, header_y), fill=(37, 37, 38))
        # Composer top 2px hairline + bottom status hairline near H-14
        draw.line((sidebar_x + 1, composer_y, width - 1, composer_y), fill=(41, 41, 42))
        draw.line(
            (sidebar_x + 1, composer_y + 1, width - 1, composer_y + 1),
            fill=(43, 43, 44),
        )
        draw.line(
            (sidebar_x + 1, height - 14, width - 1, height - 14),
            fill=(41, 41, 42),
        )

        if with_bubbles and composer_y - header_y > 240:
            # Draw left-aligned OTHER avatars/bubbles to verify they don't fool sidebar_x
            y_cursor = header_y + 30
            while y_cursor + 50 < composer_y - 20:
                draw.rectangle(
                    (sidebar_x + 20, y_cursor, sidebar_x + 56, y_cursor + 36),
                    fill=(90, 120, 160),
                )
                draw.rectangle(
                    (
                        sidebar_x + 68,
                        y_cursor,
                        min(width - 60, sidebar_x + 260),
                        y_cursor + 42,
                    ),
                    fill=(47, 47, 48),
                )
                y_cursor += 95

    return img
