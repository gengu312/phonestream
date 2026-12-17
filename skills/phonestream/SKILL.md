---
name: phonestream
description: Control Android devices via PhoneStream (`pstream` / `phonestream`) CLI or `stdio` MCP using local-first streaming frames, OCR/UI tree fast paths, optional Tier 1.5 decision routing, and mandatory safety guardrails.
---

# PhoneStream Agent Skill

Use `pstream` (alias of `phonestream`) with `--json`, or the corresponding `stdio` MCP tools, to inspect and control an Android device.

References: [README](../../README.md) · [SPEC](../../docs/SPEC.md) · [Architecture](../../docs/ARCHITECTURE.md)

---

## 1. Preflight & Diagnostics

Run `doctor` before assuming transport, OCR, or model endpoints are ready:

```bash
pstream doctor --json
# Optional: download/cache scrcpy-server if missing
pstream doctor --fetch-server --json
```

Device commands accept `-d / --device <serial>` and `--json`.

---

## 2. Mode Selection

### Primitive Mode (Deterministic, Low-Latency — Implemented in `cli.py`)

Prefer primitives when the target URI, text label, or coordinate is known:

```bash
pstream open-url "<uri>" --json
pstream ocr --json
pstream tree --json
pstream tap-text "<exact_text>" [--auto-confirm] --json
pstream tap <x> <y> [--auto-confirm] --json
pstream swipe <x1> <y1> <x2> <y2> [--auto-confirm] --json
pstream type "<text>" [--auto-confirm] --json
pstream wait-idle --json
pstream frame [-o <path.png|jpg>] --json
```

**Strict rules for primitives**:
- **`frame` / `tap` / `swipe` coordinates are always current frame pixels** (`0 <= x < width`, `0 <= y < height`, matching `size` returned by `frame` / `ocr` / `tree`). Do not pass unscaled `0..1000` model coordinates directly to `tap` or `swipe`.
- **`frame -o <path>` never overwrites an existing file** (uses exclusive create `xb`). Pick a new filename or omit `-o` to save into the session state directory.
- `tap-text` matches exact text and raises an error on ambiguous matches; inspect `ocr` or `tree` first when duplicate labels exist.

### Goal Mode, Session Control & Bench (Per Spec / MCP `stdio`)

For multi-step natural language goals, use Goal Mode (routed via **Tier 0 DeepLink → Tier 1 OCR/Tree → optional Tier 1.5 System One decision layer [skipped automatically when unconfigured] → Tier 2/3 VLM**):

```bash
# Multi-step autonomous execution
pstream run "<goal>" \
  [--profile <name>] \
  [--max-steps <n>] \
  [--no-deeplink] \
  [--allow-cloud-sensitive] \
  [--auto-confirm] \
  --json

# Interrupt a running session, optionally supplying a new goal
pstream interrupt <SESSION_ID> [--goal "<new_goal>"] --json

# Resume a paused session after user takeover or confirmation
pstream resume <SESSION_ID> [--auto-confirm] --json

# Inspect the benchmark plan only (does not run real-device benchmarks)
pstream bench --json

# Start the stdio MCP server
pstream mcp
```

Use `pstream sessions --json` to look up active IDs. MCP exposes `phone_doctor`, `phone_frame`, `phone_tree`, `phone_ocr`, `phone_open_url`, `phone_tap_text`, `phone_wait_idle`, `phone_act`, `phone_run`, `phone_sessions`, `phone_interrupt`, and `phone_resume`. Pass an action and either a points array or text to `phone_act`. Keep sensitive OCR, screenshots and tool responses on the trusted host.

---

## 3. Safety Guardrail & Exit Codes

PhoneStream enforces a mandatory three-level policy (`green` / `yellow` / `red`):

| Status | Exit Code | Meaning & Required Agent Behavior |
| :--- | :--- | :--- |
| `completed` | `0` | Action or goal succeeded. |
| `failed` / `degraded` | `1` | Command error or failed preflight check; inspect `summary` / `hints`. |
| `paused_takeover` | `2` | **Red action blocked** (payment, transfer, checkout, password, OTP, biometrics, sensitive permissions, or blind input without OCR). **Never attempt to bypass.** Inform the user with the saved screenshot path, wait for manual completion on the device, then call `pstream resume <SESSION_ID>`. |
| `paused_confirm` | `3` | **Yellow action** (send message, delete, change settings, submit/confirm) paused without `--auto-confirm`. Ask the user for confirmation before retrying or resuming with `--auto-confirm`. |

---

## 4. Privacy & Routing Reminders

- Sensitive apps (WeChat, Alipay, banking, password managers) default to `enforce_local` in `~/.config/phonestream/config.toml`. Do **not** pass `--allow-cloud-sensitive` unless the user explicitly authorizes cloud inference for that sensitive task.
- Tier 1.5 (`[decision]` in `config.toml`) is opt-in and runs after OCR and before VLM; when `profile` is empty, it is skipped automatically without a decision request.
- Never claim unverified real-device benchmark numbers or auto-switch legacy `phone-agent` configurations.
