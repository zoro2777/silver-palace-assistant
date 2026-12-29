# Silver Palace Assistant — Agent & Developer Conventions

本仓库是《白银之城》（Silver Palace）非侵入式视觉自动化助手。任何协作者或 AI Agent 在本仓库开发时需遵守以下约定：

1. **严格非侵入式原则**：仅允许使用标准系统截屏（Win32 `BitBlt`/`PrintWindow`/WGC）与标准系统输入（`SendInput`）；禁止任何内存读写、进程注入或反作弊绕过代码。
2. **1080p 逻辑坐标基准**：`assets/game_data/screen_info/*.yml` 中所有 `rect` 统一采用 `1920×1080` 逻辑像素 `[x1, y1, x2, y2]`，运行时由 `sp_assistant.core.resolution.ResolutionProfile` 动态换算至实际客户区尺寸。
3. **资源安全护栏**：
   - 自动购礼必须受 `daily_budget_cap` 硬上限约束；
   - 默认严禁使用稀缺抽卡晶体兑换体力（除非用户显式开启）；
   - 所有任务类均须支持 `dry_run` 模式与 `ctx.should_stop()` 中断检查，保证可测试且可随时急停。
4. **资产与代码分离**：
   - 画面定位与路由写在 `assets/game_data/screen_info/*.yml`；
   - 角色资料与社区排轴写在 `assets/game_data/characters/*.yml` 与 `assets/game_data/teams/*.yml`；
   - 副本与礼物目录写在 `assets/game_data/domains.yml` 与 `assets/game_data/gifts.yml`。
5. **测试要求**：提交前运行 `uv run pytest` 确保全部单元测试与 GUI offscreen 冒烟测试通过。
