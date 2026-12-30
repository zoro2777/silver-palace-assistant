"""Tests for smart daily planner, auto squad rotation synthesis, window self-exclusion, and updater."""

from __future__ import annotations

import zipfile
from pathlib import Path

from sp_assistant.combat.auto_planner import (
    resolve_character_id_from_text,
    synthesize_team_rotation,
)
from sp_assistant.combat.engine import AutoBattleOperator
from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.context import SPContext
from sp_assistant.core.resolution import Rect
from sp_assistant.core.updater import (
    ReleaseInfo,
    is_newer_version,
    launch_self_updater_and_exit,
    parse_semver,
)
from sp_assistant.core.win_controller import _is_excluded_process
from sp_assistant.game.daily_planner import (
    DailyQuestEntry,
    parse_daily_quests_from_ocr,
    solve_minimum_daily_plan,
)


def test_excluded_processes_ignore_assistant_and_launcher():
    assert _is_excluded_process("silverpalaceassistant.exe") is True
    assert _is_excluded_process("silverpalacelauncherglobal.exe") is True
    assert _is_excluded_process("msedge.exe") is True
    assert _is_excluded_process("silverpalaceclient-win64-shipping.exe") is False


def test_daily_quest_ocr_parsing_and_minimum_effort_solver():
    # Realistic live OCR hits from 待办事项 -> 城中漫游 (70/100 activity)
    ocr_hits = [
        ("累计消耗150点精力", 1.0, Rect(547, 321, 758, 351)),
        ("+60", 1.0, Rect(1306, 349, 1371, 384)),
        ("前往", 1.0, Rect(1509, 346, 1580, 386)),
        ("进度60/150", 1.0, Rect(545, 395, 698, 421)),
        ("向任意角色送出1份礼物", 1.0, Rect(547, 491, 801, 517)),
        ("+20", 1.0, Rect(1309, 518, 1370, 550)),
        ("前往", 1.0, Rect(1509, 514, 1580, 555)),
        ("进度0/1", 1.0, Rect(543, 560, 659, 592)),
        ("通关1次希尔伯特旅馆", 1.0, Rect(546, 659, 777, 685)),
        ("+80", 1.0, Rect(1306, 684, 1371, 720)),
        ("前往", 1.0, Rect(1509, 682, 1580, 722)),
        ("获取3个采集物", 1.0, Rect(546, 825, 707, 854)),
        ("+20", 1.0, Rect(1305, 835, 1371, 865)),
    ]
    quests = parse_daily_quests_from_ocr(ocr_hits)
    assert len(quests) == 4
    by_title = {q.title: q for q in quests}
    assert by_title["累计消耗150点精力"].mapped_task_id == "stamina_farm"
    assert by_title["累计消耗150点精力"].remaining_stamina == 90
    assert by_title["向任意角色送出1份礼物"].mapped_task_id == "affinity_gift"
    assert by_title["通关1次希尔伯特旅馆"].mapped_task_id == "hilbert_hotel"
    assert by_title["获取3个采集物"].mapped_task_id is None

    # At 70/100 (need +30): stamina_farm (+60, effort=3) beats hilbert_hotel (+80, effort=6)
    plan70 = solve_minimum_daily_plan(70, quests)
    assert plan70.will_reach_cap is True
    assert plan70.recommended_task_ids == ["stamina_farm"]
    assert plan70.extra_stamina_needed == 90

    # At 80/100 (need +20): affinity_gift (+20, effort=2) alone hits 100/100
    plan80 = solve_minimum_daily_plan(80, quests)
    assert plan80.will_reach_cap is True
    assert plan80.recommended_task_ids == ["affinity_gift"]

    # Already 100/100 -> zero tasks required
    plan100 = solve_minimum_daily_plan(100, quests)
    assert plan100.will_reach_cap is True
    assert plan100.recommended_task_ids == []

    # Claimable quest pushes over 100 -> zero extra tasks required
    claimable = [DailyQuestEntry("累计消耗150点精力", 60, 150, 150, "领取", "stamina_farm", 3)]
    plan_claim = solve_minimum_daily_plan(60, claimable)
    assert plan_claim.will_reach_cap is True
    assert plan_claim.claimable_points == 60
    assert plan_claim.recommended_task_ids == []


def test_auto_squad_synthesis_and_simulation():
    ctx = SPContext(dry_run=True)
    repo = CombatAssetRepository(ctx.assets_dir / "game_data")

    assert resolve_character_id_from_text("厄什栗", repo) == "cinderella"
    assert resolve_character_id_from_text("考狄莱", repo) == "kaodilai"
    assert resolve_character_id_from_text("馨西亚二世", repo) == "cynthia_ii"
    assert resolve_character_id_from_text("库拉蒂", repo) == "kulaidi"
    assert resolve_character_id_from_text("汀思黎", repo) == "tinsley"
    assert resolve_character_id_from_text("雷可司", repo) == "rex"
    assert resolve_character_id_from_text("法索医生", repo) == "fasol"
    assert resolve_character_id_from_text("清道夫", repo) == "bensen"
    assert resolve_character_id_from_text("蓝舌", repo) == "blue_tongue"

    # Combo-key-aware synthesis: Afu slide-cancel (dodge) vs Detective gravity heavy burst
    rot_afu = synthesize_team_rotation(
        ["afu", "kaodilai", "cynthia_ii", "fasol"],
        repo,
        prefer_community_match=False,
    )
    assert any(a.op == "dodge" for a in rot_afu.loop)

    rot_det = synthesize_team_rotation(
        ["detective", "tinsley", "susan", "fasol"],
        repo,
        prefer_community_match=False,
    )
    assert any(a.op == "heavy" for a in rot_det.loop)
    assert any(a.op == "heavy" for a in rot_det.opener)

    squad = ["cinderella", "kaodilai", "cynthia_ii", "kulaidi"]
    rot = synthesize_team_rotation(squad, repo)
    assert rot.members == squad
    assert len(rot.opener) >= 4
    assert len(rot.conditional_rules) >= 3
    assert any(r.trigger == "low_hp" for r in rot.reactive_rules)

    op = AutoBattleOperator(ctx, repo, team_id="auto")
    summary = op.simulate(max_seconds=12.0, mock_cues={2.0: "parry_flash", 5.0: "low_hp"})
    assert summary.total_inputs >= 8
    assert any("谐振" in k or "闪光化解" in k for k in summary.reactive_triggers)
    assert any("低血量" in k for k in summary.reactive_triggers)


def test_updater_semver_and_self_update_script_preserves_config(tmp_path: Path):
    import subprocess
    import sys

    from sp_assistant.core.updater import cleanup_stale_update_staging

    assert parse_semver("v0.2.0") == (0, 2, 0)
    assert is_newer_version("v0.3.0", "0.2.0") is True
    assert is_newer_version("v0.2.0", "0.2.0") is False
    assert is_newer_version("v0.1.9", "0.2.0") is False

    # Use a real Chinese directory path to verify UTF-8 BOM PowerShell 5.1 compatibility!
    app_root = tmp_path / "白银之城小助手_测试"
    (app_root / "config" / "01").mkdir(parents=True)
    (app_root / "config" / "01" / "profile.yml").write_text("user_custom: true\n", encoding="utf-8")
    (app_root / "logs").mkdir(parents=True)
    (app_root / "logs" / "old.log").write_text("keep-log\n", encoding="utf-8")
    (app_root / "_internal" / "_internal").mkdir(parents=True)
    (app_root / "_internal" / "old_only.dll").write_bytes(b"old-dll")
    (app_root / "_internal" / "shared.dll").write_bytes(b"v1-dll")
    (app_root / "_internal" / "_internal" / "nested_bug.txt").write_text("bug", encoding="utf-8")
    (app_root / "SilverPalaceAssistant.exe").write_bytes(b"old-exe-v0.4.2")

    staged = app_root / "_update_staging" / "extracted" / "SilverPalaceAssistant"
    (staged / "_internal").mkdir(parents=True)
    (staged / "SilverPalaceAssistant.exe").write_bytes(b"new-exe-v0.4.4")
    (staged / "_internal" / "shared.dll").write_bytes(b"v2-dll")
    (staged / "_internal" / "new_feature.dll").write_bytes(b"new-dll")
    (app_root / "_update_staging" / "SilverPalaceAssistant-v0.4.4-win64.zip").write_bytes(b"zip")

    script_tmp = tmp_path / "temp_scripts"
    script = launch_self_updater_and_exit(
        staged,
        runtime_root=app_root,
        relaunch=False,
        target_pid=0,
        script_dir=script_tmp,
    )
    assert script.exists()
    # Script must live OUTSIDE _update_staging and have UTF-8 BOM for PowerShell 5.1
    assert app_root / "_update_staging" not in script.parents
    raw = script.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    assert "'config'" in text
    assert "'logs'" in text
    assert "SilverPalaceAssistant.exe" in text

    if sys.platform == "win32":
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
            cwd=str(script_tmp),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        # 1. App binary & _internal mirrored cleanly (no nested _internal\_internal, old_only removed)
        assert (app_root / "SilverPalaceAssistant.exe").read_bytes() == b"new-exe-v0.4.4"
        assert (app_root / "_internal" / "shared.dll").read_bytes() == b"v2-dll"
        assert (app_root / "_internal" / "new_feature.dll").read_bytes() == b"new-dll"
        assert not (app_root / "_internal" / "old_only.dll").exists()
        assert not (app_root / "_internal" / "_internal").exists()
        # 2. User config & logs preserved untouched
        assert (app_root / "config" / "01" / "profile.yml").read_text(encoding="utf-8") == "user_custom: true\n"
        assert (app_root / "logs" / "old.log").read_text(encoding="utf-8") == "keep-log\n"
        assert (app_root / "logs" / "updater.log").exists()
        # 3. _update_staging (zip + extracted files) AND temp script completely deleted!
        assert not (app_root / "_update_staging").exists()
        assert not script.exists()

    # Verify startup cleanup helper removes any leftover _update_staging
    leftover = app_root / "_update_staging" / "junk.zip"
    leftover.parent.mkdir(parents=True, exist_ok=True)
    leftover.write_bytes(b"stale")
    assert cleanup_stale_update_staging(app_root) is True
    assert not (app_root / "_update_staging").exists()

    # Also validate ReleaseInfo dataclass construction
    rel = ReleaseInfo(
        tag_name="v0.3.0",
        version="0.3.0",
        name="v0.3.0",
        body="notes",
        html_url="https://github.com/zoro2777/silver-palace-assistant/releases/tag/v0.3.0",
        asset_name="SilverPalaceAssistant-v0.3.0-win64.zip",
        download_url="https://example.com/update.zip",
    )
    assert rel.version == "0.3.0"
    _ = zipfile.ZipFile  # ensure stdlib zip support verified


def test_updater_spawns_and_executes_from_windowed_pythonw_process(tmp_path: Path):
    """Regression test: updater spawned from a Windows GUI subsystem process (pythonw.exe) must execute."""
    import subprocess
    import sys
    import time

    if sys.platform != "win32":
        return

    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        return

    app_root = tmp_path / "白银之城_GUI子系统测试"
    (app_root / "config" / "01").mkdir(parents=True)
    (app_root / "config" / "01" / "profile.yml").write_text("keep: true\n", encoding="utf-8")
    (app_root / "_internal").mkdir(parents=True)
    (app_root / "_internal" / "core.dll").write_bytes(b"v044")
    (app_root / "SilverPalaceAssistant.exe").write_bytes(b"old-exe")

    staged = app_root / "_update_staging" / "extracted" / "SilverPalaceAssistant"
    (staged / "_internal").mkdir(parents=True)
    (staged / "_internal" / "core.dll").write_bytes(b"v046")
    (staged / "SilverPalaceAssistant.exe").write_bytes(b"new-exe")

    script_tmp = tmp_path / "tmp_ps"
    repo_src = str(Path(__file__).resolve().parents[1] / "src")
    driver = tmp_path / "gui_spawn_driver.pyw"
    driver.write_text(
        "\n".join(
            [
                "import os, sys",
                "from pathlib import Path",
                f"sys.path.insert(0, {repo_src!r})",
                "from sp_assistant.core.updater import launch_self_updater_and_exit",
                "launch_self_updater_and_exit(",
                f"    Path({str(staged)!r}),",
                f"    runtime_root=Path({str(app_root)!r}),",
                "    relaunch=False,",
                "    target_pid=os.getpid(),",
                f"    script_dir=Path({str(script_tmp)!r}),",
                "    force_spawn=True,",
                ")",
                "os._exit(0)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    subprocess.run([str(pythonw), str(driver)], check=True, timeout=15)

    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        if (
            (app_root / "SilverPalaceAssistant.exe").read_bytes() == b"new-exe"
            and not (app_root / "_update_staging").exists()
        ):
            break
        time.sleep(0.25)

    assert (app_root / "SilverPalaceAssistant.exe").read_bytes() == b"new-exe"
    assert (app_root / "_internal" / "core.dll").read_bytes() == b"v046"
    assert (app_root / "config" / "01" / "profile.yml").read_text(encoding="utf-8") == "keep: true\n"
    assert not (app_root / "_update_staging").exists()
    assert (app_root / "logs" / "updater.log").exists()
    log_text = (app_root / "logs" / "updater.log").read_text(encoding="utf-8")
    assert "Updater started:" in log_text
    assert "Cleaned _update_staging -> True" in log_text
