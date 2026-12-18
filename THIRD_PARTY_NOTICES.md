# Third-Party Notices & Open-Source Licenses / 第三方开源协议说明

PhoneStream is dual-licensed under the [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0) and the [PhoneStream Commercial License](COMMERCIAL-LICENSE.md). This document lists the direct third-party dependencies declared in [`pyproject.toml`](pyproject.toml), external on-demand components, and clean-room protocol/architectural references used by PhoneStream.

PhoneStream 采用 [GNU AGPL-3.0](LICENSE) 与[商业双协议](COMMERCIAL-LICENSE.md)。本文档基于 [`pyproject.toml`](pyproject.toml) 与仓库实际代码引用，列出本项目涉及的第三方依赖、按需下载组件及协议兼容参考。

---

## 1. Direct Python Dependencies / Python 直接依赖

| Package | Version Spec | License | Scope & Usage in PhoneStream |
| :--- | :--- | :--- | :--- |
| **Pillow** | `>=10` | MIT-CMU | Image decoding, scaling, JPEG encoding, and frame-diff comparison (`src/phonestream/transport/device.py`, `src/phonestream/perception/ocr.py`). |
| **httpx** | `>=0.27` | BSD-3-Clause | HTTP client for OpenAI-compatible VLM endpoints, System One decision endpoints, and `scrcpy-server` download (`src/phonestream/models/client.py`, `src/phonestream/models/decision.py`, `src/phonestream/transport/server.py`). |
| **av (PyAV)** | `>=14` | BSD-3-Clause | H.264 video stream decoding in `ScrcpyTransport` (`src/phonestream/transport/scrcpy.py`). **Note**: Official PyAV binary wheels default to linking LGPL-licensed FFmpeg libraries. |
| **mcp** | `>=1.12,<2` | MIT | Model Context Protocol `stdio` server implementation (`src/phonestream/mcp_server.py`). |
| **filelock** | `>=3.16` | MIT | Cross-process file locking for the managed loopback `scrcpy` daemon (`src/phonestream/transport/daemon.py`). |
| **pyobjc-framework-Vision** | `>=11` | MIT | macOS only (`sys_platform == 'darwin'`). Native Apple Vision OCR backend (`src/phonestream/perception/ocr.py`). |
| **rapidocr-onnxruntime** | `>=1.4` | Apache-2.0 | Non-macOS (`sys_platform != 'darwin'`). Cross-platform ONNX OCR fallback (`src/phonestream/perception/ocr.py`). |

Development-only tools declared under `[dependency-groups].dev` in `pyproject.toml` (`pytest`, MIT; `ruff`, MIT) are not required at runtime.

---

## 2. External On-Demand Component (Not Vendored) / 外部按需下载组件（未入库）

| Component | Upstream Project | License | Integration Model |
| :--- | :--- | :--- | :--- |
| **scrcpy-server** (`v3.3.4`) | Genymobile / `scrcpy` | Apache-2.0 | **Not vendored in this repository.** PhoneStream does not include or redistribute `scrcpy` source code or binaries. Users may optionally run `pstream doctor --fetch-server` to download the official release jar (verified by SHA-256) into `~/.cache/phonestream/` and communicate with it over a local loopback socket using an isolated random `scid` (`src/phonestream/transport/server.py`, `src/phonestream/transport/scrcpy.py`). |
| **ADBKeyBoard** (optional on-device IME) | [senzhk/ADBKeyBoard](https://github.com/senzhk/ADBKeyBoard) | GPL-2.0 | **Not bundled or redistributed.** Required only on the Android device for non-ASCII / Chinese text input; users install it independently from the upstream repository and PhoneStream communicates via Android `am broadcast` (`src/phonestream/transport/device.py`). |

---

## 3. Protocol Compatibility & Architectural References (Clean-Room) / 协议兼容与架构参考（Clean-room 适配，未复制源码）

The following projects and model/decision protocols are referenced purely for wire-format compatibility, prompt/output parsing, or architectural inspiration. No source code from these projects has been copied into PhoneStream:

以下项目仅用于输出协议兼容、接口适配或架构思路参考，均为独立 Clean-room 实现，未复制任何上游源码：

- **Open-AutoGLM** (Zhipu AI, Apache-2.0): Clean-room action-expression parser (`do(...)` / `finish(...)`) in `src/phonestream/models/adapters.py` (`autoglm` adapter) and local baseline comparison in `src/phonestream/bench/runner.py`.
- **Qwen-VL / MAI-UI**: Clean-room parsing of `<tool_call>`, `<answer>`, and `mobile_use` JSON outputs in `src/phonestream/models/adapters.py` (`qwen_vl` adapter).
- **Ollaya / Laya**: Local Tier 1.5 System One decision endpoint protocol (`http://127.0.0.1:11435/v1/systemone`) supported in `src/phonestream/config.toml` and `src/phonestream/models/decision.py`.
- **Perplexity Decider**: Opt-in cloud System One decision API compatibility (`pplx-decider-v1.3`, `pplx-decider-flash-v1.3`) in `src/phonestream/config.toml` and `src/phonestream/models/decision.py`.
- **TypeSafe Jev**: Opt-in System One decision API compatibility (`jev-latest`) in `src/phonestream/config.toml` and `src/phonestream/models/decision.py`.

---

## 4. License Compatibility / 协议兼容性说明

All upstream licenses listed above — permissive licenses (**MIT**, **MIT-CMU**, **BSD-3-Clause**, **Apache-2.0**) and **LGPL** (for FFmpeg libraries linked by official PyAV wheels) — are one-way compatible with PhoneStream's [GNU AGPL-3.0](LICENSE) open-source license as well as the original authors' [Commercial Dual License](COMMERCIAL-LICENSE.md).

上述上游依赖与组件所采用的开源协议（MIT / MIT-CMU、BSD-3-Clause、Apache-2.0，以及 PyAV 官方 wheel 默认链接的 LGPL FFmpeg）均单向兼容本项目的 [GNU AGPL-3.0](LICENSE) 开源协议及原作者提供的[商业双协议](COMMERCIAL-LICENSE.md)。
