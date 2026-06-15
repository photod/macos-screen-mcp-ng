# Lessons learned — building a hardened macOS-control MCP server

Notes worth keeping from turning a proof-of-concept into `macos-screen-mcp-ng` v1.0.0.

## macOS automation
- **A background helper can't bring another app to the front** with
  `NSRunningApplication.activateWithOptions_` or the Accessibility
  `kAXFrontmostAttribute` on recent macOS — both return success and silently
  no-op. The mechanism that *works* from a non-GUI process is an **AppleScript
  `activate` Apple Event** (needs the **Automation** TCC grant). Lesson: confirm
  the side effect (poll the frontmost PID) and **return an honest failure**
  instead of a hopeful `ok: true`.
- **Retina capture:** `CGWindowListCreateImage` includes the window drop-shadow,
  which inflates `pixels/logical-points` past the true backing scale. Pass
  `kCGWindowImageBoundsIgnoreFraming` so the dimensions match the logical bounds;
  decode BGRA→RGBA honoring the row stride (the upstream right-edge-garbage bug).

## Tokens & latency for LLM-driven loops
- **Screenshot token cost is driven by pixel dimensions, not base64 bytes**, for
  clients that pass image blocks as image parts (Claude ≈ `w·h/750`). Other
  clients differ wildly — OpenAI bills by 512px tiles, Gemini is ~flat, and a
  base64-into-text bridge charges per character. So: cut *pixels* (de-Retina
  default, `native_grid` snap for pixel art, `region` crop, `max_long_edge`), and
  keep the long edge ≤512 to stay cheap across clients.
- **Latency is dominated by model inference, not transport.** Streaming frames or
  a WebSocket side-channel don't help an agent that only decides between turns.
  The real levers are **fewer round-trips** (a batch tool) and **timed open-loop
  macros** (hold/wait steps that let the app advance between observations).

## Security model
- **Match danger-combos by superset**, not exact set — otherwise an extra
  modifier (⌘⇧Q) walks right past a ⌘Q block.
- **A batch tool must reuse the exact same gated primitives** as the single-shot
  tools (allowlist + frontmost + Secure-Input + danger-combo), re-checked per
  step and audited individually — never shortcut to the manager layer.
- **Track held keys across batch steps**: `key_down(command)`+`key_down(q)` can
  assemble ⌘Q across steps; right-hand modifier keycodes must canonicalize to
  their base. Release held keys in a `finally` so a mid-batch failure can't leave
  a modifier stuck.

## Tool-surface design for (small) models
- Fewer, **flat, non-overlapping** tools beat a modal mega-tool; keep one **power
  tool** (batch) for capable models. Merge "same verb + a param" (tap/hold), not
  distinct verbs.
- A cold model **never sees your README or SKILLS.md** — only the server
  `instructions`, the tool schemas, and tool results. So make those
  self-sufficient: a compact resident `instructions` string, **schema enums** for
  valid values, **`hint`s on errors**, and ship the guide as an MCP **resource**
  (a resource costs no standing tool-context; a `help()` tool would).

## Packaging (hatchling / PyPI)
- **`force-include` of repo-root files into the package dir breaks editable
  installs** — it materializes them into `site-packages` and shadows the `-e`
  source as a namespace package. Put shipped data files (e.g. `SKILLS.md`)
  **inside** the package dir instead.
- When the **dist name differs from the import name**, set
  `[tool.hatch.build.targets.wheel] packages = ["src/<pkg>"]` explicitly.
- Mark platform-only deps (`pyobjc`) with `; sys_platform == 'darwin'`; cap an SDK
  that breaks across minors (`mcp<2`); `twine check` is purely local (no upload).
- **Trusted Publishing (OIDC)** beats API tokens; gate the publish job behind a
  repo variable so re-tags don't fail before the publisher is registered.

## Git / GitHub
- **A GitHub fork shares its object store with the parent**: anything you push is
  reachable from upstream (`/commit/<sha>`) and effectively permanent — even after
  deleting the fork. For an independent derivative of unmaintained MIT code, a
  **standalone repo** (own object store, clean identity, PRs to you) is correct;
  the fork mechanism is for contributing back.
- **Per-directory identity:** `includeIf "gitdir:~/gh/"` in `~/.gitconfig` keeps a
  work email as the global default while public repos under `~/gh/` use a personal
  (ideally `@users.noreply.github.com`) identity — so a work email never leaks
  into public history.

## Process
- **Independent review backends catch different things** — and aren't infallible.
  Verify suggestions: one reviewer's proposed wait-budget test was wrong because
  it ignored the per-step clamp. Treat AI review as high-signal input, not gospel.
