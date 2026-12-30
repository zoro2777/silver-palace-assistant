<div align="center">

# Silver Palace Assistant（白银之城日常小助手）

**《白银之城》非侵入式视觉自动化一条龙桌面助手**

简体中文 | **[English](README_EN.md)**

![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?style=flat-square&logo=windows)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python)
![GUI](https://img.shields.io/badge/UI-PySide6%20Fluent-009688?style=flat-square)
![License](https://img.shields.io/badge/License-GPL--3.0-blue?style=flat-square)
![Release](https://img.shields.io/github/v/release/zoro2777/silver-palace-assistant?style=flat-square)

</div>

---

> [!IMPORTANT]
> **非侵入式安全声明**：本项目仅使用 Windows 标准窗口截图 API（`PrintWindow` / `BitBlt`）与前台 `SendInput` 键鼠模拟，**绝不读取/修改游戏内存、绝不注入进程、绝不修改游戏文件**。所有自动截图与日志均内置左下角 **UID 隐私遮罩**。本软件仅供个人学习与自动化研究使用，请合理使用并遵守游戏官方用户协议。

---

## 核心特性

| 模块 | 功能说明 |
| :--- | :--- |
| **一条龙日常编排** | 自动读取「待办事项 · 城中漫游」当前活跃度与任务清单，智能规划达成 `100/100` 活跃度的最短路径；支持悬浮实时 HUD 面板与全局热键（`F9` 启动/停止、`F10` 暂停/恢复）。 |
| **自动战斗 & 反应式排轴** | 战前自动识别「搭档」1~4 号位阵容并合成条件状态机排轴；实时 `<2ms` HSV 视觉捕捉 **黄光右键谐振（招架）** 与 **红光 `Shift` 闪避 + 快速左键闪避反击**、破盾处决及低血量切生存位保命。 |
| **体力刷本（26 副本全收录）** | 支持「按角色培养目标自动拆解副本」与「自定义勾选刷本（即时联动首页队列）」双模式；支持 **双倍 (2x) / 单倍 (1x)** 领奖及精力不足自动降级；战后采用 **类 BetterGI 三段式对齐（原地旋转找信标 → `A/D` 左右平移对齐正中 → 直走按 `F` 领奖并核验「历练成功」）**。 |
| **周常·希尔伯特旅馆（刷满 3000 积分）** | 严格适配旅馆「1 号位单主控持续输出 + 左下角圆形轮盘 2/3/4 号位满能量协战技」规则；内置 21 角色旅馆攻略词条库自动选卡（优先 1 号位主控可用）；支持 **补给商店**（桌上回满血 → 买前几件可购补给 → 自动退出）、**随机事件**（默认第 1 选项直至结束）、**多门优先级**（`首领 > 商店/事件 > 普通战斗 > 困难/无尽/无伤/精英等特殊战斗`）、**类 BetterGI 对齐穿门 + 卡住旋转找 `F` 钩索脱困**，并自动循环直至刷满 `3000/3000` 功绩并逐档领取 **「每周报酬」**（500~3000 档位）。 |
| **城市地产实领核验** | 自动等待「城市地产」界面加载完成，领取前后对比收益数值与冷却状态，确保真实到账。 |
| **一键日常红点 & 自动送礼** | 自动领取城中漫游活跃度宝箱（20/40/60/80/100）、邮件「领取全部」、侦探行令（大月卡）经验与奖励；支持按角色偏好自动送礼，库存不足时在预算内自动补货。 |
| **全 21 角色攻略推荐页** | 内置当前版本全 21 名角色定位、推荐启示/行装套装、主词条、动机/武器、技能加点、输出手法、配队推荐及战斗按键流，支持一键加入培养目标。 |
| **一键检查更新** | 支持在软件首页检查 GitHub Releases 新版本并自动热更新（完整保留本地 `config/` 配置与 `logs/` 日志）。 |

---

## 快速开始

### 方式一：下载便携版 `.exe`（推荐，开箱即用）

1. 前往 [GitHub Releases](https://github.com/zoro2777/silver-palace-assistant/releases/latest) 下载最新的 `SilverPalaceAssistant-vX.X.X-win64.zip`。
2. 解压至不含中文/特殊符号的目录（如 `D:\SilverPalaceAssistant`）。
3. 以 **`1920×1080` 窗口化**（推荐，亦支持 16:9 窗口自动缩放）启动《白银之城》PC 端。
4. 双击 `SilverPalaceAssistant.exe`（需管理员权限以向游戏窗口发送标准前台输入），在首页确认游戏窗口识别状态后点击 **「开始一条龙」** 或按 `F9` 启动。

### 方式二：从源码运行（开发者模式）

需要 Windows 10/11 与 [uv](https://docs.astral.sh/uv/)（会自动托管安装 Python 3.12）：

```powershell
# 1. 克隆仓库
git clone https://github.com/zoro2777/silver-palace-assistant.git
cd silver-palace-assistant

# 2. 同步依赖（含 RapidOCR 本地文字识别与测试工具）
uv sync --python 3.12 --python-preference only-managed --extra ocr --extra dev

# 3. 启动 Fluent 桌面界面
.\.venv\Scripts\sp-assistant.exe gui

# 4. 离线验证排轴仿真（无需启动游戏）
.\.venv\Scripts\sp-assistant.exe combat-sim --team cinderella_kulaidi_sustain --seconds 15 --json

# 5. 运行代码规范与单元测试
.\.venv\Scripts\ruff.exe check src tests
$env:QT_QPA_PLATFORM='offscreen'; .\.venv\Scripts\pytest.exe -q
```

### 自行打包 `.exe` 与便携发布包

```powershell
# 自动使用纯净 PATH 打包 PyInstaller --onedir、运行真机 Qt 窗口冒烟检查并生成 ZIP + SHA256SUMS.txt
powershell -ExecutionPolicy Bypass -File .\build_release.ps1
```

---

## 全局快捷键与推荐游戏设置

- **`F9`**：一键开始 / 停止当前自动化任务
- **`F10`**：暂停 / 恢复执行
- **推荐分辨率**：`1920×1080` 窗口模式（默认 1080p 逻辑坐标系，16:9 如 `1600×900` 自动比例映射）
- **键位要求**：保持游戏默认键位（`W/A/S/D` 移动、`F` 交互/钩索/处决、`LMB` 普攻/重击、`RMB` 谐振/招架、`Shift` 闪避、`E` 战技、`Q` 绝技、`1~4` 切人/旅馆协战、`鼠标中键` 锁敌、`Esc` 菜单）

---

## 项目结构

```text
silver-palace-assistant/
├── assets/
│   ├── game_data/
│   │   ├── characters/          # 全 21 名角色属性、技能、攻略与 combo_keys
│   │   ├── teams/               # 社区排轴模板（YAML 状态机）
│   │   ├── screen_info/         # 1080p 画面识别锚点与路由图（YAML）
│   │   ├── domains.yml          # 26 个历练副本与套装/材料映射
│   │   └── hilbert_hotel_guides.yml # 希尔伯特旅馆各角色催化剂攻略词条表
│   ├── icons/                   # 桌面应用图标
│   └── templates/               # 模板匹配图标素材
├── config/profiles/default.yml  # 默认用户配置模板
├── packaging/                   # PyInstaller 打包规范（排除冲突系统 DLL）
├── src/sp_assistant/
│   ├── combat/                  # 条件状态机战斗引擎、黄/红光检测、自动排轴器
│   ├── core/                    # Win32 非侵入截屏/输入、分辨率映射、路由图、自动更新
│   ├── game/                    # 活跃度智能规划器、体力计划拆解、副本目录
│   ├── gui/                     # PySide6 Fluent 界面、角色攻略页、悬浮 HUD、热键
│   └── tasks/                   # 地产、体力本、希尔伯特旅馆、日常领取、自动送礼任务
└── tests/                       # 单元测试与 GUI 无头冒烟测试
```

---

## 致谢与参考

本项目架构与设计思路参考了以下优秀开源游戏自动化项目及开源组件（所有代码均为针对《白银之城》从零独立编写）：

- **[ZenlessZoneZero-OneDragon](https://github.com/OneDragon-Anything/ZenlessZoneZero-OneDragon)**：参考了基于 YAML 的画面路由图（`screen_info`）、节点式操作编排以及条件状态机战斗排轴思想（状态标记、优先级条件规则与响应中断）。
- **[BetterGI（更好的原神）](https://github.com/babalae/better-genshin-impact)**：参考了开箱即用的桌面端悬浮 HUD / 全局热键交互体验，以及副本/领奖寻路中「旋转镜头定位 → 左右平移对齐正中 → 直走靠近」的对齐思路。
- **[March7thAssistant](https://github.com/moesnow/March7thAssistant)**：参考了结构化命令行接口与模块化日常任务编排方式。
- **[YXHXianYu/MaaSP](https://github.com/YXHXianYu/MaaSP)**（MIT 协议）：参考并适配了 18 种「银河商港 → 礼物」图鉴与 9×2 网格坐标、14 名角色实机验证喜好表，以及「先用库存 → 商港批量采购 → 批量送礼」三阶段规划与银币保留下限思路。
- **[ArsvineZhu/MaaSilverPalace](https://github.com/ArsvineZhu/MaaSilverPalace)**：参考了「2D 后台消息 / 3D 前台托管分离」、语义级付费/抽卡安全红线、音画融合预警与小游戏规则架构设计思路（代码均为纯 Python 独立原创实现）。
- **核心开源库**：[PySide6](https://doc.qt.io/qtforpython-6/)、[PySide6-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets)、[RapidOCR](https://github.com/RapidAI/RapidOCR)、[OpenCV](https://opencv.org/)、[Pydantic](https://docs.pydantic.dev/)、[PyInstaller](https://pyinstaller.org/)。

---

## 开源协议

本项目基于 **[GNU General Public License v3.0 (GPL-3.0)](LICENSE)** 协议开源。
