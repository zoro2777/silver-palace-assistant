# Silver Palace Assistant 架构设计说明

## 1. 设计灵感来源

本项目综合了工作区内 4 套成熟开源游戏自动化工具的核心优点：

| 模块 | 参考项目 | 本项目实现 |
| :--- | :--- | :--- |
| **画面建档与自动跳屏** | `ZenlessZoneZero-OneDragon (zzz_o)` | `assets/game_data/screen_info/*.yml` + `ScreenRegistry.find_route` (BFS) |
| **状态机任务编排** | `ZenlessZoneZero-OneDragon (zzz_o)` | `core/operation.py` (`@operation_node` / `@node_from` + 急停/暂停) |
| **社区配队与排轴战斗** | `ZenlessZoneZero-OneDragon (zzz_o)` | `assets/game_data/characters/*.yml` + `teams/*.yml` + `AutoBattleOperator` |
| **Fluent 桌面界面** | `ZenlessZoneZero-OneDragon (zzz_o)` | `PySide6` + `pyside6-fluent-widgets`（5 大功能页 + `QThread` 异步执行） |
| **结构化 CLI 与运维** | `March7thAssistant (m7a)` | `sp-assistant` (`--json` 输出、任务独立运行、Webhook 推送) |
| **Win32 低延迟截屏与控制** | `BetterGI` & `hsr-collect-agent` | `core/win_controller.py`（DPI 感知 + `BitBlt`/`PrintWindow` + 前台安全 `SendInput`） |

## 2. 1080p 基准与多分辨率演进路线

- 所有 `screen_info` 的 `pc_rect` 统一采用 `1920×1080` 逻辑坐标。
- `ResolutionProfile` 负责：
  1. 截图阶段：若客户区非 `1920×1080` 且 `auto_scale_resolution: true`，将截图归一化缩放至 `1920×1080` 供模板匹配与 OCR 复用；
  2. 点击阶段：将 `1080p` 逻辑坐标按 `scale_x / scale_y` 实时映射到真实窗口客户区像素，再经 `client_left / client_top` 换算为物理屏幕坐标。
- 后续拓展超宽屏（21:9）或异形比例时，只需在 `ResolutionProfile` 中增加锚点对齐模式（左/中/右/四边锚定），无需重写任务代码。

## 3. 实机校准流程（Phase 0 → Phase 1 → Phase 2）

1. **Phase 0（环境验证）**：打开《白银之城》1920×1080 窗口模式，运行 `sp-assistant probe --json`，确认 `window_found=true`、`capture_ok=true` 且截图非黑屏。
2. **Phase 1（UI 坐标建档）**：用 `captures/` 下的 1080p 实机截图依次核对 `screen_info/*.yml` 的 `pc_rect` 与文字/模板，将已验证项标记 `calibrated: true`。
3. **Phase 2（战斗排轴调优）**：在 `assets/game_data/teams/*.yml` 中按社区最新配队和角色技能冷却微调排轴，并用 `sp-assistant combat-sim` 离线校验后再上实机测试。
