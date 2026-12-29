"""Structured CLI entrypoint (inspired by March7thAssistant's m7a.exe --json)."""

from __future__ import annotations

import argparse
import json
import sys

from sp_assistant import __version__
from sp_assistant.combat.engine import AutoBattleOperator
from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.context import SPContext
from sp_assistant.game.catalog import GameCatalog
from sp_assistant.game.planner import build_stamina_plan
from sp_assistant.tasks.one_dragon import TASK_CLASSES, run_one_dragon, run_single_task
from sp_assistant.tools.probe import run_environment_probe


def _emit(payload: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sp-assistant",
        description="白银之城日常小助手（1080p 基准 · 非侵入式视觉自动化 · PySide6 Fluent GUI）",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--instance", default="01", help="账号配置实例编号（默认 01）")

    sub = parser.add_subparsers(dest="command")

    p_gui = sub.add_parser("gui", help="启动 PySide6 Fluent 桌面图形界面")
    p_gui.add_argument("--dry-run", action="store_true", help="以离线演练模式打开桌面界面")

    sub.add_parser("startOneDragon", help="BetterGI 风格快捷命令：直接执行一条龙日常")
    sub.add_parser("start", help="BetterGI 风格快捷命令：打开桌面图形界面")

    p_probe = sub.add_parser("probe", help="运行 Phase 0 实机环境探针（窗口/1080p/权限/截屏）")
    p_probe.add_argument("--dry-run", action="store_true", help="使用离线模拟窗口运行探针")
    p_probe.add_argument("--no-save", action="store_true", help="不保存测试截图")
    p_probe.add_argument("--json", action="store_true", help="JSON 格式输出")

    p_run = sub.add_parser("run", help="执行一条龙或单个日常/周常任务")
    p_run.add_argument(
        "target",
        choices=["one_dragon", *TASK_CLASSES.keys()],
        help="要运行的任务 ID 或 one_dragon",
    )
    p_run.add_argument("--dry-run", action="store_true", help="离线演练模式（不触碰真实键鼠）")
    p_run.add_argument("--json", action="store_true", help="JSON 格式输出")

    p_plan = sub.add_parser("plan", help="预览当前配置生成的体力刷本计划")
    p_plan.add_argument("--json", action="store_true", help="JSON 格式输出")

    p_sim = sub.add_parser("combat-sim", help="离线仿真验证社区配队与战斗排轴")
    p_sim.add_argument("--team", default="burn_break_afu", help="配队 ID（assets/game_data/teams/*.yml）")
    p_sim.add_argument("--seconds", type=float, default=15.0, help="仿真时长（秒）")
    p_sim.add_argument("--json", action="store_true", help="JSON 格式输出")

    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None or args.command in ("gui", "start"):
        from sp_assistant.gui.app import launch_gui

        gui_dry_run = bool(getattr(args, "dry_run", False))
        return launch_gui(instance_id=args.instance, dry_run=gui_dry_run)

    if args.command == "startOneDragon":
        ctx = SPContext(
            instance_id=args.instance,
            dry_run=False,
            log_callback=lambda line: print(line),
        )
        summary = run_one_dragon(ctx)
        return 0 if summary.status.value == "success" else 1

    if args.command == "probe":
        ctx = SPContext(instance_id=args.instance, dry_run=args.dry_run)
        report = run_environment_probe(ctx, save_capture=not args.no_save)
        _emit(report.to_dict(), as_json=args.json)
        return 0 if report.window_found else 2

    if args.command == "plan":
        ctx = SPContext(instance_id=args.instance, dry_run=True)
        gd = ctx.assets_dir / "game_data"
        plan = build_stamina_plan(ctx.profile.stamina, GameCatalog(gd), CombatAssetRepository(gd))
        payload = {
            "mode": ctx.profile.stamina.mode,
            "team_id": ctx.profile.stamina.team_id,
            "total_stamina": sum(p.total_stamina for p in plan),
            "items": [
                {
                    "domain_id": p.domain_id,
                    "domain_name": p.domain_name,
                    "runs": p.runs,
                    "reward_multiplier": p.reward_multiplier,
                    "stamina_per_run": p.stamina_per_run,
                    "total_stamina": p.total_stamina,
                    "reason": p.reason,
                }
                for p in plan
            ],
        }
        _emit(payload, as_json=args.json)
        return 0

    if args.command == "combat-sim":
        ctx = SPContext(instance_id=args.instance, dry_run=True)
        repo = CombatAssetRepository(ctx.assets_dir / "game_data")
        op = AutoBattleOperator(ctx, repo, team_id=args.team)
        summary = op.simulate(max_seconds=args.seconds)
        payload = {
            "team_id": summary.team_id,
            "team_name": op.team.name,
            "members": op.team.members,
            "duration_sec": summary.duration_sec,
            "loops_completed": summary.loops_completed,
            "total_inputs": summary.total_inputs,
            "sample_events": [
                {
                    "t": e.sim_time_sec,
                    "char": e.active_character,
                    "op": e.op,
                    "key": e.key_sent,
                    "comment": e.comment,
                }
                for e in summary.events[:20]
            ],
        }
        _emit(payload, as_json=args.json)
        return 0

    if args.command == "run":
        ctx = SPContext(
            instance_id=args.instance,
            dry_run=args.dry_run,
            log_callback=(None if args.json else lambda line: print(line)),
        )
        if args.target == "one_dragon":
            summary = run_one_dragon(ctx)
            if args.json:
                _emit(summary.to_dict(), as_json=True)
            return 0 if summary.status.value == "success" else 1
        res = run_single_task(ctx, args.target)
        payload = {
            "op_name": res.op_name,
            "status": res.status.value,
            "message": res.message,
            "elapsed_sec": res.elapsed_sec,
            "steps": res.steps_executed,
            "data": res.data,
        }
        if args.json:
            _emit(payload, as_json=True)
        else:
            print(f"\n结果: {res.status.value} — {res.message}")
        return 0 if res.status.value in ("success", "skipped") else 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
