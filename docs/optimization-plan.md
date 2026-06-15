# macos-screen-mcp — Optimization & Hardening Plan

**Status:** ✅ implemented (June 2026) — this is the original design record that
fed the multi-agent review (codex/kimi/qwen/minimax). The shipped behaviour and
final tool surface are described in `CHANGELOG.md` ([Unreleased]), `README.md`
and `SKILLS.md`; this file is kept for the rationale, rejected alternatives, and
reviewer questions.

**Original status when written:** in progress (June 2026). This document is the design record for a
round of improvements to the hardened stdio MCP server. It is also the input
for external review (cody, kimi): **we want adversarial feedback and new ideas**,
especially on the token/latency model, the screenshot-resolution strategy, the
batch-tool security model, and packaging.

## Context

`macos-screen-mcp` is a security-hardened fork of `jhead/macos-screen-mcp`,
published as `photod/macos-screen-mcp-ng`. It is a **stdio** MCP server (no
network) that screenshots and sends keyboard/mouse to **allowlisted** macOS
windows. Primary use case: letting an LLM agent see and drive fantasy-console
games (PICO-8 / FAKE-08) in a capture→decide→act loop.

Core security model (must be preserved by every change below):
- stdio only (no socket / CORS / DNS-rebinding surface)
- default-deny TOML allowlist, independent `capture` and `interact` tiers
- input requires the target window to be **frontmost** (HID tap honesty)
- danger-combo blocklist (⌘Q/⌘W/⌘Space/⌘⌥Esc/⌃⌘Q)
- Secure-Input detection; screenshots inline base64, never persisted
- JSON-lines audit log of every action (allowed or denied)

Quality gates: `ruff`, `mypy --strict`, `pytest`, `bandit`. TDD expected.

## Why this round

Two motivations:
1. **Correctness bugs found during live testing** (see #1, #3).
2. **Token + latency efficiency.** The agentic loop is expensive. We profiled
   the LLM-facing surface and found two dominant costs and one structural one:
   - **Screenshots**: token cost ≈ `(w×h)/750`. Default capture is full native
     Retina (~1040² ≈ ~1440 tokens/frame); paid every loop iteration.
   - **`list_windows`**: returned as `list[dict]` → one pretty-printed JSON block
     per window (~70 on a real desktop, ~80% system chrome) ≈ ~5,000 tokens/call.
   - **Round-trips**: each tool call is a full model turn (seconds of inference +
     fresh reasoning). The README's PICO-8 example is 5 calls = 5 turns.

### Key framing decisions (validated, open to challenge)
- **For a Claude client, screenshot token cost is driven by pixel dimensions,
  not base64 byte size.** Image blocks bill ~`(w×h)/750`. So to cut *tokens*,
  cut *pixels* (or skip the frame). PNG optimization / quantization / WebP help
  *bandwidth/latency*, not token count. **Reviewers: is this correct for the
  clients we care about? Any client that counts base64 chars as tokens?**
- **Latency is dominated by LLM inference**, not transport (stdio IPC is sub-ms).
  Therefore: streaming frames mid-tool-call is pointless (nothing consumes them
  until the next turn), and a WebSocket "second channel" only helps *human*
  live-viewing/debugging — it must never be added to the hardened stdio path.
  The only real latency levers are **fewer round-trips** (batch tool) and
  **timed open-loop macros** (hold/wait steps that let the game advance in real
  time between observations). **Reviewers: poke holes in this.**

## Work items

### #A — Version accuracy ✅ DONE (committed)
FastMCP has no `version` param and reported the mcp SDK version (1.27.2). Now
derive from `importlib.metadata` and set `mcp._mcp_server.version`. Server
advertises `v2.0.0`.

### #1 — Automation TCC status ✅ DONE (uncommitted)
`focus_window` now depends on the Automation grant (it activates via AppleScript
Apple Events — the only method that works from a background process; see prior
fix). Added `automation_allowed()` best-effort probe (NSAppleScript no-op to
System Events, classify `errAEEventNotPermitted -1743`) surfaced in
`permissions()` and `--doctor`. Caveat: first probe may raise a one-time prompt.

### #5 — Pyright config ✅ DONE (uncommitted)
`pyrightconfig.json` silences unresolved-import noise from stub-less native deps
(pyobjc/PIL); `mypy --strict` remains the authoritative type gate.

### #2 — Compact `list_windows` (pending)
- Return a single `dict` (one JSON block), not `list[dict]` (N blocks).
- Filter system windows by `kCGWindowLayer != 0` + owner denylist (Control
  Centre, Window Server, Dock, Notification Centre, …); `include_system=True`
  opt-in. Report a `hidden_system` count.
- Drop the per-window `note` (the booleans suffice; keep "how to allow" in
  `find_window`/`permissions`, emitted once).
- Steer agents to `find_window` for targeting via the FastMCP `instructions`.
- Expected: ~5,000 → ~200 tokens.

### #3 — Screenshot resolution control + capture profiles + unchanged-skip (pending)
Three ways to specify size (all valid, different workloads):
1. `scale` (0<scale≤1) — "just halve it".
2. `max_long_edge` (px) — hard token ceiling.
3. `native_grid` (e.g. 128) — snap to the app's logical pixel grid via integer
   ratio + **NEAREST** point-sampling; lossless for integer-upscaled pixel art
   (PICO-8). Requires cropping the letterbox first.

The resampling **filter** is the hard part and is workload-dependent:
- pixel art / emulators → NEAREST, snapped to integer ratio
- general UI → de-Retina (÷ backing scale), LANCZOS/AREA
- text/code → legibility floor (don't shrink too far), LANCZOS
- photo/video → AREA (box average) to avoid moiré

Design:
- **Smart default**: auto de-Retina to logical resolution (÷ backing scale,
  computed as physical_px_width / bounds_width) with AREA. ~4× token cut,
  near-lossless, zero params.
- **Per-allowlist capture profiles**: extend `[[capture]]` rules with optional
  `native_grid` / `resample` / `scale` / `max_long_edge`. So a PICO-8 rule
  yields a crisp 128² (~22 tokens) automatically, no per-call args.
- **Per-call overrides**: `scale` XOR `max_long_edge`, plus `resample`
  (`auto`/`nearest`/`smooth`). Precedence: call args > profile > smart default.
- **Unchanged-frame skip** (opt-in `if_changed=true`): hash the rendered PNG per
  window; if identical to the previous capture, return a tiny text marker
  instead of an image (~350 → ~5 tokens on idle/menu screens).
- **Do NOT auto-detect pixel art** from pixels — fiddly and misfires. Carry the
  hint in the allowlist profile.

TDD: synthetic integer-upscaled buffers prove nearest-snap is lossless; add the
Retina `bytes_per_row` reshape regression test (#4 — currently untested, and it
is the headline fix vs. upstream).

**Reviewers: best knobs/defaults? Is per-allowlist profile the right home for
the strategy? Letterbox-crop heuristics? Risk of the unchanged-skip hash on
animated-but-static-looking frames?**

### #4 — Coverage on pure logic (folded into #3)
window/keyboard/mouse managers sit at 19–32%. Add unit tests for the reshape
(injected padded BGRA buffer), the resize/snap math, key/coord validation.

### #E (#4 in tasks) — `run_actions` batch tool (pending)
Thin sequencer over existing tools in one call:
```
run_actions("PICO-8", [
  {"focus": true},
  {"press": "right", "hold": 0.5},
  {"press": "o"},
  {"wait": 1.0},
  {"capture": {"max_long_edge": 256}}
])
```
- Supported steps: focus, key/key_down/key_up, hold_key, press, type, move,
  click, drag, wait, capture.
- **Security (non-negotiable): each step runs through the SAME gates**
  (allowlist, frontmost, danger-combo, Secure-Input) and is audited
  individually. The batch is sugar over the gates, never a bypass.
- **stop-on-first-failure** (return failing index + reason).
- **Bounded** (≤32 steps) — same "no runaway input" philosophy as the 1000-char
  cap. Captures bounded/controlled so image tokens don't stack.
- Returns an **array** (status dicts + Image blocks) — the natural shape.
- Subsumes the `capture_after` idea (a trailing capture step).

**Reviewers: failure semantics (stop vs continue vs rollback)? Step-count and
per-call capture caps? Any way the batch could escape gating or the audit trail?
Should `wait` be capped? Schema ergonomics for the model?**

### Rejected / deprioritized (challenge these)
- Custom wire protocol / binary encoding (MessagePack/protobuf): zero token
  benefit (model sees decoded content); loses MCP ecosystem. **No.**
- Terse input DSL (e.g. `"R0.5 O C256"`): compresses cheap input side only; new
  language to learn; low ROI vs. named-step array. **Skip.**
- MCP streaming / WS second channel for latency: doesn't help (see framing).
  WS only for human observability, off the hardened path. **No.**

### #6 — SKILLS.md + packaging (pending)
- Author a first-class `SKILLS.md` (agent-facing usage guide: setup, allowlist,
  the capture→decide→act loop, run_actions, token/latency best practices,
  troubleshooting). Ship it in wheel/sdist as package data; reference from README.
- Verify packaging is first-class: pyproject metadata (classifiers, urls,
  keywords), console entry point, package-data inclusion, README rendering;
  build sdist+wheel, inspect, install into a clean venv, smoke-test.

### #8 — README + CHANGELOG accuracy (pending)
Document all new behavior; reconcile CHANGELOG into a proper `[2.0.0]` section
(the current `[Unreleased]` describes the upstream PoC that 2.0.0 removed).
Flag the new default capture size so it is not a silent behavior change.

## Verification plan
- `./run.sh check` (ruff + mypy --strict + pytest) green; bandit clean.
- Live: `scripts/smoke_mcp.py` (handshake, read-only tools) and
  `scripts/drive_pico8.py` (focus → key → screenshot → mouse) against a running
  PICO-8; confirm token sizes drop (compare image dims, list_windows length).
- New unit tests for reshape, resize/snap, batch gating.
- Clean-venv install of the built wheel; `macos-screen-mcp --doctor` works.

## Open questions for reviewers
1. Is the "pixels not bytes" token model right for the target clients?
2. Best default capture size/filter — and is per-allowlist profile the right
   place for the strategy?
3. `run_actions` failure/limit semantics and any gating-bypass risk.
4. Anything higher-leverage we are missing for token or latency reduction?
5. Packaging: anything that would block a clean `pip install` / PyPI release.
