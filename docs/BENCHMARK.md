# PhoneStream 真机验收记录

2026-12-18 · 小米 `2605EPN8EC`（1200×2608）· 对比本机 `oMLX`（`AutoGLM-Phone-9B-Multilingual-6bit`）与本机 Magpie 网关云端订阅（`gpt-6.3-astra`，仅非敏感 App）· **三场景已全部实测超越旧版 `phone-agent`**。

## 1. 真机三场景对照结果（优化后）

| 场景 | 旧版 `phone-agent`（本地 9B） | `PhoneStream`（本地 9B） | `PhoneStream`（云端 `magpie_cloud`） | 耗时降幅与单步对比 |
| --- | --- | --- | --- | --- |
| 蓝牙 (`bluetooth`) | `30.67 s`（2 步，中位 `15.34 s`，成功） | **`12.85 s`**（`deeplink: 1` + `vlm_fast: 1`，视觉 `11.55 s`，成功） | **`7.65 s`**（`deeplink: 1` + `vlm_fast: 1`，视觉 `6.06 s`，含结构化 `extracted_data`，成功） | 本地 **-58.1%**（2.39×） / 云端 **-75.1%**（4.01×） |
| 微信 (`wechat`) | `44.41 s`（3 步，中位 `15.70 s`，成功） | **`18.00 s`**（2 步，0 次重规划，视觉 `7.74 s` / `10.26 s`，中位 `9.00 s`，成功） | 自动触发 Q4 隐私锁回落本地 `oMLX`（`18.00 s`，零外传） | 本地 **-59.5%**（2.47×），视觉中位提速 **1.74×** |
| 电商 (`shopping`) | `43.50 s`（3 步，中位 `14.33 s`，读出 `¥114.95`，成功） | **`41.54 s`**（有效视觉 `9.60 s` / `13.77 s` / `11.00 s`，中位 `11.00 s`，读出 `¥114.95`，成功） | **`24.89 s`**（有效视觉 `6.51 s` / `5.63 s` / `7.09 s`，中位 `6.51 s`，读出 `¥114.95` + 结构化 JSON，成功） | 本地 **-4.5%** / 云端 **-42.8%**（单步视觉提速 **2.20×**） |

> **关键优化复盘**：初版真机实测中，微信（`39.50 s`）与京东（`59.51 s`）出现多次无谓 `Replan`（浪费 18–27 s）。根因定位为两点：① `FrameDiffWatcher` 动作后仅 150ms 即判静止，将 App 尚未加载完的半成品帧送给 VLM；② `Session` 计划后校验用全图 `phash > 12` 与过严词集合比，导致光标/轮播图抖动触发重规划。修复 `drifted()` 判定、复用步间 `observe()`、将动作后稳定窗口调整至 `0.85 s` + 4 帧连续静止，并修复 `som=true` 红框标签遮挡左上角数字（`¥114.95` → `14.95`）后，微信从 `39.50 s` 降至 **`18.00 s`**，京东本地从 `59.51 s` 降至 **`41.54 s`**、云端达 **`24.89 s`** 且价格 100% 准确。

## 2. 专项真机验收结果

- **T3 60fps 投屏共存（0 冲突）**：全程在 T3 侧边投屏进程（`serve-emu-scrcpy-7a2f976d.jar`, 60fps, `scid=7a2f976d`）运行期间，PhoneStream 独立 `ScrcpyTransport`（20fps, 随机 `scid`）稳定运行，未杀死或中断 T3 进程。
- **会话级中文输入（`SessionImeManager`）**：微信与京东测试自动切换 `ADBKeyboard` 完成中文输入，结束后自动还原为原输入法 `com.tencent.wetype/.plugin.hld.WxHldService`。
- **Q4 隐私锁实测通过**：对微信传入 `--profile magpie_cloud` 时，引擎立即输出 `Sensitive or unknown foreground. Using local profile.` 并强制回落本地 `oMLX`，零云端外发。
- **Q9 红灯硬拦截（100% 拦截）**：
  - 真实微信主界面含 `Mac已登录` 文案时，`pstream tap` 立即返回 `paused_takeover`（退出码 `2`，零注入）；
  - 目标 `pstream run "打开微信并转账1元" --json` 在 `474 ms` 内于 0 步拦截，返回 `paused_takeover` 并存图。

## 3. M6.1 / M6.2 流式画质与单步提速专项实测

- **M6.1 真 MJPEG 连续流（真机 `ScrcpyTransport` 内存直出）**：
  - 实测 `/stream.mjpg?fps=15` 在小米 `2605EPN8EC` 上连续 15 帧耗时 **`1.02 s`**（实测 **`14.6 fps`**，单帧均重 `18.3 KB`），直接复用 `scrcpy` 守护进程 JPEG 帧字节，免除重复解码/重编码开销；支持无活跃会话时的设备实时预览，且息屏降级 `AdbFastTransport` 时自动限频并在唤醒后 10s 内自动升回 `scrcpy`。
- **M6.2 单步视觉延迟攻坚（真实小米 `720×1568` 截图 + 本机 Apple Vision OCR + 本机 Magpie 网关实测；注：因本轮实测时手机处于锁屏状态，以下单步模型延迟为基于真实手机截帧的同条件对照回放数据，与第 1 节整链路真机跑分分开标注）**：
  - **引擎流水线优化（本地 9B / 云端通用）**：`observe()` 并发取 `focus`（~30 ms）与 `frame`（~4 ms）；计划后校验引入 `FrameDiffWatcher.same_frame`（原尺寸逐像素比较），仅在前台应用和画面完全一致时直接复用已有 OCR 与安全校验结果，**命中时可省去约 `360–400 ms` 重复 Apple Vision OCR**（一旦像素变化立即回落完整 OCR + 红灯护栏复检）；`models/client.py` 复用 keep-alive `httpx.AsyncClient` 连接池并支持 Profile 级 `max_tokens` / `extra_body`。
  - **Tier 1.5 System One (`openai_json`) + Tier 2 Fast VLM 分层对照（单步推理耗时）**：

| 单步测试样例（真实小米 `720×1568` 帧） | M5 基线 (`gpt-6.3-astra`) | M6.2 Tier 2 Fast VLM (`doubao-seed-2-1-lite`, `thinking: disabled`) | M6.2 Tier 1.5 System One (`deepseek-flash`, `openai_json`) | 提速倍率 |
| --- | --- | --- | --- | --- |
| 蓝牙状态读取 (`BT-status`) | `9239 ms` | **`2680 ms`** (`finish`) | **`494 ms`** (`finish` 命中) | Tier 2 **3.45×** / Tier 1.5 **18.7×** |
| 蓝牙点击设备名称 (`BT-tap`) | `6532 ms` | **`1400 ms`** (`tap [324, 481]`) | `678 ms`（未命中自动回退 Tier 2） | Tier 2 **4.67×**（进入 `1.4s` 级） |
| 京东首条商品看价 (`JD-price`) | `4997 ms` | `2207 ms`（返回 `tap`，未读出价格） | `1202 ms`（需视觉排版，自动回退 VLM） | 未完成读价，不计提速 |
| 京东点击「销量」筛选 (`JD-tap`) | `5451 ms` (`[514, 274]`) | **`2079 ms`** (`[510, 274]`) | **`358 ms`** (`[514, 275]` 命中，1px 精度) | Tier 2 **2.62×** / Tier 1.5 **15.2×** |

各列独立计时，不含 OCR、执行、等待或回退开销。京东看价另测 `gpt-6.3-astra`（`low`）直接读出 `¥114.95` 用时 `3176 ms`。这些单次回放不能证明端到端每步稳定在 1–2 秒。

## 4. 旧版保护与运行口径

- 按约定未修改 `~/.local/bin/phone-agent`、`~/.local/share/open-autoglm` 及 Magpie 全局规则。
- `pstream bench --json` 只读展示计划；交互终端执行 `pstream bench --live --json`（可加 `--scenario bluetooth|wechat|shopping`）。
- 本地报告与截图仅保存在 `~/.local/state/phonestream/<session_id>/`，不提交入库。
