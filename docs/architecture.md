# Silver Palace Assistant 架构设计说明

## 1. 模块架构总览

本项目是面向《白银之城》（Silver Palace）的非侵入式 Windows 桌面视觉自动化助手，核心分为五层：

| 层级 | 模块路径 | 职责说明 |
| :--- | :--- | :--- |
| **硬件抽象与窗口控制** | `src/sp_assistant/core/win_controller.py`、`audio_detector.py` | 仅使用标准 Win32 API（DPI 感知、`PrintWindow`/`BitBlt`、`PostMessageW` 2D 静默后台与 `SendInput` 3D 前台作用域）及 WASAPI Loopback 48kHz 音频瞬态检测。 |
| **视觉与安全护栏** | `src/sp_assistant/core/vision.py`、`resolution.py`、`redline_guard.py`、`screen.py` | 1080p 逻辑坐标归一化、RapidOCR/OpenCV 模板匹配、屏幕路由图（`assets/game_data/screen_info/*.yml` + BFS）以及全局充值/抽卡/晶体红线拦截。 |
| **状态机与一条龙编排** | `src/sp_assistant/core/operation.py`、`context.py`、`config.py` | `@operation_node` / `@node_from` 声明式任务图、急停/暂停控制、多账号配置管理（`config/01/`）与智能日常活跃度规划。 |
| **自动战斗与玩法任务** | `src/sp_assistant/combat/`、`src/sp_assistant/tasks/` | 社区排轴条件状态机、音画融合红黄光反击、26 副本自动刷体力、希尔伯特旅馆全流程（含高难启示模板+长按自建库定轨、50Hz 视觉急停、防卡门、住宿激励）、城市地产、商港送礼/漫步、咖啡工坊与红藤秘弈。 |
| **Fluent GUI 与热更新** | `src/sp_assistant/gui/`、`updater.py` | PySide6 + QFluentWidgets 桌面端、左下角半透明悬浮 HUD、全局热键（`F9`/`F10`）以及 GitHub Releases 在线热更新器。 |

## 2. 1080p 逻辑坐标基准与多分辨率适配

- 所有 `assets/game_data/screen_info/*.yml` 的 `pc_rect` 统一采用 `1920×1080` 逻辑坐标。
- `ResolutionProfile` 负责：
  1. **截图归一化**：当客户区非 `1920×1080` 且开启 `auto_scale_resolution` 时，将截图缩放至 `1920×1080` 供模板匹配与 OCR 复用；
  2. **输入映射**：将 `1080p` 逻辑坐标按 `scale_x / scale_y` 实时换算至实际窗口客户区坐标，再叠加 `client_left / client_top` 转为物理屏幕坐标。

## 3. 离线校验与开发调试流程

1. **环境探针**：打开《白银之城》`1920×1080` 窗口化/无边框模式，运行 `sp-assistant probe --json` 验证窗口识别与非黑屏截屏。
2. **离线回归测试**：提交前运行 `ruff check src tests` 与 `pytest -q`，确保所有核心状态机、视觉算法、配置与 GUI 冒烟测试通过。
3. **打包发布**：运行 `.\build_release.ps1` 自动构建 `--onedir` 便携包、执行真实 Qt 窗口冒烟验证并生成带 SHA256 的发行压缩包。
