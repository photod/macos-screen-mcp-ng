# Changelog

All notable changes to **macos-screen-mcp-ng** are documented here. Versioning is
semantic; `1.0.0` is the first public release of this fork. (It is a security
hardened rewrite of [`jhead/macos-screen-mcp`](https://github.com/jhead/macos-screen-mcp);
see that repository for its pre-fork history.)

## [1.0.0] - 2026-06-15

First public release — a **stdio, deny-by-default MCP server** for seeing and
driving allowlisted macOS windows, rebuilt from the upstream HTTP/SSE
proof-of-concept.

### Security / hardening (vs. upstream)

- **stdio only** — no socket, CORS, or DNS-rebinding surface (upstream ran
  FastAPI/uvicorn SSE on `0.0.0.0:8000` unauthenticated).
- **Default-deny TOML allowlist** with independent `capture` / `interact` tiers
  and optional per-window capture profiles.
- Input requires the target window **frontmost**; **danger-combo blocklist**
  (superset match: ⌘Q/W/H/M/Tab/Space, ⌘⌥Esc, ⌃⌘Q); **Secure-Input** detection;
  size-rotated **JSON-lines audit log** of every action.
- Screenshots are **inline base64, never persisted**. Dependencies trimmed to
  pyobjc + pillow + mcp (dropped fastapi, uvicorn, numpy, and the unused
  `python-jose`).

### Tools (11)

`list_windows`, `find_window`, `capture`, `focus`, `press_key`, `type_text`,
`click`, `drag`, `run_actions`, `permissions`, `reload_allowlist`.

- `press_key` taps or holds any named key; `run_actions` batches a whole
  sequence in one round-trip (`key_down`/`key_up`/`move` are batch steps).
- `capture` **de-Retinas by default** with `scale` / `max_long_edge` /
  `native_grid` (lossless integer-snap for pixel art) / `region` crop /
  `if_changed` (returns a small marker instead of an identical frame).
- `list_windows` returns one compact payload and hides system chrome; tools are
  self-describing (schema enums, error `hint`s) and the server `instructions`
  let a cold model operate it without external docs.

### Notable correctness fixes (vs. upstream)

- **`focus` actually activates** the window (AppleScript Apple Event confirmed by
  polling the frontmost pid; needs a one-time Automation grant) instead of
  silently no-opping.
- **Retina capture is correct** — `kCGWindowImageBoundsIgnoreFraming` plus a
  unit-tested BGRA decode fix the upstream right-edge garbage.
- `run_actions` has a cross-step danger-combo guard (incl. right-hand
  modifiers), releases held keys on exit, and bounds steps / captures / wait /
  typed chars.

### Tooling & docs

- `mypy --strict`, `ruff`, `bandit`, and a `pytest` suite (mocked macOS calls);
  `run.sh` entry point; `--doctor` / `--dry-run` diagnostics.
- `SKILLS.md` agent guide ships **inside the package** and is served as an MCP
  resource (`guide://skills`).

---

Forked from [`jhead/macos-screen-mcp`](https://github.com/jhead/macos-screen-mcp)
(MIT). The upstream proof-of-concept exposed an unauthenticated HTTP/SSE server
on `0.0.0.0` with system-wide keystroke injection and no allowlist; this fork is
a ground-up security rewrite. See the upstream repository for its pre-fork
changelog.
