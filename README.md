# PhoneStream

Local-first streaming Android control layer for AI agents (`phonestream` / `pstream`).
本地优先的流式 Android 手机操控基座（主命令 `phonestream`，短别名 `pstream`）。

- **License / 协议**: [GNU AGPL-3.0](LICENSE) + [Commercial Dual License](COMMERCIAL-LICENSE.md)
- **Specs & Docs / 文档**: [Product & Architecture Spec](docs/SPEC.md) · [Architecture & Extension Guide](docs/ARCHITECTURE.md) · [Agent Skill](skills/phonestream/SKILL.md)

---

## Overview / 简介

```mermaid
flowchart LR
    A[CLI / MCP] --> B[Session & EventBus]
    B --> C[Deep link → OCR/tree → System One → fast/strong VLM]
    C --> D{Safety policy}
    D -->|Green or approved yellow| E[scrcpy / ADB]
    D -->|Red or unapproved yellow| F[Pause & save]
    E --> B
    F -->|Human resume| B
```

PhoneStream exposes Android screen perception and low-latency input control through a structured CLI (`--json`) and a `stdio` MCP server, designed to sit cleanly beneath coding/task agents without modifying legacy `phone-agent` installations.

PhoneStream 为上层 AI Agent 提供统一的 Android 感知与操控接口，支持原语快控（Primitive Mode）与多步目标执行（Goal Mode），默认本地优先、保护敏感 App 隐私，并在本机与现有投屏工具（如独立 `scrcpy` 会话）通过随机 `scid` 共存。

### Key Capabilities / 核心能力

- **Streaming Transport / 流式传输**: Managed loopback `scrcpy` daemon (`scrcpy-server` v3.3.4, independent random `scid`, audio off) with automatic fallback to `adb exec-out screencap -p`.
- **Fast Perception / 本地感知**: Native Apple Vision OCR on macOS (`pyobjc-framework-Vision`), `RapidOCR` ONNX fallback on Linux/Windows, Android UI accessibility tree (`uiautomator`), and frame-diff idle detection.
- **Layered Routing / 分层路由**:
  - **Tier 0**: DeepLink / Android Intent (`router/deeplinks.toml`)
  - **Tier 1**: Deterministic OCR / UI Tree fast path
  - **Tier 1.5 (Optional)**: System One runs read-only local rules after OCR. A decision model is opt-in via `[decision].profile`.
  - **Tier 2 / Tier 3**: Fast VLM → Strong VLM escalation on stalls (`autoglm`, `qwen_vl`, `generic_openai` with optional `som`)
- **Safety & Privacy / 安全与隐私**:
  - Three-level guardrail (`green` / `yellow` / `red`): red actions (payment, transfer, checkout, password, OTP, biometrics, sensitive permissions) always pause (`paused_takeover`, exit code `2`) and are never auto-approved.
  - Sensitive apps (WeChat, Alipay, banking, password managers) default to `enforce_local` in `config.toml`.

---

## Installation / 安装

Requires Python 3.11+ and Android platform-tools. Python 3.12 is the tested version. Enable USB debugging, authorize your computer, and install/enable [ADBKeyBoard](https://github.com/senzhk/ADBKeyBoard) on the Android device for Chinese / non-ASCII input (installed separately on-device; not bundled in this repository). Use an OpenAI-compatible model endpoint for vision tasks.
推荐 Python 3.12。手机需授权 ADB。如需输入中文/非 ASCII 字符，请按上游仓库指引在手机端单独安装并启用 [ADBKeyBoard](https://github.com/senzhk/ADBKeyBoard)（本项目不打包分发该 APK）。纯原语与英文输入无需额外键盘。

```bash
uv tool install -e .
```

Verify local environment and optionally download/cache `scrcpy-server`:

```bash
pstream doctor --json
pstream doctor --fetch-server --json
```

---

## CLI Reference / 命令速查

Device commands support `--json`, `-d / --device <serial>`, and `--auto-confirm` (approves yellow actions only; never bypasses red actions).
Exit codes / 退出码：`0` (`completed`), `1` (`failed` / `degraded`), `2` (`paused_takeover`), `3` (`paused_confirm`).

### Primitives / 原语命令

> **Coordinate & File Rules / 坐标与文件约定**:
> - `frame` / `tap` / `swipe` coordinates are **current frame pixels** (`0 <= x < width`, `0 <= y < height`).
> - `frame -o <path>` opens with exclusive create (`xb`) and **never overwrites an existing file** (`.png`, `.jpg`, `.jpeg`).

```bash
pstream doctor [--fetch-server] [--json]
pstream frame [-o <path>] [--json]
pstream ocr [--json]
pstream tree [--json]
pstream wait-idle [--json]
pstream open-url <uri> [--json]
pstream tap-text "<text>" [--auto-confirm] [--json]
pstream tap <x> <y> [--auto-confirm] [--json]
pstream swipe <x1> <y1> <x2> <y2> [--auto-confirm] [--json]
pstream type "<text>" [--auto-confirm] [--json]
```

### Session, MCP & Benchmark Commands (Per Spec / 会话、MCP 与评测命令)

运行中用 `pstream sessions --json` 查看会话 ID。红灯后在手机上手动处理，再执行 `resume`。黄灯需明确授权并加 `--auto-confirm`。恢复时会重新读屏。复合手势和需要先聚焦的输入也可能暂停。
Use `sessions` to find the active ID. Resolve red actions on the phone. Pass `--auto-confirm` only for approved yellow actions. Screenshots and paused session context stay in `~/.local/state/phonestream/`. Treat them as sensitive local data.

```bash
# Goal Mode multi-step execution
pstream run "<goal>" [--profile <name>] [--max-steps <n>] \
  [--no-deeplink] [--allow-cloud-sensitive] [--auto-confirm] \
  [--guide-only] [--touch-takeover] [--json]

# Interrupt an active session (optionally replacing the goal)
pstream interrupt <SESSION_ID> [--goal "<new_goal>"] [--json]

# Resume a paused session after manual takeover or confirmation
pstream resume <SESSION_ID> [--auto-confirm] [--json]

# Inspect the benchmark plan (read-only plan view)
pstream bench --json

# Start the stdio MCP server
pstream mcp

# Optional advanced mode: loopback HTTP/SSE + 10-15fps MJPEG live HUD (/ui)
pstream serve [--port 8765] [--device <serial>] [--open]

# From the checkout, allow 240 ms of ambient sound before "listening".
# The RMS threshold adapts during silence. Use --vad-threshold 0.015 for fixed mode.
uv run --extra voice pstream voice --backend faster-whisper
# Set PHONESTREAM_SERVER_TOKEN first, or supply --token as below.
pstream voice --token <TOKEN> [--vad-threshold RMS] [--backend auto|faster-whisper|openai|command] [--stdin | --wav <file>]
```

> **Optional Interactive Extensions (Opt-In) / 可选进阶交互能力（默认关闭，零侵入原有功能）**:
> - `--guide-only`: Plans actions and emits target coordinates (`GuideAnnotation`) without injecting any touch/input into the phone.
> - `--touch-takeover`: Watches physical touchscreen `/dev/input/eventX` (`adb shell getevent`) and immediately pauses (`paused_takeover`) whenever a human finger touches the screen.
> - `pstream serve [--open]` & async MCP (`phone_start_run` / `phone_session_status`): Streams live `EventBus` events over loopback SSE (`127.0.0.1` + per-run bearer token), serves a 10–15fps `multipart/x-mixed-replace` **MJPEG live stream** (`/stream.mjpg` idle preview & `/sessions/{id}/stream.mjpg` reusing `ScrcpyTransport` in-memory frames), renders a self-contained offline zero-drift SVG overlay HUD at `/ui` (click rings, animated swipe trajectories, yellow/red buttons, voice/text override bar), and exposes `POST /sessions/{id}/voice` for external voice frontends.
> - `pstream voice` (optional extra `phonestream[voice]`, zero core bloat): Companion energy-VAD + pluggable ASR (`faster-whisper`, OpenAI `/audio/transcriptions`, local CLI `--asr-cmd`, or `--stdin` pipe) that auto-discovers the active `pstream serve` session, speaks mid-run overrides, and interrupts immediately on stop words (`停下`/`别动`/`stop`).

---

## Configuration / 配置

User overrides live at `~/.config/phonestream/config.toml` (defaults in `src/phonestream/config.toml`).
Local `oMLX` port and API key are auto-discovered from `~/.omlx/settings.json` when `base_url = "auto"` and `api_key = "auto"`.

```toml
[general]
default_profile = "local"
transport = "auto"                # auto | scrcpy | adb
enable_deeplink = true
enable_fast_path_ocr = true
image_short_edge = 540
jpeg_quality = 80

[privacy]
sensitive_app_policy = "enforce_local"   # enforce_local | warn | off
local_fallback_profile = "local"

[decision]
# Tier 1.5 optional System One decision layer (after OCR, before VLM).
# Leave profile = "" to skip model-backed decisions only.
local_rules = true
enabled = "auto"
profile = ""                      # opt-in: laya | jev | decider | decider_flash | openai_fast
timeout_ms = 350
```

本地 System One 支持“屏幕上有没有「蓝牙」？”这类带引号的文字存在性查询，以及 Android 系统设置中的蓝牙、WLAN、飞行模式开关状态读取。其他系统开关可按完整名称提问，例如“查看「自动旋转」开关状态”。前者只在 OCR 完整匹配且置信度至少 0.90 时回答“有”，后者要求原生控件提供明确的勾选状态。无法确认时沿用模型回退，不会点击开关试探。设置 `local_rules = false` 可关闭本地规则。

`route_breakdown.decision_fast` 包含本地规则和决策模型命中。结果中的 `extracted_data.source` 标记本地证据来源（`ui_switch` 或 `ocr_exact`）。`model_calls.decision` 和 `model_calls.vision` 分别记录本次运行发起的决策和视觉推理尝试，包括失败、取消和重试，不是服务端计费记录。

Use the [bundled defaults](src/phonestream/config.toml) for model names and environment variable references. Select `laya` for Ollaya on loopback port 11435. For a compatible gateway, set its full endpoint and its own environment variable. Example for a separately configured gateway:

```toml
[decision_profiles.custom]
base_url = "https://example.invalid/v1/decisions"
api_key = "${SONGKEY_API_KEY}"
model = "pplx-decider-flash-v1.3"
is_local = false
```

要启用该示例，先换成网关实际地址，在环境里设置对应密钥，再将上面的 `[decision].profile` 设为 `"custom"`。默认不发送图像或候选文本到云端。敏感或未知前台受本地锁保护，`--allow-cloud-sensitive` 只作用于 VLM。识别可能漏字或误报，全屏关键词命中会保守暂停。
Cloud decisions are opt-in. With the local lock active, sensitive contexts can use only a local decision backend, even with a VLM exception. OCR can miss text. Never rely solely on the keyword check to authorize consequential actions.

### Dynamic vision routing / 动态视觉模型路由

Routing is off by default. Add the following to your private config, replacing both example URLs and model IDs. Use only providers you trust with screen images and action history. Each entry has its own credentials, adapter and request options. No vendor SDK or shared gateway is required.

```toml
[routing]
enabled = true
profiles = ["primary", "backup", "local"]
local_only = false
discover = true
discovery_timeout_ms = 1200
timeout_ms = 20000
max_attempts = 3
cooldown_s = 30
escalate_after_stalls = 2

[profiles.primary]
base_url = "https://primary.example.org/v1"
api_key = "${PRIMARY_API_KEY}"
adapter = "generic_openai"
fast_model = "vision-small"
strong_model = "vision-large"
is_local = false

[profiles.backup]
base_url = "https://backup.example.org/v1"
api_key = "${BACKUP_API_KEY}"
adapter = "generic_openai"
fast_model = "backup-vision"
strong_model = "backup-vision"
is_local = false
discover = false
```

- 不指定 Profile 时，CLI、MCP 和 HTTP 会话共用这套路由。显式传入 `--profile NAME` 或 `profile` 则固定视觉配置，仍遵守隐私限制。Tier 1.5 文字决策单独配置，默认关闭。
- `profiles` 是允许接收画面的候选清单（1–16 项）。仅支持 HTTPS 或本机回环地址。使用已有的 `local` 前请确认本地模型已配置。只需本地推理时，设置 `profiles = ["local"]` 和 `local_only = true`。此模式也限制手动选择和文字决策。转发到云端的本机代理必须标为 `is_local = false`。
- 首次视觉请求前先按隐私规则过滤，再并发查询候选的 `GET /models`，只使用清单和目录的交集。目录仅在本次会话缓存。接口返回 404、405、501 或配置 `discover = false` 时直接使用指定模型。目录不证明模型支持图像，请自行填写视觉模型 ID。
- 初始按清单顺序，同一会话后续按近期推理耗时和有效响应率排序。两次连续停滞默认升级到强模型。模型输出无效时跳过其他快模型，拒绝或人工接管信号立即停止。成功率只统计可用预测，不能衡量任务是否完成。
- `max_attempts` 限制每步视觉推理次数（含首次），`timeout_ms` 限制每次耗时。连接故障、超时、HTTP 404/408/429 或 5xx 会暂时跳过该配置。视觉推理返回 401/403 时停止。所有候选不可用时结束任务，绝不扩大清单。
- 在 `step_timings` 查看成功预测的 `profile`、`model` 和 `attempts`。统计不写入跨会话数据库，恢复会话时重新计算。设置 `enabled = false` 即恢复原有配置。

### MCP

```json
{"mcpServers":{"phonestream":{"command":"pstream","args":["mcp"]}}}
```

See the [tool list](skills/phonestream/SKILL.md). Keep MCP local and consider the trust boundary of any caller that receives OCR text or screenshot paths.

---

## Benchmark Results / 真机评测基准表

> Tested on Xiaomi `2605EPN8EC` (coexisting with T3 60fps `scrcpy`, 0 conflicts). Compares legacy `phone-agent` (local `oMLX` `AutoGLM-Phone-9B`) vs `PhoneStream` (local 9B & optional Magpie cloud `gpt-6.3-astra` on non-sensitive apps; WeChat auto-locks to local). Legacy `phone-agent` remains untouched until explicit user switch.
> 已在小米 `2605EPN8EC` 真机实测（与 T3 60fps 投屏 0 冲突共存；微信等敏感 App 自动触发 Q4 隐私锁回落本地；旧版 `phone-agent` 保持原样）。详见 [docs/BENCHMARK.md](docs/BENCHMARK.md)。

| Scenario / 场景 | Baseline (`phone-agent`) | `PhoneStream` (Local 9B) | `PhoneStream` (Cloud `magpie_cloud`) | Speedup / Result |
| :--- | :--- | :--- | :--- | :--- |
| 1. System Settings (Bluetooth) / 系统设置蓝牙 | `30.67 s` (100%) | **`12.85 s`** (`deeplink: 1`, 100%) | **`7.65 s`** (structured JSON, 100%) | Local **-58.1%** / Cloud **-75.1% (4.0×)** |
| 2. WeChat Chinese Search / 微信中文搜索 | `44.41 s` (100%) | **`18.00 s`** (0 replans, IME restored, 100%) | Auto-locked to local (`18.00 s`, Q4 privacy) | Local **-59.5% (2.47×)** |
| 3. E-commerce Search & Price / 电商搜词看价 | `43.50 s` (`¥114.95`, 100%) | **`41.54 s`** (`¥114.95`, 100%) | **`24.89 s`** (`¥114.95` JSON, 100%) | Local **-4.5%** / Cloud **-42.8% (2.2×/step)** |

> **M6.2 单步推理回放 / Model latency on recorded frames** — On four Xiaomi screenshot prompts, optional Tier 1.5 returned actions in **0.36–0.49 s** on two hits. The other two needed VLM fallback. The fast VLM responded in **1.40–2.68 s**, including one tap that did not answer the price question. These timings exclude OCR, fallback and device actions. Post-plan OCR is reused only if the foreground package and every pixel match. See [benchmark details](docs/BENCHMARK.md).

---

### Matched trials / 配对测试

`pstream bench --json` lists the plan without operating a phone. From an interactive terminal, `pstream bench --live --json` prompts for each matched starting page and result. Use `--scenario bluetooth`, `wechat` or `shopping` for one pair. Keep T3 visible. No result authorizes switching tools.

在交互终端运行 `pstream bench --live --json`。按提示为两个引擎准备相同起点并核对模型回答。评测固定使用本机 oMLX，关闭云端决策和轨迹记录。两个引擎都只允许场景内的限定动作，遇到风险或无法确定目标时停止。报告写入本地会话目录。详见[验收记录与计时口径](docs/BENCHMARK.md)。

## Documentation / 更多文档

- [docs/SPEC.md](docs/SPEC.md) — Product specification, privacy policy, and milestones.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — Module architecture, Tier 0–3 routing (including Tier 1.5), model adapters, and V2 extension points.
- [skills/phonestream/SKILL.md](skills/phonestream/SKILL.md) — Concise skill contract for AI agents invoking `pstream` or MCP.

## Acknowledgements & Third-Party Notices / 致谢与第三方协议

PhoneStream builds on and interoperates with several outstanding open-source projects and protocols, including **scrcpy** (Genymobile), **ADBKeyBoard** ([senzhk/ADBKeyBoard](https://github.com/senzhk/ADBKeyBoard), user-installed on-device), **Open-AutoGLM** (Zhipu AI), **RapidOCR**, **PyAV**, **Ollaya**, and **Qwen-VL / MAI-UI**.

PhoneStream 的实现与生态互通受益于上述优秀开源项目与协议（如 `scrcpy`、`Open-AutoGLM`、`RapidOCR`、`PyAV`、`Ollaya` 等），在此向各位维护者致谢。

- Full dependency licenses, on-demand component notices, and clean-room compatibility details: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
- Project licenses / 本项目协议：[GNU AGPL-3.0 (LICENSE)](LICENSE) · [Commercial Dual License (COMMERCIAL-LICENSE.md)](COMMERCIAL-LICENSE.md)

### M7 · 语音暂停、插问与提前规划

`pstream run "打开蓝牙设置，查看蓝牙当前状态，只读，禁止点击" --profile local --duplex --json` 会在推理时监听画面变化，最多提前规划一步。HTTP 创建会话、MCP 的 `phone_run` / `phone_start_run` 接受 `duplex: true`，网页控制台也可勾选「提前规划一步」。默认关闭。取消请求仍可能计费，首次预取落空后本轮不再预取。结果中 `duplex` 记录预取次数、复用次数、过时计划次数和任务视觉模型调用次数。预取与等待重叠时，`plan_ms` 仅表示进入该步后还需等待的时间。见[小米实测](docs/BENCHMARK.md#m7)。

普通麦克风模式在检测到有效语音时先暂停后续动作，等待转写。已发给 Android 的动作无法撤销。启动 `pstream serve` 并在网页中开始任务，另一个终端设置本次服务的 `PHONESTREAM_SERVER_TOKEN` 后，在仓库运行 `uv run --extra voice pstream voice --backend faster-whisper`。首次使用本地转写可能需下载模型。浏览器语音识别服务由浏览器决定。

- 说「暂停」保持等待，「问一下，当前在哪个页面」只读插问，答案通过 `VoiceAnswer` 事件显示。说「继续」重新读屏并沿用原任务历史，「停止」终止会话。其他内容作为新目标。空转写或识别失败后保持暂停，可通过另一客户端发送「继续」。
- 外部客户端可在起声时向同一会话的 `POST /sessions/{id}/voice` 发 `{"started":true}`，再发 `{"transcript":"继续"}`。停止使用 `POST /sessions/{id}/override` 和空对象。保持暂停期间会话仍占用设备。
- 可选的实时音视频问答用 `uv run --extra voice pstream voice --realtime-port 9000 --model MODEL_ID`。需要自备可信的本地 Realtime 服务，地址固定为 `ws://127.0.0.1:9000/v1/realtime`（端口可改），支持 24 kHz PCM、图片和文本输出。每次发言发送一张会话最近画面和语音流，答案只显示在终端，不能触发动作。该模式保持暂停，可另用 `pstream voice --stdin` 输入「继续」。请确保本地服务不会转发数据。
