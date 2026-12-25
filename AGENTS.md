# Repository Guidelines

## Project Structure & Modules
- Core code lives in `src/wechat_mcp`:
  - `mcp_server.py`: `MCPServer` (`mcp 2.x`) entry point, cancellable worker-thread GUI serialization lock with queued progress heartbeats, server instructions, `ToolAnnotations`, and the 15 exposed MCP tools (`list_recent_chats`, `fetch_messages_by_chat`, `search_chat_messages`, `search_chat_history`, `get_chat_info`, `download_chat_media`, `read_chat_link`, `reply_to_messages_by_chat`, `forward_message_by_chat`, `edit_contact_info`, `edit_group_chat_info`, `add_contact_by_wechat_id`, `read_moments`, `interact_moment`, `publish_moment`).
  - `operation_monitor.py` & `tasks_extension.py`: `ContextVar`-bound `OperationMonitor` (`OperationCancelledError(BaseException)`, monotonic non-blocking `notifications/progress` pump, cooperative cancellation across GUI lock waits and multi-scroll Vision loops, and `uninterruptible_cleanup()` UI restoration shielding) plus the official SEP-2663 MCP Tasks extension (`io.modelcontextprotocol/tasks`: `tasks/get`, `tasks/cancel`, `tasks/update`, grace-window automatic task promotion via `WECHAT_MCP_TASK_GRACE_SECONDS`, bounded TTL task store, and Streamable HTTP `Mcp-Name` routing header validation).
  - `wechat_vision.py`: unclipped `CGRectNull` `CGWindow` capture with automatic `1.5s`-watchdog `/usr/sbin/screencapture -x -o -l` fallback (`WECHAT_MCP_CAPTURE_BACKEND`), `kCGWindowSharingState == 0` (`window_sharing_disabled`) and hidden/minimized/off-Space diagnostics, overlay/context-menu window discovery, Apple `Vision` Accurate OCR (with English refinement on Latin tokens, URL spans, and overlapping horizontal `ocr_region_banded` slicing for tall portrait windows), dynamic 2D layout detection, and multi-band row-profile scroll-shift estimation.
  - `wechat_input.py` & `wechat_errors.py`: background window-routed event delivery (`CGEventPostToPid` + `CGEventSetWindowLocation` + intent-driven per-window `SLPS` key focus + clipboard-free UTF-16 Unicode typing), typing-pause-aware `require_foreground_session` focus handoff/restore leases, and structured `WeChatOperationError` diagnostics.
  - `wechat_accessibility.py`: shared routed/HID `CGEvent` left/right mouse, keyboard, and pixel-scroll synthesis, lossless `NSPasteboard` restore, scroll-polarity/gain auto-calibration, active-chat/sidebar OCR discovery (including bounded background sidebar scroll lookup), and `Cmd+F` global search navigation.
  - `chat_title_utils.py`, `chat_history_dates.py`, `list_recent_chats_utils.py`, `fetch_messages_by_chat_utils.py`, `forwarded_messages_utils.py`, `forwarded_media_utils.py`, `read_chat_link_utils.py`, `voice_transcription_utils.py`, `search_chat_messages_utils.py`, `search_chat_history_utils.py`, `get_chat_info_utils.py`, `download_chat_media_utils.py`, `reply_to_messages_by_chat_utils.py`, `forward_message_by_chat_utils.py`, `edit_chat_info_utils.py`, `add_contact_by_wechat_id_utils.py`, `moments_vision.py`, `moments_navigation.py`, `moments_workflow.py`, `publish_moment_utils.py`: per-tool Vision/Accessibility workflows (emoji-OCR-tolerant chat title matching & pixel-edge verification, zero-click sidebar inbox triage with unread badge/red-tag detection & bounded scrolling, 2D bubble segmentation + group `sender_name` header attribution + `limit`/`offset` pagination + optional `expand_forwarded` `Chat History` / `Group Chat History` popup expansion with sub-item classification + optional `transcribe_voice` native WeChat `Audio to Text` voice transcription, read-only `SearchMsgWindow` local full-text chat history search with zero unread-badge side effects, per-chat `UniqueChatSearchMsgWindow` category tab (`files`, `media`, `links`, `music`, `mini_programs`, `channels`) & `Select send date` calendar filtering, read-only contact/group `Chat Info` drawer & profile card inspection, dual-channel main-chat & forwarded-bundle image/file attachment downloading via security-scoped clipboard & `NSSavePanel`, built-in `WeChat (Window)` rich `[Link]` URL & rendered article extraction across main chats and forwarded bundles, multi-bubble, quote-reply & local file/image IM sending, dry-run-gated `SessionPickerWindow` multi-recipient message/media/card forwarding, contact remark/description & group local-remark/alias editing, friend-request visual control inspection, global/contact/self Moments timeline & `Details` reading with dry-run-gated liking/unliking/commenting/replying, and text/image/video Moments publishing via `NSOpenPanel`).
  - `logging_config.py`: structured `stderr` + rotating file logging under `logs/` (configurable via `WECHAT_MCP_LOG_DIR`, falling back to `~/Library/Logs/wechat_mcp` when the working directory is read-only).
- Entry point is `wechat_mcp.mcp_server:main`, exposed as the `wechat-mcp` script.
- Agent plugin & skill distribution lives in `plugins/wechat-mcp/` (plus `.claude-plugin/marketplace.json` at the repository root):
  - `plugin.json` (Antigravity manifest), `.claude-plugin/plugin.json` (Claude Code manifest), `mcp_config.json` (shared `uvx` MCP server definition), and `skills/wechat/SKILL.md` (universal progressive-disclosure workflow skill for Claude Code, Codex, and Antigravity).
  - Validate edits to plugin metadata with `agy plugin validate --strict plugins/wechat-mcp` and `claude plugin validate --strict .`.

## Build, Run & Development
- Install dependencies: `uv sync` from the repository root (`mcp[cli] >= 2.3.0`, `pyobjc-framework-Cocoa >= 12.1`, `pyobjc-framework-Quartz >= 12.1`, `pyobjc-framework-Vision >= 12.1`, `pyobjc-framework-ApplicationServices >= 12.1`, `pillow >= 10.0.0`).
- Run the MCP server (stdio): `uv run wechat-mcp --transport stdio`.
- Run over HTTP/SSE: `uv run wechat-mcp --transport streamable-http --host 127.0.0.1 --port 8000` or `--transport sse`.
- Enable protocol debugging: `uv run wechat-mcp --mcp-debug --transport stdio`.

## Coding Style & Naming
- Python 3.12+, PEP 8 style, 4-space indentation, type hints where practical.
- Use `snake_case` for functions/variables, `PascalCase` for classes, and relative imports within `wechat_mcp`.
- Prefer structured logging via `logging_config.logger`; avoid `print` for runtime behavior.
- Keep functions small, with clear docstrings explaining interaction with macOS Vision, Quartz, and Accessibility APIs.

## Testing Guidelines
- Automated unit tests live under `tests/` (`test_*_unit.py`, `test_wechat_vision.py`, `test_navigation_and_reply.py`) using `pytest`.
- Name test files `test_*.py` and test functions `test_*`.
- Run tests with `uv run pytest`.
- Avoid hitting real WeChat windows, Screen Recording, or Accessibility APIs in unit tests; isolate them behind helper functions and use synthetic PIL images or fakes.

## Commit & Pull Request Guidelines
- Follow Conventional Commit style seen in history (e.g., `feat:`, `fix:`, `docs:`, `refactor(scope):`).
- Keep commits focused and descriptive; explain behavior changes, not just code moves.
- PRs should include: summary, motivation, how to reproduce/verify, and any macOS/WeChat version specifics.
- Attach relevant log snippets from `logs/wechat_mcp.log` when debugging Vision or Accessibility issues.

## Release Checklist
Releases use UTC date-based CalVer (`YYYY.M.D` with no leading zeros on month or day, e.g. `2026.12.22`, `2027.1.5`, and Git tag `vYYYY.M.D`; if a second hotfix release is ever needed on the same UTC date, append `.1`, `.2` as `YYYY.M.D.1`). Every new release (`vYYYY.M.D`) must complete all of the following steps in order:
1. **Version Bump, Docs & Validation**:
   - Bump the version across `pyproject.toml`, `src/wechat_mcp/mcp_server.py` (`_PACKAGE_VERSION` fallback), `plugins/wechat-mcp/plugin.json`, and `plugins/wechat-mcp/.claude-plugin/plugin.json`.
   - Run `uv sync` to update `uv.lock` (required because `.github/workflows/publish.yml` runs `uv sync --locked --dev`).
   - Ensure `README.md`, `docs/`, and `plugins/wechat-mcp/skills/wechat/SKILL.md` reflect all current tools, parameters, and capabilities.
   - Run `uv run pytest`, `agy plugin validate --strict plugins/wechat-mcp`, and `claude plugin validate --strict .`.
   - Commit the release prep (`chore(release): prepare vX.Y.Z release`) and push `master` to `origin`.
2. **GitHub Release & PyPI Release**:
   - Publish the GitHub Release via `gh release create vX.Y.Z --target master --title "vX.Y.Z — ..." --notes "..."`.
   - Publishing the GitHub Release triggers `.github/workflows/publish.yml`, which runs `pytest` on `macos-latest`, publishes `wechat-mcp-server==X.Y.Z` to PyPI (`https://pypi.org/project/wechat-mcp-server/`) via Trusted Publishing, signs wheels/sdists with Sigstore, and uploads release assets back to the GitHub Release.
   - Watch the workflow to completion (`gh run list --workflow=publish.yml` / `gh run watch`) and verify `X.Y.Z` is live on PyPI (`https://pypi.org/pypi/wechat-mcp-server/json`).
3. **GitHub Discussions Announcement**:
   - Post a release announcement in the **Announcements** category of `BiboyQG/WeChat-MCP` GitHub Discussions (`gh api graphql` `createDiscussion` mutation) summarizing highlights, upgrade commands (`pip install -U wechat-mcp-server` / `uvx`), and links to the GitHub Release and landing page.
4. **Landing Page Update (`gh-pages` → `https://banghaochi.com/WeChat-MCP/`)**:
   - Check out the `gh-pages` branch in a temporary `git worktree` (do not overwrite `master`).
   - Update `landing-page/index.html` and `landing-page/src/content/` (`site.ts` `VERSION` & overview copy, `tools.ts` tool specs, `setup.ts` version notes, and `changelog.ts` new release entry with the UTC PyPI upload date).
   - Build inside `landing-page/` (`npm ci && npm run build` and `npm run lint`), sync built static artifacts to the `gh-pages` root (`rm -rf assets index.html favicon.svg && cp -R landing-page/dist/* .`), commit (`docs(site): update landing page for vX.Y.Z`), push `origin gh-pages`, and remove the temporary worktree.

## Agent-Specific Instructions
- Keep diffs minimal and localized; avoid large refactors unless explicitly requested.
- Preserve existing logging, error handling, GUI mutual-exclusion locking, and transport behavior when extending features.
- Update `README.md`, `docs/`, and this file when adding new tools, transports, or configuration knobs.
