from __future__ import annotations

import time

from Quartz import (
    CGEventCreateKeyboardEvent,
    CGEventPost,
    CGEventSetFlags,
    kCGHIDEventTap,
)

from .logging_config import logger
from .wechat_accessibility import activate_wechat, click_screen_point, paste_text
from .wechat_vision import (
    Rect,
    capture_window,
    detect_main_window_layout,
    find_main_wechat_window,
)


def press_return() -> None:
    """Synthesize a Return key press."""
    keycode_return = 36
    event_down = CGEventCreateKeyboardEvent(None, keycode_return, True)
    CGEventSetFlags(event_down, 0)
    event_up = CGEventCreateKeyboardEvent(None, keycode_return, False)
    CGEventSetFlags(event_up, 0)
    CGEventPost(kCGHIDEventTap, event_down)
    CGEventPost(kCGHIDEventTap, event_up)


def compute_composer_input_point(composer_area: Rect) -> tuple[float, float]:
    """
    Compute a safe local click coordinate inside the composer text entry box.

    In WeChat 4.x, action icons (Emoji, Send File, Screenshot, Voice/Video Call)
    sit in a ~44pt strip along the bottom of composer_area while the text editor
    occupies the upper region right below the message divider.
    """
    local_x = composer_area.x + min(120.0, max(24.0, composer_area.width * 0.25))
    usable_text_height = max(20.0, composer_area.height - 48.0)
    local_y = composer_area.y + min(32.0, max(16.0, usable_text_height * 0.35))
    return (local_x, local_y)


def find_input_field() -> tuple[float, float]:
    """
    Locate the global screen coordinates of the chat composer input field
    across arbitrary window sizes and display positions.
    """
    pid = activate_wechat()
    main_win = find_main_wechat_window(pid)
    snapshot = capture_window(main_win)
    layout = detect_main_window_layout(snapshot.image_1x)
    if layout.composer_area is None:
        raise RuntimeError(
            "Could not detect an open WeChat chat composer area on screen"
        )

    local_x, local_y = compute_composer_input_point(layout.composer_area)
    return snapshot.to_screen_point(local_x, local_y)


def send_messages(messages: list[str]) -> list[str]:
    """
    Send one or more sequential chat bubbles in the currently open chat,
    focusing the composer input region once and pasting each non-empty string.
    """
    cleaned = [m for m in messages if isinstance(m, str) and m.strip()]
    if not cleaned:
        return []

    screen_x, screen_y = find_input_field()
    click_screen_point(screen_x, screen_y)
    time.sleep(0.1)

    for idx, text in enumerate(cleaned):
        logger.info("Sending message %d/%d (%d chars)", idx + 1, len(cleaned), len(text))
        paste_text(text, select_all=False)
        time.sleep(0.08)
        press_return()
        if idx + 1 < len(cleaned):
            time.sleep(0.22)

    logger.info("Sent %d message(s)", len(cleaned))
    return cleaned


def send_message(text: str) -> None:
    """
    Send a message in the currently open chat by clicking the dynamically
    detected composer text region, pasting via NSPasteboard, and pressing Return.
    """
    send_messages([text])
