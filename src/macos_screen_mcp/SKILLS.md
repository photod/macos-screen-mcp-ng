# Skill: driving a macOS window with macos-screen-mcp

This is an operator/agent guide for using the **macos-screen-mcp-ng** MCP server
effectively — how to see and drive an allowlisted macOS window (e.g. PICO-8) in
a tight capture → decide → act loop, while spending the fewest tokens and
round-trips.

> Security model in one line: **stdio only, default-deny allowlist, input only
> when the target is frontmost, dangerous shortcuts blocked, screenshots never
> persisted, every action audited.** You can only ever touch windows you opted
> in via the TOML allowlist.

## Setup (once)

1. Install + venv: `./run.sh setup` (creates `~/.venvs/macos-screen`).
2. Allow the windows you want — copy an example and edit:
   `cp config.pico8.example.toml ~/.config/macos-screen-mcp/config.toml`
3. Grant macOS permissions to the server's Python, then verify:
   `~/.venvs/macos-screen/bin/python -m macos_screen_mcp --doctor`
   - **Screen Recording** → `capture`
   - **Accessibility** → keyboard/mouse
   - **Automation** → `focus` (AppleScript activation; first use may prompt once)
4. Register: `claude mcp add macos-screen --scope user -- ~/.venvs/macos-screen/bin/python -m macos_screen_mcp`

## The tools (11)

| Tool | Use |
|------|-----|
| `list_windows(include_system=False)` | discover windows (system chrome hidden); one compact payload |
| `find_window(query, search_in_owner=True)` | resolve ONE window by name/owner/id (+ permissions, size). Prefer this over re-listing. |
| `capture(window, …)` | screenshot as inline PNG (downscaled by default) |
| `focus(window)` | bring the window frontmost (required before input) |
| `press_key(window, key, hold=0, modifiers=None)` | one key by name (`z`, `left_arrow`, `return`, `f5`, …); `hold>0` to hold |
| `type_text(window, text)` | type Unicode into a **text field** (NOT for game controls — see below) |
| `click(window, x, y, …)` / `drag(window, x1,y1,x2,y2)` | window-relative mouse |
| `run_actions(window, steps)` | **batch** many actions in one call (see Efficiency) |
| `permissions()` / `reload_allowlist()` | diagnostics / re-read the allowlist after editing |

## The loop

```
1. focus("PICO-8")
2. capture("PICO-8")                          # see the screen
3. press_key("PICO-8", "right_arrow", hold=0.5)   # act
4. capture("PICO-8")                          # see the result
```

Input is **frontmost-gated**: if you skip `focus` (or the user clicks away) you
get a clear "not frontmost" refusal rather than keystrokes going somewhere else.

## Efficiency — spend fewer tokens and turns

**1. Batch with `run_actions`.** Each separate tool call is a full model turn
(seconds of inference). Collapse a sequence into one call:

```json
run_actions("PICO-8", [
  {"action": "focus"},
  {"action": "press_key", "key": "right_arrow", "hold": 0.5},
  {"action": "press_key", "key": "z"},
  {"action": "wait", "seconds": 1.0},
  {"action": "capture", "max_long_edge": 256}
])
```

`wait`/`hold` let the game advance in real time *between* observations, so you
"play" in bursts instead of frame-by-frame. End a batch with one `capture`.
Step actions: `focus`, `press_key`, `key_down`/`key_up`, `type` (text — note
it's `type`, **not** `type_text`), `move`, `click`, `drag`, `wait`, `capture`.

**2. Make screenshots small.** Token cost scales with **pixel dimensions**, so
shrink the frame:
- `native_grid: 128` — crisp, lossless for pixel-art/fantasy-console output.
- `region: [x, y, w, h]` — capture **only the canvas** (skip title bar/chrome).
  This is usually the *biggest* saving.
- `max_long_edge: 384` or `scale: 0.5` — a hard cap / simple shrink.
- Best: set these once per app as a **capture profile** in the allowlist so you
  never pass sizing args:
  ```toml
  [[capture]]
  owner = "pico*8"
  native_grid = 128
  resample = "nearest"
  # region = [0, 24, 512, 512]   # crop to the canvas if you know the layout
  ```

**3. Skip idle frames.** `capture(window, if_changed=true)` returns a tiny
`{"unchanged": true, "unchanged_for": N}` marker instead of an identical image —
use `unchanged_for` to detect a stuck loop and stop.

**4. Use `find_window`, not repeated `list_windows`.** Once you know the target,
address it by name; don't re-enumerate every loop.

> Token note: the "pixels, not bytes" rule is exact for **Claude** clients
> (≈ w·h/750 tokens). OpenAI bills by 512px tiles and Gemini is roughly flat, so
> for any client keep the long edge ≤ 512 to stay cheap; smaller PNGs also cut
> latency and base64 size for local models.

## Gotchas

- **`type_text` is for text fields, not game input.** It posts Unicode via the
  input-method path; games that read raw key codes won't see it. For individual
  keys / game controls always use `press_key` (named keys).
- **Dangerous combos are refused** (⌘Q/⌘W/⌘H/⌘M/⌘Tab/⌘Space/⌘⌥Esc/⌃⌘Q), including
  any superset (⌘⇧Q is still blocked). You can't quit/hide/switch the app.
- **Secure Input**: if a password field is focused anywhere, macOS blocks all
  synthetic keys — you'll get a clear error. Move focus off the field.
- **`focus` returns `ok:false`?** Grant Automation permission to the server's
  Python (System Settings → Privacy & Security → Automation), or click the
  window once manually.
- **`capture` fails?** Check `permissions()` — Screen Recording is likely off.
- Coordinates are **relative to the window's top-left** and bounds-validated
  (out-of-bounds is refused, never clamped).
