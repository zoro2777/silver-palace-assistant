# Silver Palace Assistant（白银之城日常小助手）

> 参考 `ZenlessZoneZero-OneDragon`（`one_dragon` 画面路由 + 状态机 + YAML 战斗排轴 + Fluent GUI）、`March7thAssistant`（结构化 CLI 与运维编排）及 `BetterGI`（Win32 截屏与键鼠控制）构建的《白银之城》非侵入式视觉自动化助手。

## 核心特性（v0.1 架构）

- **1080p 基准 + 多分辨率可扩展**：所有画面区域与点击坐标均以 `1920×1080` 为逻辑蓝本，底层 `ResolutionProfile` 自动按目标窗口客户区尺寸做比例映射，后续可平滑扩展多分辨率/自动识别。
- **非侵入式视觉与输入**：仅使用标准 Win32 窗口截图（`BitBlt` / `PrintWindow`）与前台安全 `SendInput` 键鼠控制，自带紧急停止支持，不读取或修改任何游戏内存。
- **社区配队 & 排轴自动战斗引擎**（参考 `zzz_o`）：
  - `assets/game_data/characters/*.yml` 定义角色定位、反应釜属性、技能键位与冷却；
  - `assets/game_data/teams/*.yml` 定义社区配队、起手轴、循环优先级及「化解/奇袭/处决/滑铲取消」等触发策略；
  - 支持离线 Dry-Run 排轴仿真验证。
- **五大核心日常/周常模块**：
  1. **收房产**：自动领取地产收益/古董币并检查补派驻。
  2. **体力本智能规划**：支持「按角色培养目标自动拆解副本」与「自定义刷本清单」两种模式，支持**单倍 (1x) / 双倍 (2x)** 领奖切换。
  3. **周常「希尔伯特旅馆」**：支持完整推进或第一层速刷周常积分策略，自动处理事件/战斗/祝福选择。
  4. **一键清日常红点**：城中漫游活跃度（100 步里程碑）、邮件、大月卡（战令/纪行）。
  5. **自动送礼 + 缺货自动购买**：按角色偏好送礼，当库存不足且开启自动补货时，在每日预算上限内自动前往商店购买并继续送礼。
- **PySide6 Fluent GUI + 结构化 CLI**：提供现代 Fluent 风格桌面界面，以及支持 `--json` 的命令行与 Phase 0 实机环境探针。

## 快速开始

### 方式一：直接双击 `.exe` 启动（推荐）

运行过一次打包脚本后，直接双击即可打开无黑框 Fluent 桌面界面（自带管理员权限清单，支持自动识别 `1600×900` / `1920×1080` 窗口）：
```
dist\SilverPalaceAssistant\SilverPalaceAssistant.exe
```

如需自行重新打包 `.exe`：
```powershell
powershell -ExecutionPolicy Bypass -File .\build_exe.ps1
```

### 方式二：开发者模式（`uv`）

```powershell
# 1. 创建环境并安装依赖（推荐 uv，含本地 OCR）
uv sync --python 3.12 --python-preference only-managed --extra ocr --extra dev

# 2. 启动桌面 GUI
.\.venv\Scripts\sp-assistant.exe gui

# 3. 运行 Phase 0 实机环境探针（所有截图自动涂黑左下角 UID）
.\.venv\Scripts\sp-assistant.exe probe --json

# 4. 离线验证社区排轴（无需启动游戏）
.\.venv\Scripts\sp-assistant.exe combat-sim --team cinderella_kulaidi_sustain --seconds 15 --json
```

## 从 0 校准到实机运行（下一步清单）

1. 以 **1920×1080 窗口模式** 启动《白银之城》PC 端。
2. 在 GUI「环境探针与画面建档」页或 CLI 运行 `sp-assistant probe`，记录真实窗口标题与进程名并确认截图非黑屏。
3. 依次在游戏关键界面（大世界、主菜单、房产、体力本、战斗、希尔伯特旅馆、城中漫游、邮件、大月卡、好友送礼、礼物商店）截图，完善 `assets/game_data/screen_info/*.yml` 中的真实 `1080p` 坐标和 `assets/templates/` 模板图片。
4. 按你的主力阵容微调 `assets/game_data/teams/*.yml` 排轴，关闭 `dry_run` 后即可全自动运行。
