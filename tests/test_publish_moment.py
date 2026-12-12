from __future__ import annotations

from wechat_mcp.publish_moment_utils import publish_moment


def main() -> None:
    """
    Manual invocation helper for publish_moment.

    Run via:
        uv run python -m tests.test_publish_moment
    """
    content = "今天吃了好吃的午餐！🍜🍣🍰 "
    result = publish_moment(content=content, media_paths=None, publish=False)
    print(result)


if __name__ == "__main__":
    main()
