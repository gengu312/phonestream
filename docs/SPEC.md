# PhoneStream — 产品与架构规范文档（Spec v1.1）

> **状态**：已审定基线（Approved Spec v1.1 · 2026-12-17）
> **仓库路径**：`./phonestream`
> **本机保护约束**：在 M4 真机 Benchmark 全绿并获用户确认切换前，**严禁修改或破坏本机旧版 `~/.local/bin/phone-agent` 与 `~/.local/share/open-autoglm`**。

---

## 1. 项目定位与核心信息

| 项目属性 | 确定规范 |
|---|---|
| **品牌名** | **PhoneStream** |
| **仓库名 / PyPI 包名 / Python 包名** | `phonestream`（无连字符，全链路统一） |
| **CLI 命令入口** | 主命令 `phonestream`，短别名 `pstream` |
| **本地源码路径** | `./phonestream` |
| **安装方式** | `uv tool install -e .`（标准软链至 `~/.local/bin/`，不直接改用户隐藏目录） |
| **开源协议** | **AGPL-3.0** + 商业双协议（个人与开源社区免费畅用；闭源商用/云控 SaaS 须获商业授权） |
| **核心定位** | **极速流式手机操控基座**——给上层 AI Agent 与业务技能（如购物比价、报销、自动化测试）提供低延迟、本地隐私优先、云端可插拔的统一手机执行层，并原生预留类 Skydive 实时语音与视频流交互接口 |

---

## 2. 已确认决策记录（Q1–Q10）

| 编号 | 决策主题 | 已拍板结论 |
|---|---|---|
| **Q1** | 命名 | 定名 **`PhoneStream`**，仓库/包/CLI 统一为 `phonestream`，短别名 `pstream`。 |
| **Q2** | 平台范围 | V1 聚焦 **Android 真机与模拟器**；主机端跨平台兼容（macOS / Linux / Windows 均可运行），**macOS（Apple Silicon）自动开启原生硬件加速**（30ms Apple Vision OCR + 本地 `oMLX` 自动发现）；iOS / 桌面操控仅在传输抽象层预留接口。 |
| **Q3** | 类 Skydive 流式与语音预留 | 核心采用 **异步事件流架构（`FrameStream` + `ControlStream` + `EventBus`）**，V1 跑文本/Agent 任务并支持运行中打断，V2+ 接入实时语音流/原生流式视频模型时**零重写核心**。 |
| **Q4** | 本地/云端与隐私策略 | 默认 **Local-First（本地优先）** + 默认敏感 App（微信/支付宝/银行/密码管理器）保护提示与本地锁定；**用户可在 `config.toml` 中自由修改默认 Profile 及敏感 App 策略**（亦支持 CLI 显式 `--allow-cloud-sensitive`）。 |
| **Q5** | V1 产品形态 | V1 交付 **CLI + 常驻 `scrcpy` Daemon + `config.toml` + `SKILL.md` + 轻量 `MCP Server`**；**V1 不做 Web UI**（轻量 Web 配置与实时画面回放面板放 V2）。 |
| **Q6** | 传输与共存兼容 | **独立自持 + 共存零冲突**：无外部投屏时独立管理自身低负载 `scrcpy-server` 帧流与触控通道；存在 T3 侧边 60fps 投屏或其他外部 Agent 投屏时使用独立 `scid` 和谐共存、绝不杀对方会话；遇编码器上限或特殊机型自动无缝降级到 `adb exec-out` 内存流。 |
| **Q7** | 四级路由与模型适配 | **DeepLink 速达 → 无障碍树/30ms 本地 OCR 快路径 → 可选 System One 决策 → `fast` VLM → `strong` VLM**；连续 2 步无画面进展自动由 `fast` 升级到 `strong`（遵守 Q4 隐私锁）；V1 内置 `autoglm`、`qwen-vl / mai-ui`、`generic-openai`（含可选 `som` 标框兜底开关）三套协议适配器。 |
| **Q8** | 上层技能调用契约 | 同时提供 **高层目标模式（Goal Mode：`run`）** 与 **原语快控模式（Primitive Mode：`open-url / tap-text / ocr / tree / frame / type / wait-idle`）**，CLI 与 MCP 一一对齐，全命令支持 `--json` 结构化输出。 |
| **Q9** | 安全护栏与人机接管 | **绿/黄/红三级动作分级**：红灯动作（支付/转账/下单/密码/验证码/生物识别/高危授权）**永不自动放行**，立即冻结存图并返回 `PAUSED_TAKEOVER`，支持人工在手机处理完后通过 `pstream resume <session_id>` 无缝续跑。 |
| **Q10** | 协议与切换门槛 | 采用 **AGPL-3.0 + 商业双协议**；内置真机评测套件 `pstream bench`（系统设置、微信中文搜索、电商搜词看价），须实测达到 **单步提速 ≥ 3–5×、端到端耗时降 ≥ 60%、成功率 ≥ 旧版** 才替换本机旧版 `phone-agent`。 |

---

## 3. 系统总体架构

### 3.1 分层架构图

```mermaid
flowchart TD
    subgraph Interfaces["接口层 (Interfaces)"]
        CLI["CLI: phonestream / pstream (--json)"]
        MCP["MCP Server: pstream mcp"]
        SKILL["Agent Skill: SKILL.md"]
        VOICE["[V2 预留] Live Voice / Skydive Stream"]
    end

    subgraph Core["异步事件流核心 (Event-Driven Session Core)"]
        BUS["EventBus & Session State Machine (run / pause / interrupt / resume)"]
        GUARD["Safety Guardrail (Green / Yellow / Red)"]
        ROUTER["4-Tier Adaptive Router"]
    end

    subgraph Tiers["四级执行与决策引擎 (Execution Tiers)"]
        T0["Tier 0: DeepLink / Intent 速达 (0.2s)"]
        T1["Tier 1: Fast Path — XML 控件树 + 30ms 本地 OCR"]
        D["Tier 1.5: System One Decision • optional"]
        T2["Tier 2: Fast VLM (MAI-UI-2B / GELab-4B / AutoGLM-4bit / Flash)"]
        T3["Tier 3: Strong VLM Escalation (AutoGLM-9B / Cloud Flagship)"]
    end

    subgraph Perception["感知与流式传输层 (Transport & Perception)"]
        DAEMON["scrcpy FrameStream Daemon (独立 scid, 15-30fps 内存帧 + Socket 触控)"]
        FALLBACK["ADB Fast Fallback (exec-out 内存流 + 540px JPEG)"]
        DIFF["Frame-Diff 画面静止检测 (5ms)"]
        IME["Session 级 IME 托管 (ADBKeyboard 一次切换 / 退出还原)"]
    end

    subgraph Device["设备层 (Android V1 / iOS 抽象预留)"]
        ANDROID["Android 真机 / 模拟器 (USB 或无线 ADB)"]
    end

    CLI & MCP & SKILL & VOICE --> BUS
    BUS --> GUARD
    GUARD --> ROUTER
    ROUTER --> T0 & T1 & D & T2 & T3
    T0 & T1 & D & T2 & T3 --> DAEMON & FALLBACK
    DAEMON --> DIFF
    DAEMON & FALLBACK & IME --> ANDROID
```

### 3.2 核心模块职责

1. **传输与常驻守护层（`transport/`）**
   - **`ScrcpyTransport`（主通道）**：独立管理 `scrcpy-server` 会话（随机独立 `scid`、关闭音频、短边 720px、15–30fps 低码率），解码器将最新帧常驻环形内存缓冲区（取帧 **15–30ms**），并通过 `scrcpy` control socket 直接注入点击/滑动/按键（延迟 **~10ms**），与 T3 侧边 60fps 投屏零冲突；独立使用时（无 T3 环境）亦可完整自持运行。
   - **`AdbFastTransport`（零配置降级通道）**：当设备编码器槽位已满或特殊机型握手失败时自动无缝回退——采用 `adb exec-out screencap -p` 内存直出（禁止写 `/sdcard/tmp.png`）+ 短边缩放 JPEG 编码，前置耗时由 ~3.5s 压至 ~0.4–0.6s。
   - **`FrameDiffWatcher`（类 Skydive 零死等检测）**：动作注入后以 50ms 间隔对比内存帧差分（SSIM / 像素均值差），一旦页面从变化进入稳定（默认连续 2 帧静止，超时上限可配）立刻触发下一步，彻底替代旧版硬编码 `sleep(1.0)`。
   - **`SessionImeManager`（中文输入加速）**：会话启动且首次需要输入非 ASCII 文本时切换至 `ADBKeyboard` 并保持整个会话期间常驻，会话结束（含异常/Ctrl-C `finally`）一次性还原用户原输入法（如微信输入法），消灭旧版每次打字 **4.0 秒** 的硬睡眠。

2. **感知层（`perception/`）**
   - **macOS 原生 OCR**：通过 `pyobjc-framework-Vision`（`VNRecognizeTextRequest`）走 Apple Silicon 神经网络引擎，单帧中英混排 OCR + 精确边界框仅 **30–50ms**。
   - **跨平台 OCR 降级**：Linux / Windows 自动选用轻量本地引擎（如 `RapidOCR` ONNX），保证开源跨平台一致体验。
   - **无障碍控件树（`UiTreeReader`）**：通过 `uiautomator` / 轻量 helper 提取原生页面节点，供小米笔记、系统设置等标准 App 做 **100% 精确长文本读写**；当微信/小程序/自绘页返回节点不足时在 150ms 内快速判定失效并无感转交 OCR / VLM。
   - **VLM 图像预处理**：按模型 Profile 缩图（默认短边 `540px`、JPEG `quality=80`），单帧视觉 Token 从 ~2,600 压降至 ~550–700，大幅削减 TTFT。

3. **四级自适应路由器与模型适配层（`router/` & `models/`）**
   - **Tier 0（DeepLink Registry）**：内置可扩展 TOML 协议表（京东、淘宝、拼多多、微信、高德、美团、系统设置等常见入口与搜索模板），命中即 0.2s 直达目标页；支持 `--no-deeplink` 禁用。
   - **Tier 1（Deterministic Fast Path）**：原语调用及明确文字动作（`tap-text("加入购物车")`、读原生文本）直接走 XML / 30ms 本地 OCR，0 VLM 耗时、0 Token。
   - **Tier 1.5（System One，可选）**：Tier 1 未确定下一步时，先用本地证据处理只读问题。仅在匹配的原生开关唯一或高置信 OCR 完整匹配所问文字时直接完成。配置决策模型后，未命中时用一次 POST /v1/decisions 或 /v1/systemone 发送 model、state、questions。state 含目标、包名、历史摘要及最多 252 个候选和归一化边界框（0–1000），保留 need_vision / scroll_down / back 三项，合计不超过 255 项。一次询问 safety_red、goal_done（noul）与 next_element（choice）。按顺序处理，红灯概率 ≥ 0.70 与本地规则取并集，完成概率 ≥ 0.90 可收敛，置信度 ≥ 0.85 的有效选择仍须经动作护栏。其余、超时或缺配置回落 VLM。支持 score 和 locate，Perplexity 的 locate 仅用纯文本 state，图像另由 images 开关控制。
     - enforce_local 下敏感或未知前台只选本地决策服务或跳过，VLM 的云端例外不延伸到决策层。可选 Laya / Ollaya、OpenJev、TypeSafe Jev、Perplexity Decider v1.3 或兼容网关。默认不发起决策请求。协议参考 [Ollaya](https://github.com/ollaya-dev/ollaya/blob/main/site/docs/api.md) 和 [Perplexity](https://docs.perplexity.ai/docs/decisions/decisions)。
   - **Tier 2 / Tier 3（Fast → Strong VLM Escalation）**：
     - 默认使用当前 Profile 的 `fast` 模型；
     - 若连续 **2 步** 画面无实质变化、动作重复或模型自报不确定，自动升级至 `strong` 模型（升级前强制经过 Q4 隐私策略检查）。
   - **三套内置协议适配器（`ModelAdapter`）**：
     - `autoglm`：兼容智谱 `AutoGLM-Phone-9B`（6-bit / 4-bit / 官方云端 API）0–1000 归一化坐标与 `<think>` 解析；
     - `qwen_vl`：兼容阿里 `MAI-UI-2B/8B/32B`、`Qwen3-VL`、`GELab-Zero-4B`、`UI-TARS` 坐标协议；
     - `generic_openai`：兼容 OpenAI / Gemini / Claude / Magpie 网关及本地 `Qwen4-35B-A3B` 等通用视觉模型，原生支持直接像素输出，并提供**默认关闭、按需开启的 `som = true`（Set-of-Mark 标框编号）兼容开关**。

4. **异步事件流会话核心（`core/` — Skydive & World-Model 演进底座）**
   - 所有输入统一抽象为 `ControlEvent`（`GoalSubmitted`、`StepOverride`、`UserInterrupt`、`TakeoverResolved`、未来 `VoiceTranscriptChunk`）；
   - 所有画面与执行进度统一发布为 `StreamEvent`（`FrameUpdated`、`IdleDetected`、`ActionPlanned`、`ActionExecuted`、`GuardrailTriggered`、`SessionFinished`）；
   - 任何时刻外部（CLI、父 Agent 或未来语音通道）均可发送 `Interrupt` 打断正在执行的步骤并注入新指令，无需杀死进程重开；
   - **JEPA / World-Model 轻量预留（零拖累 V1）**：不将尚未针对中文手机 UI 专训的 `V-JEPA 2` 硬塞进 V1 决策主链，但预留两处低成本抽象：
     1. **`StateFingerprinter` / `StateEncoder` 接口**：V1 用轻量感知哈希 + OCR 语义摘要判断「动作是否真正推进了 UI 状态」（避免广告轮播/骨架屏误导 `FrameDiff` 与卡死升级判断），V2+ 可无缝替换为 `V-JEPA` 等隐空间视觉编码器；
     2. **可选轨迹记录钩子（`TrajectoryHook`，默认关闭，且严格遵守 Q4 敏感 App 隐私锁）**：记录标准 `(s_t, a_t, s_{t+1}, outcome)` 转移四元组，为未来接入动作条件预测器（`WorldModelPredictor`，点击前隐空间预演与防踩坑）保留零重构接口。

---

## 4. 性能预算：对比现有 `phone-agent` 实测基线

基于当前真机实测基线（旧版 `phone-agent` 单步 **10–15s**，T3 微信盲点 **25–35s**）：

| 耗时环节 | 旧版 `phone-agent`（实测） | `PhoneStream` 目标预算 | 优化手段 |
|---|---|---|---|
| 取屏 + 编码 + 窗口识别 | `2.5–3.5s` | **`0.02–0.05s`**（降级 `0.4s`） | `scrcpy` 内存帧流 + 540px JPEG + 轻量焦点检测 |
| 动作执行 + 页面等待 | `1.0–4.0s`（打字 4s） | **`0.15–0.40s`** | Socket 触控 + Frame-Diff 静止即走 + 会话级 IME |
| Tier 0 / Tier 1 命中步骤 | 不支持（全走 VLM） | **`0.03–0.20s`** | DeepLink 速达 / 30ms Apple Vision OCR / 控件树 |
| VLM 首字延迟（TTFT） | `4.6–5.8s`（~2600 视觉 Token） | **`0.8–1.5s`**（本地）/ **`0.4–0.9s`**（云端） | 540px 缩图砍 75% 视觉 Token + 4-bit / 2B–4B 模型 |
| **综合单步耗时（纯视觉）** | **`10–15s/步`** | **`1.5–3.0s/步`**（快 **4–7×**） | 叠加 Tier 0/1 跳步，端到端任务提速 **6–20×** |

---

## 5. 配置与隐私规范（`~/.config/phonestream/config.toml`）

支持零配置开箱即用（自动探测本地 `oMLX` `127.0.0.1:8000`），同时允许用户完全自定义默认 Profile、云端网关与敏感 App 规则：

```toml
[general]
default_profile = "local"          # 用户可自由改为 "cloud_fast" / "magpie_gemini" 等
transport = "auto"                 # auto (scrcpy优先, 自动降级adb) | scrcpy | adb
coexist_external_scrcpy = true     # 永不杀死外部 T3/scrcpy 投屏
enable_deeplink = true
enable_fast_path_ocr = true
image_short_edge = 540
jpeg_quality = 80

[privacy]
# 默认保护模式：敏感 App 强制/建议锁定走本地 Profile；用户可自行编辑列表或改为 "warn" / "off"
sensitive_app_policy = "enforce_local"   # enforce_local | warn | off
sensitive_packages = [
  "com.tencent.mm",                      # 微信
  "com.eg.android.AlipayGphone",         # 支付宝
  "com.unionpay",                        # 云闪付
  "com.chinamworld.main",                # 银行类（支持前缀通配）
  "com.bitwarden.desktop",
]
local_fallback_profile = "local"

[profiles.local]
fast_model = "AutoGLM-Phone-9B-Multilingual-6bit"   # 可换 MAI-UI-2B / GELab-Zero-4B / 4bit
strong_model = "AutoGLM-Phone-9B-Multilingual-6bit"
base_url = "http://127.0.0.1:8000/v1"               # 自动读取 ~/.omlx/settings.json
api_key = "auto"
adapter = "autoglm"
is_local = true
escalate_after_stalls = 2

[profiles.magpie_gemini]
fast_model = "gemini-2.5-flash"
strong_model = "gemini-2.5-pro"
base_url = "http://127.0.0.1:3425/v1"               # 复用本地 Magpie 订阅网关
api_key = "${MAGPIE_API_KEY}"
adapter = "generic_openai"
som = false                                         # 原生坐标优先；非专训模型可按需设 true
is_local = false

[decision]
local_rules = true
enabled = "auto"
profile = "" # opt in: laya, jev, decider or decider_flash
local_fallback_profile = ""
timeout_ms = 350
red_threshold = 0.70
done_threshold = 0.90
choice_threshold = 0.85

[decision_profiles.laya]
base_url = "http://127.0.0.1:11435/v1/systemone"
model = "laya"
is_local = true

[decision_profiles.jev]
base_url = "https://api.typesafe.ai/v1/systemone"
model = "jev-latest"
api_key = "${TYPESAFE_API_KEY}"
is_local = false

[decision_profiles.decider]
base_url = "https://api.perplexity.ai/v1/decisions"
model = "pplx-decider-v1.3"
api_key = "${PERPLEXITY_API_KEY}"
images = false
is_local = false

[decision_profiles.decider_flash]
base_url = "https://api.perplexity.ai/v1/decisions"
model = "pplx-decider-flash-v1.3"
api_key = "${PERPLEXITY_API_KEY}"
images = false
is_local = false
```

---

## 6. 双层调用契约（CLI & MCP 统一对齐）

### 6.1 高层目标模式（Goal Mode — 省 95%+ 上下文 Token）

```bash
# 运行多步自然语言任务（自动按 4 级路由执行）
pstream run "打开京东搜索美的 JKC3078 电饼铛，看清券后价并加购物车" \
  --profile local --max-steps 20 --json

# 遇到红灯暂停后，人工在手机完成操作并无缝续跑
pstream resume <session_id> --json
```

标准 `--json` 返回结构：

```json
{
  "session_id": "ps_20261217_a1b2c3d4e5f6",
  "status": "completed | paused_takeover | paused_confirm | failed | max_steps",
  "summary": "已将美的 JKC3078 京东自营官方旗舰店款加入购物车，页面券后到手价 219 元。",
  "extracted_data": { "price": "219", "shop": "美的京东自营官方旗舰店" },
  "steps": 5,
  "elapsed_ms": 9420,
  "model_calls": { "decision": 0, "vision": 2 },
  "route_breakdown": { "deeplink": 1, "ocr_fast": 2, "decision_fast": 0, "vlm_fast": 2, "vlm_strong": 0 },
  "screenshots": ["/tmp/phonestream/ps_20261217_a1b2c3d4e5f6_final.jpg"],
  "takeover_reason": null
}
```

### 6.2 原语快控模式（Primitive Mode — 30–300ms 确定性机械臂）

| CLI 子命令 | 对应 MCP Tool | 用途与耗时 |
|---|---|---|
| `pstream doctor` | `phone_doctor` | 检查 ADB、`scrcpy`、OCR 引擎、模型端点、`ADBKeyboard` |
| `pstream open-url <uri>` | `phone_open_url` | Tier 0 DeepLink / Intent 0.2s 直达 |
| `pstream tap-text "<字>"` | `phone_tap_text` | Tier 1 30ms OCR / 控件树直接命中点击 |
| `pstream ocr [--json]` | `phone_ocr` | 30ms 提取全屏文字 + 坐标框 |
| `pstream tree [--json]` | `phone_tree` | 读取无障碍控件树（长文本精确读取） |
| `pstream tap <x> <y>` / `swipe` / `type` | `phone_act` | Socket 低延迟触控与中文直输 |
| `pstream wait-idle` | `phone_wait_idle` | Frame-Diff 等待页面加载静止 |
| `pstream frame -o <path>` | `phone_frame` | 20ms 从内存帧流截取当前画面 |
| `pstream run "<goal>"` | `phone_run` | Goal Mode 自主执行并返回结构化 JSON |
| `pstream resume <id>` | `phone_resume` | 人工接管完成后继续原会话 |

---

## 7. 安全护栏状态机（Green / Yellow / Red）

```mermaid
stateDiagram-v2
    [*] --> Running: pstream run / resume
    Running --> GreenAction: 浏览/搜索/滑动/领券/加购/读屏
    GreenAction --> Running: 自动放行执行
    Running --> YellowAction: 发消息/改设置/删数据/提交表单
    YellowAction --> Running: --auto-confirm 或用户确认
    YellowAction --> PausedConfirm: 非交互模式未授权 (exit 3)
    Running --> RedAction: 付款/转账/立即购买/结算/密码/验证码/生物识别/高危权限
    RedAction --> PausedTakeover: 硬阻断 + 存图 + 保存上下文 (exit 2)
    PausedTakeover --> Running: 人工完成 -> pstream resume
    Running --> Completed: finish() (exit 0)
```

> **红灯硬约束**：无论是否传入 `--auto-confirm`、无论运行在本地还是云端模型，红灯动作在策略引擎层**硬编码禁止自动放行**，同时结合 OCR 关键词双重复核（防止模型幻觉把「立即支付」误判成普通按钮）。

---

## 8. 仓库结构与本机共存策略

新建仓库位置：`./phonestream`

```text
phonestream/
├── LICENSE                      # GNU AGPL v3.0
├── COMMERCIAL-LICENSE.md        # 商业双协议授权说明
├── README.md                    # 中英双语文档 + 架构图 + 实测 Benchmark 表
├── pyproject.toml               # uv / hatchling 构建，入口 phonestream & pstream
├── docs/
│   ├── SPEC.md                  # 本规范文档（落盘归档）
│   └── ARCHITECTURE.md          # 扩展适配器与未来 Voice/Skydive 接入指南
├── skills/
│   └── phonestream/SKILL.md     # 供所有 AI Agent 加载的技能说明书
├── src/phonestream/
│   ├── cli.py                   # CLI 入口（Typer / Argparse + --json）
│   ├── mcp_server.py            # 薄层 MCP Server（FastMCP / stdio）
│   ├── config.py                # config.toml 加载、oMLX/Magpie 自动探测、隐私策略
│   ├── core/                    # EventBus, Session, StateMachine, Guardrail
│   ├── transport/               # ScrcpyDaemon, AdbFastTransport, FrameDiff, IME
│   ├── perception/              # AppleVisionOCR, RapidOCRFallback, UiTreeReader
│   ├── router/                  # 4-Tier Router, DeepLinkRegistry (deeplinks.toml)
│   ├── models/                  # ModelAdapter (autoglm / qwen_vl / generic_openai+som)
│   └── bench/                   # 真机对比评测套件 (pstream bench)
└── tests/                       # 单元、协议解析、安全护栏、Mock 传输层回归测试
```

**本机共存保护**：
- 开发与验收全程**零改动**旧版 `~/.local/bin/phone-agent` 与 `~/.local/share/open-autoglm`；
- `uv tool install -e ./phonestream` 只安装新命令 `phonestream` / `pstream`；
- 只有通过第 9 节全部真机 Benchmark 门槛且经用户明确确认后，才更新 Magpie 全局规则将默认主力切换为 `pstream`。

---

## 9. 实施里程碑（M0–M4）与真机验收门禁

- **M0 — 仓库脚手架与基础配置**：建仓、AGPL-3.0 协议、可安装 `pyproject.toml`、`config.toml` + `oMLX`/Magpie 自动发现、`pstream doctor` 体检全绿。
- **M1 — 极速传输与感知底座**：`ScrcpyTransport`（独立自持 + 与 T3 共存验证）+ `AdbFastTransport` 降级 + `FrameDiffWatcher` + 会话级 `ADBKeyboard` + Apple Vision 30ms OCR + `UiTreeReader` + Primitive Mode 全原语跑通。
- **M2 — 四级路由、可选 Tier 1.5 System One、多模型适配与安全护栏**：`DeepLinkRegistry` + 4-Tier Router（`fast → strong` 升级）+ `autoglm`/`qwen_vl`/`generic_openai` 适配器 + Q4 隐私锁 + Q9 绿/黄/红护栏与 `resume` 续跑。
- **M3 — 生态封装**：薄层 `pstream mcp`、标准 `SKILL.md`、完整单元与集成测试。
- **M4 — 真机 Benchmark 终验（`pstream bench`）**：在小米真机同条件对比旧版 `phone-agent` 跑完 3 个固定场景（① 系统设置蓝牙、② 微信中文搜索、③ 电商搜商品看价），必须全部达成：
  - 单步视觉耗时提速 **≥ 3–5×**（从 ~12s 降至 ≤ 2.5–3.5s）；
  - 端到端任务耗时下降 **≥ 60%**；
  - 3 场景成功率 **≥ 旧版**，且红灯支付拦截 100% 命中、T3 侧边投屏零冲突。

---

## 10. V2+ 演进路线（不在 V1 阻塞，架构已预留）

1. **V1.5 / V2 — 轻量本地 Web 控制台**：可视化配置 Profile / 隐私规则、浏览器实时预览 `scrcpy` 画面、步级动作轨迹与耗时火焰图回放。
2. **V2 — Skydive 级实时语音与原生流式视频**：基于 Q3 `EventBus` 直接接入实时语音输入流（边说边做、说话随时打断纠偏）与未来开源原生视频流 VLM。
3. **V2+ — JEPA / GUI World Model 插件**：基于预留的 `StateEncoder` 与 `WorldModelPredictor` 接口，待开源 GUI 领域隐空间预测模型成熟后，接入动作前隐空间推演（Lookahead）与语义级状态变化评估，进一步降低长程多步任务的试错步数。
4. **V2+ — 多机并发调度池与跨设备扩展**：支持多真机/模拟器并行跑批量任务（如多平台同时比价），并按 `Transport` 抽象扩展 iOS / 桌面端。
