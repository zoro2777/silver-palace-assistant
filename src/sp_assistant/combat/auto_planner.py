"""Automatic live squad detection (搭档界面) and dynamic combat rotation synthesis."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.combat.schema import (
    CharacterProfile,
    ConditionalRule,
    ReactiveRule,
    RotationAction,
    RuleCondition,
    TeamRotationConfig,
)
from sp_assistant.core.vision import mask_uid_region

if TYPE_CHECKING:
    from sp_assistant.core.context import SPContext

# Friendly OCR aliases -> canonical character_id
CHARACTER_NAME_ALIASES: dict[str, str] = {
    "厄什栗": "cinderella",
    "灰姑娘": "cinderella",
    "厄什栗·灰姑娘": "cinderella",
    "考狄莱": "kaodilai",
    "考狄萊": "kaodilai",
    "馨西亚二世": "cynthia_ii",
    "馨西亞二世": "cynthia_ii",
    "馨西亚": "cynthia_ii",
    "二世": "cynthia_ii",
    "库拉蒂": "kulaidi",
    "庫拉蒂": "kulaidi",
    "阿芙": "afu",
    "阿福": "afu",
    "红蔷薇": "red_rose",
    "紅薔薇": "red_rose",
    "主角": "detective",
    "侦探": "detective",
    "偵探": "detective",
    "海基": "detective",
    "雾宁": "detective",
    "霧寧": "detective",
    "汀思黎": "tinsley",
    "雷可司": "rex",
    "摩戈": "morgane",
    "莫戈": "morgane",
    "绊生": "bensen",
    "絆生": "bensen",
    "清道夫": "bensen",
    "法索": "fasol",
    "法索医生": "fasol",
    "边沁": "bentham",
    "邊沁": "bentham",
    "劳伦": "lorin",
    "勞倫": "lorin",
    "咯噔队长": "captain_geddon",
    "咯噔隊長": "captain_geddon",
    "队长卡布姆": "captain_geddon",
    "尔阁": "elgo",
    "爾閣": "elgo",
    "酒保": "elgo",
    "梭闪": "susan",
    "梭閃": "susan",
    "格林": "grimm",
    "古科": "gucia",
    "菲斯": "feys",
    "蓝舌": "blue_tongue",
    "藍舌": "blue_tongue",
    "军师": "blue_tongue",
}


def resolve_character_id_from_text(
    text: str, repo: CombatAssetRepository
) -> str | None:
    """Match an OCR'd Chinese character name to a known character_id."""
    cleaned = text.strip()
    if not cleaned:
        return None
    for alias, cid in CHARACTER_NAME_ALIASES.items():
        if alias in cleaned or cleaned in alias:
            return cid
    for cid, prof in repo.characters.items():
        if prof.name in cleaned or cleaned in prof.name:
            return cid
    return None


def detect_live_squad(
    ctx: SPContext,
    repo: CombatAssetRepository,
) -> list[str]:
    """Navigate to 搭档 (squad), OCR active slots 1..4 left-to-right, and return character_ids."""
    if ctx.dry_run:
        return ["cinderella", "kaodilai", "cynthia_ii", "kulaidi"]

    prev_screen = ctx.current_screen
    ctx.goto_screen("squad")
    ctx.sleep(1.0)

    area = ctx.screen_registry.get_area("squad", "编队成员名称扫描区")
    frame = mask_uid_region(ctx.controller.capture())
    hits = ctx.vision.ocr_rect(frame, area.rect)

    found: list[tuple[int, str]] = []
    seen: set[str] = set()
    for text, _conf, rect in sorted(hits, key=lambda h: h[2].x1):
        cid = resolve_character_id_from_text(text, repo)
        if cid and cid not in seen:
            seen.add(cid)
            found.append((rect.x1, cid))

    members = [cid for _, cid in found[:4]]
    if members:
        names = [
            (repo.get_character(c).name if repo.get_character(c) else c)
            for c in members
        ]
        ctx.log(f"[自动配队] 识别到当前出战阵容（1~{len(members)}号位）：{' / '.join(names)}")
    else:
        ctx.log("[自动配队] 未能识别编队成员，将使用默认通用排轴")

    if prev_screen != "squad":
        ctx.goto_screen("main_menu")
    return members


def _role_buckets(
    members: list[str], repo: CombatAssetRepository
) -> dict[str, list[str]]:
    buckets: dict[str, list[str]] = {
        "main_dps": [],
        "sub_dps": [],
        "support": [],
        "sustain": [],
    }
    for cid in members:
        prof: CharacterProfile | None = repo.get_character(cid)
        role = prof.role if prof else "main_dps"
        buckets.setdefault(role, []).append(cid)
    return buckets


def _combo_keys_to_actions(
    combo_keys: list[str],
    *,
    include_skill: bool = True,
    include_ultimate: bool = False,
    max_actions: int = 6,
    comment_prefix: str = "连招",
) -> list[RotationAction]:
    """Translate character `combo_keys` tokens (e.g. 'e', 'lmb*3', 'heavy', 'dodge', 'q') to RotationActions."""
    actions: list[RotationAction] = []
    for raw in combo_keys:
        token = raw.strip().lower()
        if not token:
            continue
        repeat = 1
        if "*" in token:
            base, mult_str = token.split("*", 1)
            token = base.strip()
            try:
                repeat = max(1, min(6, int(mult_str.strip())))
            except ValueError:
                repeat = 1

        if token in ("e", "skill"):
            if not include_skill:
                continue
            actions.append(
                RotationAction(
                    op="skill",
                    repeat=repeat,
                    wait_after_sec=0.14,
                    comment=f"{comment_prefix}·战技",
                )
            )
        elif token in ("q", "ultimate"):
            if not include_ultimate:
                continue
            actions.append(
                RotationAction(
                    op="ultimate",
                    repeat=1,
                    wait_after_sec=0.25,
                    comment=f"{comment_prefix}·绝技",
                )
            )
        elif token in ("lmb", "attack", "a"):
            actions.append(
                RotationAction(
                    op="attack",
                    repeat=repeat,
                    hold_sec=0.05,
                    interval_sec=0.10,
                    wait_after_sec=0.06,
                    comment=f"{comment_prefix}·普攻×{repeat}",
                )
            )
        elif token in ("heavy", "hold_lmb", "hold_e", "charge"):
            actions.append(
                RotationAction(
                    op="heavy",
                    repeat=repeat,
                    hold_sec=0.38,
                    wait_after_sec=0.10,
                    comment=f"{comment_prefix}·蓄力重击",
                )
            )
        elif token in ("dodge", "shift", "slide"):
            actions.append(
                RotationAction(
                    op="dodge",
                    repeat=1,
                    wait_after_sec=0.06,
                    comment=f"{comment_prefix}·闪避取消",
                )
            )
        elif token in ("parry", "rmb", "ambush"):
            actions.append(
                RotationAction(
                    op="parry",
                    repeat=1,
                    wait_after_sec=0.10,
                    comment=f"{comment_prefix}·化解奇袭",
                )
            )
        elif token in ("execute", "f"):
            actions.append(
                RotationAction(
                    op="execute",
                    repeat=1,
                    wait_after_sec=0.20,
                    comment=f"{comment_prefix}·破盾处决",
                )
            )
        if len(actions) >= max_actions:
            break
    return actions


def _support_setup_actions(prof: CharacterProfile | None, label: str) -> list[RotationAction]:
    """Honor signature setup tokens (e.g. heavy charge or dodge) before support E."""
    if prof and prof.combo_keys:
        tokens = [t.strip().lower() for t in prof.combo_keys]
        setup: list[RotationAction] = []
        if tokens and tokens[0] in ("heavy", "charge"):
            setup.append(
                RotationAction(op="heavy", hold_sec=0.45, wait_after_sec=0.12, comment=f"{label}蓄力增伤")
            )
        elif tokens and tokens[0] in ("dodge", "shift"):
            setup.append(
                RotationAction(op="dodge", wait_after_sec=0.08, comment=f"{label}闪避触发特效")
            )
        elif tokens and tokens[0] in ("parry", "rmb"):
            setup.append(
                RotationAction(op="parry", wait_after_sec=0.10, comment=f"{label}奇袭破防")
            )
        setup.append(RotationAction(op="skill", wait_after_sec=0.14, comment=f"{label}战技增伤"))
        return setup
    return [RotationAction(op="skill", wait_after_sec=0.14, comment=f"{label}战技增伤")]


def synthesize_team_rotation(
    members: list[str],
    repo: CombatAssetRepository,
    *,
    prefer_community_match: bool = True,
) -> TeamRotationConfig:
    """Build an optimal conditional TeamRotationConfig automatically for ANY 1..4 member squad.

    1. If a curated community rotation matches the exact same member set (any slot order),
       reuse its battle logic with the player's actual slot ordering!
    2. Otherwise synthesize role-aware opener, reactive rules (parry/execute/low-HP sustain),
       priority conditional rules (support buff -> sub_dps synergy -> main_dps Q/E burst),
       and fallback combo loop strictly mapped to `members` slots 1..4.
    """
    clean_members = [m for m in members if m][:4]
    if not clean_members:
        clean_members = ["cinderella", "kaodilai", "cynthia_ii", "kulaidi"]

    member_set = set(clean_members)
    if prefer_community_match:
        for team in repo.teams.values():
            if set(team.members) == member_set and len(team.members) == len(clean_members):
                adapted = team.model_copy(deep=True)
                adapted.team_id = f"auto_{team.team_id}"
                adapted.name = f"自动匹配社区轴 · {team.name}"
                adapted.members = list(clean_members)
                return adapted

    buckets = _role_buckets(clean_members, repo)
    main_dps = (
        buckets["main_dps"][0]
        if buckets["main_dps"]
        else (buckets["sub_dps"][0] if buckets["sub_dps"] else clean_members[0])
    )
    supports = [c for c in buckets["support"] if c != main_dps]
    sub_dps_list = [c for c in buckets["sub_dps"] if c != main_dps]
    sustains = [c for c in buckets["sustain"] if c != main_dps]
    other_dps = [c for c in buckets["main_dps"] if c != main_dps]
    quickswap_allies = [*supports, *sub_dps_list, *other_dps]

    names_str = " + ".join(
        (repo.get_character(c).name if repo.get_character(c) else c)
        for c in clean_members
    )
    main_prof = repo.get_character(main_dps)
    main_keys = list(main_prof.combo_keys) if (main_prof and main_prof.combo_keys) else []

    # --- 1. Opener: lock -> sustain shield/setup -> supports buff -> sub_dps E -> main_dps combo ---
    opener: list[RotationAction] = [
        RotationAction(op="lock_target", wait_after_sec=0.05, comment="开局锁敌"),
    ]
    if sustains:
        sus = sustains[0]
        opener.extend(
            [
                RotationAction(op="switch", target=sus, wait_after_sec=0.1, comment="切生存位开盾/回血"),
                RotationAction(op="skill", wait_after_sec=0.14, comment="生存位战技"),
                RotationAction(op="set_state", state_name="shield_up", ttl_sec=14.0),
            ]
        )
    for sup in supports:
        sup_prof = repo.get_character(sup)
        opener.append(
            RotationAction(op="switch", target=sup, wait_after_sec=0.1, comment="切辅助位铺增益")
        )
        opener.extend(_support_setup_actions(sup_prof, "辅助"))
        opener.append(RotationAction(op="set_state", state_name="support_buff", ttl_sec=12.0))
    for sub in [*sub_dps_list, *other_dps]:
        sub_prof = repo.get_character(sub)
        sub_combo = _combo_keys_to_actions(
            list(sub_prof.combo_keys) if (sub_prof and sub_prof.combo_keys) else [],
            include_skill=True,
            include_ultimate=False,
            max_actions=3,
            comment_prefix="副C速切",
        )
        opener.append(
            RotationAction(op="switch", target=sub, wait_after_sec=0.1, comment="切副C速切挂协同")
        )
        opener.extend(
            sub_combo
            or [RotationAction(op="skill", wait_after_sec=0.14, comment="副C战技")]
        )
        opener.append(RotationAction(op="set_state", state_name=f"sub_ready_{sub}", ttl_sec=9.0))

    opener.append(
        RotationAction(op="switch", target=main_dps, wait_after_sec=0.1, comment="切主C进爆发窗口")
    )
    main_opener_combo = _combo_keys_to_actions(
        main_keys,
        include_skill=True,
        include_ultimate=False,
        max_actions=4,
        comment_prefix="主C起手",
    )
    if main_opener_combo:
        opener.extend(main_opener_combo)
    else:
        opener.extend(
            [
                RotationAction(op="skill", wait_after_sec=0.14, comment="主C核心战技"),
                RotationAction(op="attack", repeat=3, interval_sec=0.14, wait_after_sec=0.08, comment="主C连段"),
            ]
        )

    # --- 2. Reactive interrupts: yellow flash parry/resonance, red flash dodge counter, execution, low HP ---
    reactive_rules: list[ReactiveRule] = [
        ReactiveRule(
            name="黄光右键谐振反击",
            trigger="parry_flash",
            priority=125,
            cooldown_sec=0.9,
            actions=[
                RotationAction(op="parry", hold_sec=0.05, wait_after_sec=0.08, comment="黄光右键谐振/招架"),
                RotationAction(op="attack", repeat=2, hold_sec=0.05, interval_sec=0.08, wait_after_sec=0.05, comment="谐振追击"),
            ],
        ),
        ReactiveRule(
            name="红光闪避反击",
            trigger="red_flash",
            priority=122,
            cooldown_sec=0.9,
            actions=[
                RotationAction(op="dodge", hold_sec=0.05, wait_after_sec=0.06, comment="红光精准闪避"),
                RotationAction(op="attack", repeat=2, hold_sec=0.05, interval_sec=0.07, wait_after_sec=0.05, comment="闪避反击"),
            ],
        ),
        ReactiveRule(
            name="破盾处决终结",
            trigger="execution_prompt",
            priority=115,
            cooldown_sec=1.8,
            actions=[
                RotationAction(op="execute", wait_after_sec=0.25, comment="触发处决终结"),
            ],
        ),
    ]
    if sustains:
        sus = sustains[0]
        reactive_rules.append(
            ReactiveRule(
                name="低血量切生存位急救",
                trigger="low_hp",
                priority=110,
                cooldown_sec=8.0,
                actions=[
                    RotationAction(op="switch", target=sus, wait_after_sec=0.1, comment="紧急切生存位"),
                    RotationAction(op="skill", wait_after_sec=0.14, comment="急救护盾/治疗"),
                    RotationAction(op="ultimate", wait_after_sec=0.2, comment="生存位大招兜底"),
                    RotationAction(op="set_state", state_name="shield_up", ttl_sec=14.0),
                    RotationAction(op="switch", target=main_dps, wait_after_sec=0.1, comment="切回主C继续输出"),
                ],
            )
        )

    # --- 3. Priority Conditional Rules ---
    cond_rules: list[ConditionalRule] = []

    # P95: Main DPS Ultimate burst (guided by character combo_keys)
    main_ult_when = (
        RuleCondition(ultimate_ready=main_dps, state_active=["support_buff"])
        if supports
        else RuleCondition(ultimate_ready=main_dps)
    )
    main_ult_followup = _combo_keys_to_actions(
        main_keys,
        include_skill=True,
        include_ultimate=False,
        max_actions=3,
        comment_prefix="绝技后衔接",
    )
    cond_rules.append(
        ConditionalRule(
            name="主C绝技爆发",
            priority=95,
            cooldown_sec=2.0,
            when=main_ult_when,
            actions=[
                RotationAction(op="switch", target=main_dps, wait_after_sec=0.1, comment="切主C放绝技"),
                RotationAction(op="ultimate", wait_after_sec=0.25, comment="主C绝技爆发"),
                *(
                    main_ult_followup
                    or [
                        RotationAction(op="skill", wait_after_sec=0.14, comment="衔接核心战技"),
                        RotationAction(op="heavy", wait_after_sec=0.12, comment="重击收尾"),
                    ]
                ),
            ],
        )
    )

    # P88: Refresh Support buff (E + Q if ready)
    for idx, sup in enumerate(supports):
        sup_prof = repo.get_character(sup)
        cond_rules.append(
            ConditionalRule(
                name=f"辅助位补增益_{idx + 1}",
                priority=88 - idx,
                cooldown_sec=2.0,
                when=RuleCondition(state_missing=["support_buff"], skill_ready=sup),
                actions=[
                    RotationAction(op="switch", target=sup, wait_after_sec=0.1, comment="速切辅助补增益"),
                    *_support_setup_actions(sup_prof, "辅助"),
                    RotationAction(op="set_state", state_name="support_buff", ttl_sec=12.0),
                    RotationAction(op="switch", target=main_dps, wait_after_sec=0.1, comment="切回主C"),
                ],
            )
        )
        cond_rules.append(
            ConditionalRule(
                name=f"辅助位绝技增伤_{idx + 1}",
                priority=84 - idx,
                cooldown_sec=3.0,
                when=RuleCondition(ultimate_ready=sup),
                actions=[
                    RotationAction(op="switch", target=sup, wait_after_sec=0.1, comment="切辅助放绝技"),
                    RotationAction(op="ultimate", wait_after_sec=0.22, comment="辅助绝技团队增益"),
                    RotationAction(op="set_state", state_name="support_buff", ttl_sec=14.0),
                    RotationAction(op="switch", target=main_dps, wait_after_sec=0.1, comment="切回主C吃满增益"),
                ],
            )
        )

    # P78: Quickswap Sub-DPS / Secondary DPS E & Q
    for idx, sub in enumerate([*sub_dps_list, *other_dps]):
        cond_rules.append(
            ConditionalRule(
                name=f"副C速切协同_{idx + 1}",
                priority=78 - idx,
                cooldown_sec=2.0,
                when=RuleCondition(state_missing=[f"sub_ready_{sub}"], skill_ready=sub),
                actions=[
                    RotationAction(op="switch", target=sub, wait_after_sec=0.1, comment="速切副C"),
                    RotationAction(op="skill", wait_after_sec=0.14, comment="副C战技补伤"),
                    RotationAction(op="set_state", state_name=f"sub_ready_{sub}", ttl_sec=9.0),
                    RotationAction(op="switch", target=main_dps, wait_after_sec=0.1, comment="切回主C"),
                ],
            )
        )
        cond_rules.append(
            ConditionalRule(
                name=f"副C绝技联动_{idx + 1}",
                priority=74 - idx,
                cooldown_sec=3.0,
                when=RuleCondition(ultimate_ready=sub),
                actions=[
                    RotationAction(op="switch", target=sub, wait_after_sec=0.1, comment="切副C放绝技"),
                    RotationAction(op="ultimate", wait_after_sec=0.22, comment="副C绝技协同"),
                    RotationAction(op="switch", target=main_dps, wait_after_sec=0.1, comment="切回主C"),
                ],
            )
        )

    # P68: Sustain periodic shield refresh
    if sustains:
        sus = sustains[0]
        cond_rules.append(
            ConditionalRule(
                name="生存位定期补盾",
                priority=68,
                cooldown_sec=4.0,
                when=RuleCondition(state_missing=["shield_up"], skill_ready=sus),
                actions=[
                    RotationAction(op="switch", target=sus, wait_after_sec=0.1, comment="切生存位补盾"),
                    RotationAction(op="skill", wait_after_sec=0.14, comment="续盾/持续治疗"),
                    RotationAction(op="set_state", state_name="shield_up", ttl_sec=14.0),
                    RotationAction(op="switch", target=main_dps, wait_after_sec=0.1, comment="切回主C"),
                ],
            )
        )

    # P55: Main DPS Skill on cooldown (respects character combo_keys)
    main_skill_combo = _combo_keys_to_actions(
        main_keys,
        include_skill=True,
        include_ultimate=False,
        max_actions=4,
        comment_prefix="主C战技轴",
    )
    if not any(a.op == "skill" for a in main_skill_combo):
        main_skill_combo = [
            RotationAction(op="skill", wait_after_sec=0.14, comment="主C战技"),
            *main_skill_combo,
        ]
    cond_rules.append(
        ConditionalRule(
            name="主C战技输出",
            priority=55,
            cooldown_sec=1.0,
            when=RuleCondition(skill_ready=main_dps),
            actions=[
                RotationAction(op="switch", target=main_dps, wait_after_sec=0.08, comment="确保主C驻场"),
                *main_skill_combo,
            ],
        )
    )

    # --- 4. Fallback sustained DPS loop (tailored to main_dps combo_keys) ---
    sustained_combo = _combo_keys_to_actions(
        main_keys,
        include_skill=False,
        include_ultimate=False,
        max_actions=4,
        comment_prefix="主C站场",
    )
    if sustained_combo:
        loop_actions: list[RotationAction] = [
            RotationAction(op="switch", target=main_dps, wait_after_sec=0.05, comment="主C驻场"),
            *sustained_combo,
        ]
    else:
        loop_actions = [
            RotationAction(op="switch", target=main_dps, wait_after_sec=0.05, comment="主C驻场"),
            RotationAction(op="attack", repeat=4, hold_sec=0.05, interval_sec=0.09, wait_after_sec=0.05, comment="主C普攻四段"),
            RotationAction(op="heavy", hold_sec=0.35, wait_after_sec=0.08, comment="蓄力重击"),
            RotationAction(op="dodge", wait_after_sec=0.05, comment="闪避取消后摇"),
        ]
    if not quickswap_allies and len(clean_members) > 1:
        loop_actions.append(
            RotationAction(op="switch", target=clean_members[1], wait_after_sec=0.08)
        )

    return TeamRotationConfig(
        team_id="auto_dynamic",
        name=f"自动生成排轴（{names_str}）",
        author="Silver Palace Auto-Planner",
        source_notes="根据当前出战「搭档」阵容角色定位（主C/副C/辅助/生存）与冷却自动合成条件状态机排轴。",
        members=clean_members,
        opener=opener,
        conditional_rules=cond_rules,
        loop=loop_actions,
        reactive_rules=reactive_rules,
    )
