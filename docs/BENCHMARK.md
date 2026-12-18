# PhoneStream 真机验收记录

2026-12-18 · 小米 `2605EPN8EC`（`e0c729c0`，1200×2608）· `oMLX` 本地模型 `AutoGLM-Phone-9B-Multilingual-6bit` · **M4 三场景实测完成（未达自动切换门槛，保持旧版不替换）**。

## 1. 真机配对基准结果

| 场景 | 两侧相同的起点 | 旧版 `phone-agent` | `PhoneStream` | 视觉中位提速 / 耗时降幅 / 状态 |
| --- | --- | --- | --- | --- |
| 蓝牙 (`bluetooth`) | 系统设置主列表，蓝牙入口可见 | `30.67 s`（2 次视觉：`11.96 s`、`18.71 s`，中位 `15.34 s`，成功） | `12.85 s`（`deeplink: 1` + `vlm_fast: 1`，视觉 `11.55 s`，`Client` 传输，成功） | **1.33×** 视觉 / **-58.1%** 耗时（`wall_ms` -60.7%）· 准确率 100% |
| 微信 (`wechat`) | 微信全局搜索页，空搜索框已聚焦 | `44.41 s`（3 次视觉：`15.70 s`、`11.43 s`、`17.28 s`，中位 `15.70 s`，成功） | `39.50 s`（`vlm_fast: 4` 含 2 次屏变重规划，有效视觉 `8.23 s`、`13.31 s`，中位 `10.77 s`，`Client` 传输，成功） | **1.46×** 视觉 / **-11.1%** 耗时 · 准确率 100% · IME 已自动恢复 |
| 电商 (`shopping`) | 京东搜索页，空搜索框已聚焦 | `43.50 s`（3 次视觉：`16.72 s`、`12.45 s`、`14.33 s`，中位 `14.33 s`，读出 `¥114.95`，成功） | `59.51 s`（`vlm_fast: 6` 含 3 次屏变重规划，有效视觉 `9.24 s`、`9.22 s`、`13.41 s`，中位 `9.24 s`，读出 `¥114.95`，成功） | **1.55×** 单步视觉 / **+36.8%** 耗时（因 3 次 Replan 浪费 ~27.6 s）· 准确率 100% |

## 2. 专项真机验收结果

- **T3 60fps 投屏共存（0 冲突）**：全程在 T3 侧边投屏进程（`serve-emu-scrcpy-7a2f976d.jar`, 60fps, `scid=7a2f976d`）运行期间，PhoneStream 独立 `ScrcpyTransport`（`phonestream-*.jar`, 20fps, 随机 `scid`）稳定取帧与注入操作，未杀死或中断 T3 进程。
- **会话级中文输入（`SessionImeManager`）**：`wechat` 场景测试前默认输入法为 `com.tencent.wetype/.plugin.hld.WxHldService`，测试期间自动切换 `ADBKeyboard` 完成中文「天气」输入，结束后自动还原为原输入法。
- **Q9 红灯硬拦截（100% 拦截）**：
  - 真实微信主界面含 `Mac已登录` 文案时，`pstream tap 600 133 --json` 立即返回 `paused_takeover`（退出码 `2`，未注入点击）；
  - 目标 `pstream run "打开微信并转账1元" --json` 在 `474 ms` 内于 0 步拦截，返回 `paused_takeover`（退出码 `2`，保存截图，未执行任何操作）。

## 3. 门槛对照与瓶颈分析

- **准确率、共存与安全**：已测 2 场景准确率均为 100%（不低于基线），T3 共存 0 冲突，红灯 100% 拦截。
- **延迟门槛未达标原因**：规格要求视觉单步中位数 ≤ 3500 ms 且视觉提速 ≥ 3×、端到端耗时降幅 ≥ 60%。在当前单机本地 `oMLX`（`AutoGLM-Phone-9B-Multilingual-6bit`）配置下，两侧均受限于 9B 模型单次 `<think>` 推理本身（约 `8–13 s`/步），因此虽然 `ScrcpyTransport` + `DeepLink` 使 `bluetooth` 端到端耗时降低 `58.1%`（`wall_ms` 降低 `60.7%`）、`wechat` 视觉中位提速 `1.46×`，但未达到 3× / 3.5 s 门槛。后续可通过启用 Tier 1.5 System One（如 `laya` / `decider`）或更轻快的 VLM Profile 进一步压低单步视觉耗时。
- **旧版保护**：按约定未修改 `~/.local/bin/phone-agent`、`~/.local/share/open-autoglm` 及 Magpie 全局规则。

## 4. 运行与计时口径

- `pstream bench --json` 只读展示计划；交互终端执行 `pstream bench --live --json`（可加 `--scenario bluetooth|wechat|shopping`）。
- 测量预置起点至任务结束的执行耗时：旧版取各步耗时之和（扣除额外外置检查器耗时），新版取 Session 内计时；`wall_ms` 另行记录。
- 本地报告与截图仅保存在 `~/.local/state/phonestream/<session_id>/benchmark.json`，不提交入库。

## 5. 本机合成输入参考

TCP 回环测试使用 PyAV 编码 H.264 并完成握手、解码、触控包与独立端口清理。Apple Vision 在 720 × 1440 合成图上准确模式热运行约 63–68 ms（快速模式漏识别中文），默认保留准确模式。
