# macos-screen-mcp-ng

[![CI](https://github.com/photod/macos-screen-mcp-ng/actions/workflows/ci.yml/badge.svg)](https://github.com/photod/macos-screen-mcp-ng/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/macos-screen-mcp-ng.svg)](https://pypi.org/project/macos-screen-mcp-ng/)
[![Python](https://img.shields.io/pypi/pyversions/macos-screen-mcp-ng.svg)](https://pypi.org/project/macos-screen-mcp-ng/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A **stdio [Model Context Protocol](https://modelcontextprotocol.io) server** that lets an LLM **see** and **drive** specific macOS windows — capture screenshots, press keys, hold buttons, and click — restricted to an explicit, default-deny **allowlist** of windows.

Built for safely letting an agent play fantasy-console games (PICO-8 / FAKE-08), but useful for any "look at this window, then act on it" loop.

> **A security-hardened, independently-maintained fork of [`jhead/macos-screen-mcp`](https://github.com/jhead/macos-screen-mcp).** That upstream is an **unmaintained** proof-of-concept that ran an unauthenticated HTTP server on `0.0.0.0` with system-wide keystroke injection and no window allowlist. This fork is a ground-up rewrite — **stdio-only and deny-by-default** — and tracks its own releases (it does not depend on or push back to upstream). See [How this differs from the original](#how-this-differs-from-the-original) for a full before→after.

---

## Highlights

- 🔒 **Default-deny allowlist** — the server can see and touch *nothing* until you opt in specific windows.
- 🧱 **stdio only** — no open port, no CORS, no DNS-rebinding surface. Claude Code launches it on demand.
- 🎯 **Frontmost-required input** — keystrokes and clicks only fire when your allowed window is actually focused, so you can *watch* them land.
- 🖼️ **Inline screenshots** — returned as base64 MCP images; screen content is never written to disk.
- 🎮 **Game-ready input** — `press_key` with hold, window-relative mouse, and `run_actions` batching.
- 🪙 **Token-aware capture** — frames are de-Retina'd by default, with `native_grid`/`region`/`max_long_edge` sizing and per-window profiles.
- 🧾 **Audit log** — every action (allowed or denied) recorded as JSON lines.
- ✅ **Typed & tested** — `mypy --strict`, `ruff`, and a pytest suite covering the security gating.

---

## Quickstart

**End users** (macOS only) — install the published package, ideally isolated with [pipx](https://pipx.pypa.io):

```bash
pipx install macos-screen-mcp-ng     # or: pip install macos-screen-mcp-ng (in a venv)
macos-screen-mcp --doctor            # the installed console command
# register the console command with Claude Code:
claude mcp add macos-screen --scope user -- macos-screen-mcp
```

**From source** (development):

```bash
# 1. Install into an isolated venv
git clone https://github.com/photod/macos-screen-mcp-ng.git
cd macos-screen-mcp-ng
./run.sh setup                      # creates ~/.venvs/macos-screen + installs

# 2. Allow the windows you want (default-deny otherwise)
cp config.pico8.example.toml ~/.config/macos-screen-mcp/config.toml

# 3. Grant macOS permissions, then verify
./run.sh run -- --doctor            # or: ~/.venvs/macos-screen/bin/python -m macos_screen_mcp --doctor

# 4. Register with Claude Code
claude mcp add macos-screen --scope user -- \
  ~/.venvs/macos-screen/bin/python -m macos_screen_mcp
```

Restart Claude Code. Ask it to `list_windows` — your allowlisted windows show `can_capture: true` / `can_interact: true`.

---

## Permissions (macOS TCC)

The Python interpreter running the server needs, in **System Settings → Privacy & Security**:

| Permission | Needed for |
|------------|-----------|
| **Screen Recording** | `capture` |
| **Accessibility** | all keyboard + mouse tools |
| **Automation** | `focus` (it activates the app via an Apple Event; first use may prompt once) |

Check status any time:

```bash
~/.venvs/macos-screen/bin/python -m macos_screen_mcp --doctor
```
```
Screen Recording : True
Accessibility    : True
Automation       : True (focus; first check may prompt)
Secure Input     : False
Allowlist source : /Users/you/.config/macos-screen-mcp/config.toml
  capture rules  : 2
  interact rules : 2
```

> **Secure Input:** when a password field is focused anywhere, macOS blocks all synthetic keystrokes globally. The server detects this and returns a clear error instead of silently doing nothing.

---

## Allowlist configuration

Default-deny: with **no config file** (or no matching rule) the tool can see and touch nothing. Config is TOML, found via (first match wins):

1. `$MACOS_SCREEN_MCP_CONFIG`
2. `~/.config/macos-screen-mcp/config.toml`

```toml
# Two INDEPENDENT capability tiers:
#   [[capture]]   may be listed + screenshotted
#   [[interact]]  may receive keyboard/mouse  (also requires the window to be frontmost)
#
# owner = app/window-owner name, title = window title.
# Both are case-insensitive globs ("*" = anything). A rule with both requires BOTH.

[[capture]]
owner = "pico*8"          # matches PICO-8, pico8, Pico-8
[[interact]]
owner = "pico*8"

[[capture]]
owner = "fake*08"
[[interact]]
owner = "fake*08"
```

Run `list_windows` to discover the exact `owner` of a running app, then tighten the rule. Edit the file and call `reload_allowlist` (no restart needed).

More examples in [`config.example.toml`](config.example.toml).

---

## Tools

A lean surface of **11 tools** (consolidated for easy, reliable selection — even by smaller models):

| Tool | Tier | Description |
|------|------|-------------|
| `list_windows(include_system=False)` | read | on-screen windows + `can_capture`/`can_interact`; system chrome hidden, one compact payload |
| `find_window(query, search_in_owner=True)` | read | resolve one window by id or name/owner substring (+ size) |
| `capture(window_identifier, scale=0, max_long_edge=0, native_grid=0, resample="auto", region=None, if_changed=False, de_retina=True)` | capture | inline PNG, **de-Retina'd by default**; sizing/crop/change-skip options (see below) |
| `focus(window_identifier)` | interact | bring an allowed app to the front (via AppleScript — needs Automation) |
| `press_key(window_identifier, key, hold=0.0, modifiers=None)` | interact | tap (or `hold>0`) a named key (`z`, `left_arrow`, `return`, `f5`, …) |
| `type_text(window_identifier, text, delay=0.02)` | interact | Unicode into a **text field** (≤1000 chars, never echoed; not for game keys) |
| `click(window_identifier, x, y, button="left", count=1)` | interact | click; `count=2` for double-click |
| `drag(window_identifier, x1, y1, x2, y2, button="left")` | interact | press-move-release |
| `run_actions(window_identifier, steps, stop_on_error=True)` | interact | **batch** many actions in one call — fewer round-trips (see below) |
| `permissions()` | read | TCC (incl. Automation) + Secure Input + allowlist + audit-log path |
| `reload_allowlist()` | read | re-read the config from disk |

`press_key` absorbs the old `send_key`/`hold_key`/`press_button`; precise `key_down`/`key_up`/`move` live as **`run_actions` steps**.

**Input rules**
- Every interact tool requires the target window to be **frontmost** — call `focus` first, or you get a clear "not frontmost" refusal.
- Mouse `(x, y)` are **relative to the window's top-left** and validated against its bounds (out-of-bounds is refused, never clamped).
- Dangerous combos are refused, **including any superset**: **⌘Q, ⌘W, ⌘H, ⌘M, ⌘Tab, ⌘Space, ⌘⌥Esc, ⌃⌘Q** (so ⌘⇧Q is blocked too).

**Supported keys** — letters `a`–`z`, digits `0`–`9`, `return`, `tab`, `space`, `delete`, `escape`, the arrows, `f1`–`f20`, `home`/`end`/`page_up`/`page_down`/`forward_delete`, the numeric keypad (`keypad_0`–`keypad_9` + operators), and US-layout punctuation (`grave`/`backtick`, `minus`, `equal`, `comma`, …). **Modifiers** — `command`, `shift`, `control`, `option`. **Mouse buttons** — `left`, `right`, `middle`. (For arbitrary text use `type_text` — it's layout-independent.)

### Capture sizing (fewer tokens)

Screenshot token cost scales with **pixel dimensions**, so `capture` shrinks frames by default (de-Retina → logical resolution). Override per call, or set defaults per window in the allowlist:

- `native_grid=128` — snap to a pixel grid via integer ratio + nearest-neighbour: **lossless and crisp** for fantasy-console / pixel-art output.
- `region=[x,y,w,h]` — capture only a sub-rect (e.g. the game canvas) — usually the biggest saving.
- `max_long_edge=384` / `scale=0.5` — hard cap / simple shrink. `if_changed=true` returns a tiny `unchanged` marker for identical frames.

```toml
[[capture]]
owner = "pico*8"
native_grid = 128
resample = "nearest"
# region = [0, 24, 512, 512]   # crop to the canvas
```

### Batching with `run_actions`

Each tool call is a full model turn. `run_actions` chains a sequence in one call (and `wait`/`hold` let the app advance between observations):

```json
run_actions("PICO-8", [
  {"action": "focus"},
  {"action": "press_key", "key": "right_arrow", "hold": 0.5},
  {"action": "press_key", "key": "z"},
  {"action": "capture", "max_long_edge": 256}
])
```

Step actions: `focus`, `press_key`, `key_down`/`key_up`, `type` (text — note it's `type`, **not** `type_text`), `move`, `click`, `drag`, `wait`, `capture`. Each step is gated like its standalone equivalent and audited; held modifiers carry across steps; held keys are released at the end. Bounds: ≤32 steps, ≤4 captures, ≤30s total wait, ≤1000 typed chars. See [`SKILLS.md`](src/macos_screen_mcp/SKILLS.md) for the full agent guide — it ships **inside the package** and the server also serves it as an MCP resource (`guide://skills`).

---

## Example: playing PICO-8

```text
1. focus("PICO-8")
2. capture("PICO-8")                              # see the screen (auto-downscaled)
3. press_key("PICO-8", "right_arrow", hold=0.5)   # walk right for 0.5s
4. press_key("PICO-8", "z")                       # PICO-8's default jump key
5. capture("PICO-8")                              # see the result
```

…or the whole thing in one round-trip with `run_actions` (see [Batching](#batching-with-run_actions)).

The agent loops capture → decide → act. Because input is frontmost-gated and allowlisted, it can only ever drive PICO-8.

---

## Audit log

Every capture/input call — allowed *or* denied — appends a JSON line to
`~/.config/macos-screen-mcp/audit.log` (override with `$MACOS_SCREEN_MCP_AUDIT_LOG`).
Typed text is logged as a **character count only**, never the content.

```json
{"ts":"2026-06-14T12:00:01+00:00","tool":"click","owner":"PICO-8","window":"celeste","allowed":true,"x":10,"y":20,"button":"left","count":1}
{"ts":"2026-06-14T12:00:05+00:00","tool":"press_key","owner":"PICO-8","window":"celeste","allowed":false,"key":"z","reason":"'PICO-8' is not frontmost...","hint":"focus('PICO-8') then retry"}
```

---

## Security model

| Threat | Mitigation |
|--------|-----------|
| LAN attacker → keystroke RCE | **stdio only** — no socket exists |
| Browser/DNS-rebinding → localhost | no HTTP server, no CORS |
| Screenshot/keystroke of arbitrary apps | **default-deny allowlist**, two tiers |
| Keystrokes hitting the wrong window | **frontmost-required**, app-name verified before every send |
| Prompt-injection → destructive shortcut | **danger-combo blocklist** |
| Typing into a password field | **Secure Input detection** |
| Sensitive screen content on disk | **never persisted** (inline base64) |
| Mouse clicks outside the target | **window-relative coords, bounds-validated** |
| Runaway typing | **1000-char cap**, blocking work off the event loop |
| No accountability | **JSON audit log** of every action |

> **Note on targeting:** keystrokes are delivered via the system HID tap, so they reach the *focused* app. This server makes that honest by refusing unless your allowlisted target is frontmost — rather than silently posting to a PID. That trades a little convenience for a guarantee you can *see* every action land.

### Honest limitations

- **Frontmost is app-level.** The check verifies the *frontmost application* matches the allowlisted owner; a different window of the *same* app also satisfies it. Allowlist apps you trust as a whole.
- **The danger-combo blocklist is deliberately narrow** — only destructive/disruptive system shortcuts (⌘Q/W/H/M/Tab/Space, force-quit, lock, and any superset). Ordinary editing combos (⌘C/V/A/Z/F …) are **not** blocked; the allowlist (not the blocklist) is the security boundary.
- **HID injection is inherently best-effort within an action.** The frontmost check is a preflight; the OS could theoretically change focus between the events of a multi-event action (a drag, or per-character typing). The 1000-char cap and per-step re-gating bound the exposure.
- **Capture sizing is exact on integer Retina** (the common case). On fractional-HiDPI external monitors (e.g. 1.5×) a `region` crop can be off by a pixel.

---

## Debugging

```bash
# Log intended keystrokes WITHOUT sending them:
~/.venvs/macos-screen/bin/python -m macos_screen_mcp --dry-run --log-level info

# Inspect the live tool surface:
npx @modelcontextprotocol/inspector ~/.venvs/macos-screen/bin/python -m macos_screen_mcp
```

Logs go to **stderr** (stdout is the MCP channel).

---

## Development

```bash
./run.sh setup      # venv + editable install + dev tools
./run.sh test       # pytest + coverage
./run.sh lint       # ruff
./run.sh types      # mypy --strict
./run.sh check      # lint + types + test (pre-commit gate)
./run.sh config     # print resolved allowlist status
```

**Layout**

```
src/macos_screen_mcp/
  server.py            # MCP tools + run_actions, allowlist/frontmost gating, audit hooks
  allowlist.py         # default-deny TOML allowlist (capture / interact tiers + capture profiles)
  window_manager.py    # enumeration, capture (CoreGraphics + PIL), focus, TCC checks
  keyboard_manager.py  # CGEvent keyboard: named keys, Unicode text, danger blocklist
  mouse_manager.py     # CGEvent mouse: move / click / drag
  imaging.py           # pure render: de-Retina / scale / native_grid / region (+ BGRA decode)
  audit.py             # JSON-lines audit log (size-rotated)
  __main__.py          # stdio entrypoint, --doctor, --dry-run
  SKILLS.md            # agent usage guide (shipped in the package; served as guide://skills)
tests/                 # allowlist + gating + mouse/audit + imaging (macOS calls mocked)
```

---

## How this differs from the original

This is a hardened fork of [`jhead/macos-screen-mcp`](https://github.com/jhead/macos-screen-mcp) (published as `photod/macos-screen-mcp-ng`). The original is a proof-of-concept; this fork rebuilds it around a **deny-by-default security model** and adds game-grade input control.

| Aspect | Original `jhead/macos-screen-mcp` | This fork |
|--------|-----------------------------------|-----------|
| **Transport** | FastAPI + uvicorn **SSE on `0.0.0.0:8000`** | **stdio** — no socket |
| **Network exposure** | open to the LAN, `CORS: *`, **no auth** | none (nothing listens) |
| **Authorization** | **none** — any window | **default-deny allowlist**, capture/interact tiers |
| **Keystroke target** | system-wide (whatever is focused) | **frontmost-required**, verified before every send |
| **Dangerous shortcuts** | allowed (⌘Q, lock, force-quit…) | **blocklisted** |
| **Password fields** | keys silently dropped | **Secure Input detected** & reported |
| **Screenshots** | written to disk, served at `/screenshots` | **inline base64**, never persisted |
| **Typing** | US-QWERTY scancodes only | **full Unicode** (`CGEventKeyboardSetUnicodeString`) |
| **Retina capture** | right-edge garbage (`bytes_per_row` bug) | **fixed** (single-pass PIL decode) |
| **Mouse** | — | `click` / `drag`, bounds-validated (`move` as a `run_actions` step) |
| **Accountability** | — | **JSON audit log** of every action |
| **Diagnostics** | — | `--doctor`, `--dry-run`, `permissions` tool |
| **Quality** | — | pytest suite, `mypy --strict`, `ruff`, `run.sh` |
| **Dependencies** | incl. unused `python-jose` (CVEs), fastapi, uvicorn, numpy | **trimmed** to pyobjc + pillow + mcp |

**New capabilities** not in the original: `focus`, `press_key` (named keys + hold), `click`/`drag`, `run_actions` (batching), `permissions`, `reload_allowlist`, downscaling/region/`native_grid` capture sizing with per-window profiles, and a change-skip (`if_changed`).

---

## Contributing

Issues and PRs welcome. Before sending a PR, run the gate:

```bash
./run.sh check      # ruff + mypy --strict + pytest
./run.sh security   # bandit
```

Keep the surface generic (no app-specific logic in the tools), preserve the
default-deny + frontmost gating on every input path, and add tests for new
behavior (macOS calls are mocked).

---

## License

MIT — see [LICENSE](LICENSE). A fork of [`jhead/macos-screen-mcp`](https://github.com/jhead/macos-screen-mcp) (also MIT; original copyright retained in `LICENSE`).
