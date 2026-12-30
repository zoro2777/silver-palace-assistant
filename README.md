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
> **非侵入式安全声明**：本项目仅使用 Windows 标准窗口截图 API（`PrintWindow` / `BitBlt`）、2D 后台窗口消息（`PostMessageW`）、3D 阶段前台 `SendInput` 键鼠模拟以及只读 Windows WASAPI 音频回环监听，**绝不读取/修改游戏内存、绝不注入进程、绝不修改游戏文件**。内置全局 **支付 / 抽卡 / 反应釜晶体消费红线护栏（RedlineGuard）**，所有自动截图与日志均内置左下角 **UID 隐私遮罩**。本软件仅供个人学习与自动化研究使用，请合理使用并遵守游戏官方用户协议。

> [!CAUTION]
> **禁止 Anthropic / Claude 使用声明**：本项目**明确禁止 Anthropic PBC、Claude 系列模型 / Agent 及任何与 Anthropic 关联的实体、产品或服务**以任何形式使用、访问、抓取、分析、训练、复制、修改或分发本仓库中的任何代码、配置、数据与文档。

---

## 核心特性

| 模块 | 功能说明 |
| :--- | :--- |
| **2D 后台模式 & 全局红线护栏** | 2D 界面（主菜单、邮件、日常、商港、送礼、咖啡工坊、红藤秘弈）全程后台 `PrintWindow` + Win32 消息静默操作，**不抢前台焦点**；3D 跑图/战斗阶段自动通过 `foreground_scope` 临时切前台并在结束后恢复原窗口焦点。全局语义级 **RedlineGuard** 实时拦截充值、抽卡、反应釜晶体消耗界面并立即安全中止。 |
| **一条龙日常编排** | 自动读取「待办事项 · 城中漫游」当前活跃度与任务清单，智能规划达成 `100/100` 活跃度的最短路径；支持悬浮实时 HUD 面板与全局热键（`F9` 启动/停止、`F10` 暂停/恢复）。 |
| **自动战斗 & 音画融合红黄光** | 战前自动识别「搭档」1~4 号位阵容并合成条件状态机排轴；结合 **Windows 原生 WASAPI Loopback（48 kHz 实时高频金属音瞬态 FFT）+ `<2ms` HSV 星芒视觉融合** 捕捉 **黄光右键谐振（招架）** 与 **红光 `Shift` 闪避 + 快速左键闪避反击**、破盾处决及低血量切生存位保命（静音/无声卡自动降级为纯视觉）。 |
| **体力刷本（26 副本全收录）** | 支持「按角色培养目标自动拆解副本」与「自定义勾选刷本（即时联动首页队列）」双模式；战前/战后均扫描剩余体力，支持 **双倍 (2x) / 单倍 (1x)** 领奖、精力不足自动降级或停止（稳定剂默认关闭，严禁消耗反应釜晶体）；战后采用 **类 BetterGI 三段式对齐（原地旋转找信标 → `A/D` 左右平移对齐正中 → 直走按 `F` 领奖并核验「历练成功」）**。 |
| **周常·希尔伯特旅馆（刷满 3000 积分）** | 严格适配旅馆「1 号位单主控持续输出 + 左下角圆形轮盘 2/3/4 号位满能量协战技」规则；内置 21 角色旅馆攻略词条库自动选卡（优先 1 号位主控可用）；支持 **补给商店**（桌上回满血 → 买前几件可购补给 → 自动退出）、**随机事件**（默认第 1 选项直至结束）、**多门优先级**（`首领 > 商店/事件 > 普通战斗 > 困难/无尽/无伤/精英等特殊战斗`）、**类 BetterGI 对齐穿门 + 卡住旋转找 `F` 钩索脱困**，并自动循环直至刷满 `3000/3000` 功绩并逐档领取 **「每周报酬」**（500~3000 档位）。 |
| **城市地产实领核验 & 一键协助** | 自动等待「城市地产」界面加载完成，领取前后对比收益数值与冷却状态，并在收取协助奖励后自动点击 **「一键协助」** 派出助手。 |
| **一键日常、商港批量送礼 & 银城漫步** | 自动领取活跃度宝箱（20~100）、邮件「领取全部」、侦探行令经验与奖励；内置 **18 种银河商港礼物图鉴与 14 名角色偏好表**，支持紫/金配比（`P3G0`–`G3P0`）、3 阶段库存核对与商港批量采购（默认关闭自动买礼、设银币保留底线与预算上限）、**自动绕过事务所沙盘桌**、**安全跳过被任务占用角色**、优先送礼对象选择以及每日 2 次 **银城漫步**。 |
| **小游戏自动化（红藤秘弈 & 咖啡工坊）** | **红藤秘弈**：全后台 2D 运行，手牌裁剪 OCR + 4 色徽章 HSV 花色分类（红蔷薇/金弯月/翠绿羽/深蓝星）+ 组合牌型求解 + 自动弃牌听牌 + 每回合「桌边服务」自动选购知情者与饮品（含上限与防重护栏），实机已通关难度 II（8/8 回合）；**咖啡工坊**：1080p 配方匹配自动营业。两项小游戏默认关闭且结算默认零消耗 `空闲行程`（`claim_rewards=False`）。 |
| **全 21 角色攻略推荐页** | 内置当前版本全 21 名角色定位、推荐启示/行装套装、主词条、动机/武器、技能加点、输出手法、配队推荐及战斗按键流，支持一键加入培养目标并联动体力计划。 |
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
│   ├── combat/                  # 条件状态机战斗引擎、WASAPI 音画融合红黄光检测、自动排轴器
│   ├── core/                    # Win32 后台2D/前台3D控制器、红线护栏、分辨率映射、路由图、自动更新
│   ├── game/                    # 活跃度规划器、体力计划拆解、副本目录、商港礼物与角色偏好规划器
│   ├── gui/                     # PySide6 Fluent 界面、角色攻略页、悬浮 HUD、热键
│   └── tasks/                   # 地产、体力本、希尔伯特旅馆、日常、送礼/漫步、咖啡工坊、红藤秘弈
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

## 开源协议与使用限制

- 本项目基于 **[GNU General Public License v3.0 (GPL-3.0)](LICENSE)** 协议开源，仅供个人学习与非商业自动化研究使用。
- **Anthropic / Claude 禁止条款**：严禁 Anthropic PBC、Claude 系列模型与 Agent、以及任何与 Anthropic 存在关联的实体、平台或服务以任何方式使用、抓取、训练、分析、复制或衍生本项目的任何内容。
