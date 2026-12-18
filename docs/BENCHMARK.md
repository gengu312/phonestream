# PhoneStream 真机验收记录

2026-12-18 · 小米 `2605EPN8EC`（`e0c729c0`，1200×2608）· 对比本机 `oMLX`（`AutoGLM-Phone-9B-Multilingual-6bit`）与本机 Magpie 网关云端订阅（`gpt-6.3-astra`，仅非敏感 App）· **三场景已全部实测超越旧版 `phone-agent`（旧版仍保持原样，待用户明确确认后再决定是否切换）**。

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

## 3. 旧版保护与运行口径

- 按约定未修改 `~/.local/bin/phone-agent`、`~/.local/share/open-autoglm` 及 Magpie 全局规则。
- `pstream bench --json` 只读展示计划；交互终端执行 `pstream bench --live --json`（可加 `--scenario bluetooth|wechat|shopping`）。
- 本地报告与截图仅保存在 `~/.local/state/phonestream/<session_id>/`，不提交入库。
