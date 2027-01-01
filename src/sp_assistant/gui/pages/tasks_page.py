"""Daily/Weekly Task Settings page: Property, Hilbert Hotel, Daily Claims, and Affinity Gifting."""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    InfoBar,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SpinBox,
    SubtitleLabel,
    TitleLabel,
)

from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.context import SPContext
from sp_assistant.tasks.hilbert_hotel import HilbertHotelTask
from sp_assistant.tasks.hotel_revelations import HotelRevelationCatalog


class TasksPage(ScrollArea):
    def __init__(self, ctx: SPContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.combat_repo = CombatAssetRepository(ctx.assets_dir / "game_data")

        self.setObjectName("tasks_page")
        self.setWidgetResizable(True)
        self.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(16)

        layout.addWidget(TitleLabel("日常与周常专项配置"))

        # 1. Property Income Card
        prop_card = CardWidget()
        pl = QVBoxLayout(prop_card)
        pl.setContentsMargins(16, 14, 16, 14)
        pl.addWidget(SubtitleLabel("1. 房产收租与派驻"))
        self.cb_prop_claim = CheckBox("一键收取地产租金与古董币收益")
        self.cb_prop_claim.setChecked(ctx.profile.property_income.claim_income)
        self.cb_prop_reassign = CheckBox("检查并一键补派驻空闲助手")
        self.cb_prop_reassign.setChecked(ctx.profile.property_income.reassign_assistants)
        pl.addWidget(self.cb_prop_claim)
        pl.addWidget(self.cb_prop_reassign)
        layout.addWidget(prop_card)

        # 2. Hilbert Hotel Card
        hotel_card = CardWidget()
        hl = QVBoxLayout(hotel_card)
        hl.setContentsMargins(16, 14, 16, 14)
        hl.setSpacing(8)
        hl.addWidget(SubtitleLabel("2. 周常·希尔伯特旅馆"))

        row_ht = QHBoxLayout()
        row_ht.addWidget(BodyLabel("旅馆类别（层级）："))
        self.hotel_tier = ComboBox()
        tier_items = list(
            getattr(
                ctx.profile.hilbert_hotel,
                "discovered_tiers",
                ["摩登时代层级", "窃语与秘辛层级", "辉煌岁月层级"],
            )
            or ["摩登时代层级", "窃语与秘辛层级", "辉煌岁月层级"]
        )
        cur_tier = getattr(ctx.profile.hilbert_hotel, "tier", "摩登时代层级")
        if cur_tier and cur_tier not in tier_items:
            tier_items.insert(0, cur_tier)
        self.hotel_tier.addItems(tier_items)
        self.hotel_tier.setCurrentText(cur_tier)
        row_ht.addWidget(self.hotel_tier)

        row_ht.addWidget(BodyLabel("难度："))
        self.hotel_difficulty = ComboBox()
        for d_num, d_label in (
            (1, "难度 I (1)"),
            (2, "难度 II (2)"),
            (3, "难度 III (3)"),
            (4, "难度 IV (4)"),
            (5, "难度 V (5)"),
        ):
            self.hotel_difficulty.addItem(d_label, userData=d_num)
        cur_diff = max(1, min(5, int(getattr(ctx.profile.hilbert_hotel, "difficulty", 1))))
        idx_d = self.hotel_difficulty.findData(cur_diff)
        if idx_d >= 0:
            self.hotel_difficulty.setCurrentIndex(idx_d)
        row_ht.addWidget(self.hotel_difficulty)

        self.btn_scan_hotel = PushButton("识别当前旅馆类别/难度")
        self.btn_scan_hotel.clicked.connect(self._scan_hotel_options)
        row_ht.addWidget(self.btn_scan_hotel)
        row_ht.addStretch(1)
        hl.addLayout(row_ht)

        row_h = QHBoxLayout()
        row_h.addWidget(BodyLabel("通关策略："))
        self.hotel_strategy = ComboBox()
        self.hotel_strategy.addItems(["floor1_speedrun", "full_clear"])
        self.hotel_strategy.setCurrentText(ctx.profile.hilbert_hotel.strategy)
        row_h.addWidget(self.hotel_strategy)
        row_h.addWidget(BodyLabel("每周最大轮次："))
        self.hotel_runs = SpinBox()
        self.hotel_runs.setRange(1, 15)
        self.hotel_runs.setValue(ctx.profile.hilbert_hotel.max_runs)
        row_h.addWidget(self.hotel_runs)
        row_h.addStretch(1)
        hl.addLayout(row_h)

        row_hr = QHBoxLayout()
        self.cb_hotel_stamina_claim = CheckBox("通关后消耗精力领取「住宿激励」（精力充足时领取，不足自动放弃）")
        self.cb_hotel_stamina_claim.setChecked(
            bool(getattr(ctx.profile.hilbert_hotel, "claim_stamina_revelation", False))
        )
        row_hr.addWidget(self.cb_hotel_stamina_claim)
        row_hr.addWidget(BodyLabel("领取倍率："))
        self.hotel_stamina_mult = ComboBox()
        self.hotel_stamina_mult.addItem("双倍优先 (120/60 精力)", userData=2)
        self.hotel_stamina_mult.addItem("仅单倍 (60 精力)", userData=1)
        cur_hm = int(getattr(ctx.profile.hilbert_hotel, "stamina_revelation_multiplier", 2))
        idx_hm = self.hotel_stamina_mult.findData(cur_hm)
        if idx_hm >= 0:
            self.hotel_stamina_mult.setCurrentIndex(idx_hm)
        self.hotel_stamina_mult.setEnabled(self.cb_hotel_stamina_claim.isChecked())
        self.cb_hotel_stamina_claim.toggled.connect(self.hotel_stamina_mult.setEnabled)
        row_hr.addWidget(self.hotel_stamina_mult)
        row_hr.addStretch(1)
        hl.addLayout(row_hr)

        row_rev = QHBoxLayout()
        row_rev.addWidget(BodyLabel("高难通关启示定轨："))
        self.hotel_reward_mode = ComboBox()
        for m_val, m_label in (
            ("keep_existing", "保持游戏内已选（仅遇 + 未选时自动选）"),
            ("auto_guide", "按培养目标与角色攻略自动定轨（自动点 ↻）"),
            ("manual", "手动指定 2 本目标启示"),
        ):
            self.hotel_reward_mode.addItem(m_label, userData=m_val)
        cur_rm = str(getattr(ctx.profile.hilbert_hotel, "reward_selection_mode", "keep_existing"))
        idx_rm = self.hotel_reward_mode.findData(cur_rm)
        if idx_rm >= 0:
            self.hotel_reward_mode.setCurrentIndex(idx_rm)
        row_rev.addWidget(self.hotel_reward_mode)
        row_rev.addStretch(1)
        hl.addLayout(row_rev)

        row_rev_man = QHBoxLayout()
        row_rev_man.addWidget(BodyLabel("手动指定启示："))
        rev_catalog = HotelRevelationCatalog(
            ctx.assets_dir,
            cache_dir=ctx.project_root / "config" / "hotel_revelation_cache",
        )
        known_revs = rev_catalog.all_known_names()
        saved_revs = list(getattr(ctx.profile.hilbert_hotel, "preferred_revelations", []) or [])
        self.hotel_rev_pick1 = ComboBox()
        self.hotel_rev_pick2 = ComboBox()
        for combo, slot_i in ((self.hotel_rev_pick1, 0), (self.hotel_rev_pick2, 1)):
            combo.addItem("（自动兜底）", userData="")
            for r_name in known_revs:
                combo.addItem(r_name, userData=r_name)
            if slot_i < len(saved_revs) and saved_revs[slot_i]:
                idx_r = combo.findData(saved_revs[slot_i])
                if idx_r < 0:
                    combo.addItem(saved_revs[slot_i], userData=saved_revs[slot_i])
                    idx_r = combo.findData(saved_revs[slot_i])
                combo.setCurrentIndex(idx_r)
            row_rev_man.addWidget(combo)

        def _sync_manual_rev_enabled() -> None:
            is_man = self.hotel_reward_mode.currentData() == "manual"
            self.hotel_rev_pick1.setEnabled(is_man)
            self.hotel_rev_pick2.setEnabled(is_man)

        _sync_manual_rev_enabled()
        self.hotel_reward_mode.currentIndexChanged.connect(lambda _i: _sync_manual_rev_enabled())
        row_rev_man.addStretch(1)
        hl.addLayout(row_rev_man)
        layout.addWidget(hotel_card)

        # 3. Daily Claims Card
        claims_card = CardWidget()
        cl = QVBoxLayout(claims_card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.addWidget(SubtitleLabel("3. 活跃度 / 邮件 / 大月卡一键领取"))
        self.cb_agenda = CheckBox("领取城中漫游每日活跃度（100步里程碑）")
        self.cb_agenda.setChecked(ctx.profile.daily_claims.claim_agenda_activity)
        self.cb_mail = CheckBox("一键领取全部邮件")
        self.cb_mail.setChecked(ctx.profile.daily_claims.claim_mail)
        self.cb_bp = CheckBox("领取大月卡（纪行）经验与等级奖励")
        self.cb_bp.setChecked(ctx.profile.daily_claims.claim_battle_pass)
        cl.addWidget(self.cb_agenda)
        cl.addWidget(self.cb_mail)
        cl.addWidget(self.cb_bp)
        layout.addWidget(claims_card)

        # 4. Affinity Gifting + Silver City Stroll + Priority Character Card
        gift_card = CardWidget()
        gl = QVBoxLayout(gift_card)
        gl.setContentsMargins(16, 14, 16, 14)
        gl.setSpacing(8)
        gl.addWidget(SubtitleLabel("4. 自动送礼与银城漫步（按顺序送未满好感角色）"))

        row_gc = QHBoxLayout()
        row_gc.addWidget(BodyLabel("每日赠送角色人数上限（默认 4 人，每人最多 3 礼）："))
        self.gift_char_limit = SpinBox()
        self.gift_char_limit.setRange(1, 12)
        self.gift_char_limit.setValue(getattr(ctx.profile.affinity_gift, "daily_character_limit", 4))
        row_gc.addWidget(self.gift_char_limit)
        row_gc.addStretch(1)
        gl.addLayout(row_gc)

        row_stroll = QHBoxLayout()
        self.cb_stroll_enabled = CheckBox("开启「银城漫步」自动同行与跳过剧情（每日上限 2 次）")
        self.cb_stroll_enabled.setChecked(bool(getattr(ctx.profile.affinity_gift, "enable_silver_city_stroll", True)))
        row_stroll.addWidget(self.cb_stroll_enabled)
        row_stroll.addWidget(BodyLabel("每日次数："))
        self.stroll_limit_spin = SpinBox()
        self.stroll_limit_spin.setRange(1, 2)
        self.stroll_limit_spin.setValue(max(1, min(2, int(getattr(ctx.profile.affinity_gift, "daily_stroll_limit", 2)))))
        row_stroll.addWidget(self.stroll_limit_spin)
        row_stroll.addStretch(1)
        gl.addLayout(row_stroll)

        row_prio = QHBoxLayout()
        self.cb_priority_char = CheckBox("启用优先送礼 / 银城漫步目标角色（默认不勾选）")
        prio_enabled = bool(getattr(ctx.profile.affinity_gift, "enable_priority_character", False))
        self.cb_priority_char.setChecked(prio_enabled)
        row_prio.addWidget(self.cb_priority_char)

        self.priority_char_combo = ComboBox()
        for ch in self.combat_repo.list_characters():
            if ch.character_id == "sustain_generic":
                continue
            self.priority_char_combo.addItem(f"{ch.name} ({ch.character_id})", userData=ch.character_id)
        saved_prio_id = str(getattr(ctx.profile.affinity_gift, "priority_character_id", "") or "")
        if saved_prio_id:
            for idx in range(self.priority_char_combo.count()):
                if self.priority_char_combo.itemData(idx) == saved_prio_id:
                    self.priority_char_combo.setCurrentIndex(idx)
                    break
        self.priority_char_combo.setEnabled(prio_enabled)
        self.cb_priority_char.stateChanged.connect(
            lambda _s: self.priority_char_combo.setEnabled(self.cb_priority_char.isChecked())
        )
        row_prio.addWidget(self.priority_char_combo)
        row_prio.addStretch(1)
        gl.addLayout(row_prio)

        self.cb_gift_buy = CheckBox("礼物库存不足时自动跳转商店购买（可选，默认关闭）")
        self.cb_gift_buy.setChecked(ctx.profile.affinity_gift.auto_buy_when_empty)
        gl.addWidget(self.cb_gift_buy)

        row_ratio = QHBoxLayout()
        row_ratio.addWidget(BodyLabel("金/紫送礼配比预设："))
        self.gift_ratio_combo = ComboBox()
        ratio_items = [
            ("3紫0金 (P3G0 · 省银币推荐)", "P3G0"),
            ("1金2紫 (G1P2)", "G1P2"),
            ("2金1紫 (G2P1)", "G2P1"),
            ("3金0紫 (G3P0 · 冲好感)", "G3P0"),
            ("2紫0金 (P2G0)", "P2G0"),
            ("1金1紫 (G1P1)", "G1P1"),
        ]
        saved_ratio = str(getattr(ctx.profile.affinity_gift, "gift_ratio_preset", "P3G0"))
        for text_lbl, code in ratio_items:
            self.gift_ratio_combo.addItem(text_lbl, userData=code)
        for idx in range(self.gift_ratio_combo.count()):
            if self.gift_ratio_combo.itemData(idx) == saved_ratio:
                self.gift_ratio_combo.setCurrentIndex(idx)
                break
        row_ratio.addWidget(self.gift_ratio_combo)
        self.cb_buy_purple = CheckBox("商港自动补买紫礼（2,000 银币）")
        self.cb_buy_purple.setChecked(bool(getattr(ctx.profile.affinity_gift, "auto_buy_purple", False)))
        self.cb_buy_gold = CheckBox("自动补买金礼（10,000 银币）")
        self.cb_buy_gold.setChecked(bool(getattr(ctx.profile.affinity_gift, "auto_buy_gold", False)))
        row_ratio.addSpacing(8)
        row_ratio.addWidget(self.cb_buy_purple)
        row_ratio.addSpacing(6)
        row_ratio.addWidget(self.cb_buy_gold)
        row_ratio.addStretch(1)
        gl.addLayout(row_ratio)

        row_g = QHBoxLayout()
        row_g.addWidget(BodyLabel("每日自动购礼预算上限："))
        self.gift_budget = SpinBox()
        self.gift_budget.setRange(0, 500000)
        self.gift_budget.setSingleStep(5000)
        self.gift_budget.setValue(ctx.profile.affinity_gift.daily_budget_cap)
        row_g.addWidget(self.gift_budget)
        row_g.addSpacing(12)
        row_g.addWidget(BodyLabel("银币保底保留下限（低于此值不买）："))
        self.gift_coin_reserve = SpinBox()
        self.gift_coin_reserve.setRange(0, 2000000)
        self.gift_coin_reserve.setSingleStep(10000)
        self.gift_coin_reserve.setValue(int(getattr(ctx.profile.affinity_gift, "min_coin_reserve", 50000)))
        row_g.addWidget(self.gift_coin_reserve)
        row_g.addStretch(1)
        gl.addLayout(row_g)
        layout.addWidget(gift_card)

        # 5. Minigames Card (Coffee Workshop & Scarlet Gambit)
        mini_card = CardWidget()
        ml = QVBoxLayout(mini_card)
        ml.setContentsMargins(16, 14, 16, 14)
        ml.setSpacing(8)
        ml.addWidget(SubtitleLabel("5. 小游戏专刷（咖啡工坊 / 红藤秘弈 · 支持 2D 后台运行）"))

        row_cf = QHBoxLayout()
        row_cf.addWidget(BodyLabel("咖啡工坊模式："))
        self.coffee_mode_combo = ComboBox()
        self.coffee_mode_combo.addItem("日常营业 (daily)", userData="daily")
        self.coffee_mode_combo.addItem("峰值营业 (peak)", userData="peak")
        for i in range(self.coffee_mode_combo.count()):
            if self.coffee_mode_combo.itemData(i) == ctx.profile.coffee_workshop.mode:
                self.coffee_mode_combo.setCurrentIndex(i)
                break
        row_cf.addWidget(self.coffee_mode_combo)
        row_cf.addWidget(BodyLabel("运行局数："))
        self.coffee_runs_spin = SpinBox()
        self.coffee_runs_spin.setRange(1, 20)
        self.coffee_runs_spin.setValue(ctx.profile.coffee_workshop.target_runs)
        row_cf.addWidget(self.coffee_runs_spin)
        self.cb_coffee_claim = CheckBox("结算领取奖励（消耗空闲行程，默认关闭）")
        self.cb_coffee_claim.setChecked(ctx.profile.coffee_workshop.claim_rewards)
        row_cf.addWidget(self.cb_coffee_claim)
        row_cf.addStretch(1)
        ml.addLayout(row_cf)

        row_sg = QHBoxLayout()
        row_sg.addWidget(BodyLabel("红藤秘弈难度 (1–8)："))
        self.sg_diff_spin = SpinBox()
        self.sg_diff_spin.setRange(1, 8)
        self.sg_diff_spin.setValue(ctx.profile.scarlet_gambit.difficulty)
        row_sg.addWidget(self.sg_diff_spin)
        row_sg.addWidget(BodyLabel("运行局数："))
        self.sg_runs_spin = SpinBox()
        self.sg_runs_spin.setRange(1, 20)
        self.sg_runs_spin.setValue(ctx.profile.scarlet_gambit.target_runs)
        row_sg.addWidget(self.sg_runs_spin)
        self.cb_sg_claim = CheckBox("结算领取奖励（默认关闭，仅跳过并退出 0 消耗）")
        self.cb_sg_claim.setChecked(ctx.profile.scarlet_gambit.claim_rewards)
        row_sg.addWidget(self.cb_sg_claim)
        row_sg.addStretch(1)
        ml.addLayout(row_sg)
        layout.addWidget(mini_card)

        # 6. Notification Webhook Card
        notif_card = CardWidget()
        nl = QVBoxLayout(notif_card)
        nl.setContentsMargins(16, 14, 16, 14)
        nl.addWidget(SubtitleLabel("6. 完成后推送通知（可选）"))
        self.cb_notif = CheckBox("启用 Webhook 通知推送（企微/PushPlus/自定义）")
        self.cb_notif.setChecked(ctx.profile.notification.enabled)
        self.webhook_input = LineEdit()
        self.webhook_input.setPlaceholderText("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...")
        self.webhook_input.setText(ctx.profile.notification.webhook_url)
        nl.addWidget(self.cb_notif)
        nl.addWidget(self.webhook_input)
        layout.addWidget(notif_card)

        btn_save = PrimaryPushButton("保存全部专项配置")
        btn_save.setFixedWidth(180)
        btn_save.clicked.connect(self._save)
        layout.addWidget(btn_save)
        layout.addStretch(1)

        self.setWidget(container)

    def _scan_hotel_options(self) -> None:
        try:
            tiers, diffs = HilbertHotelTask.scan_current_hotel_options(self.ctx)
        except Exception as exc:
            InfoBar.warning("识别失败", f"未能截取游戏画面：{exc}", parent=self)
            return

        if not tiers and not diffs:
            InfoBar.warning(
                "未识别到选项",
                "请先将游戏停留在希尔伯特旅馆大厅（显示各层级）或层级准备页（显示难度 I/II/III）后再点击识别",
                parent=self,
            )
            return

        cur_sel = self.hotel_tier.currentText()
        if tiers:
            for t in tiers:
                if self.hotel_tier.findText(t) < 0:
                    self.hotel_tier.addItem(t)
            if cur_sel in tiers:
                self.hotel_tier.setCurrentText(cur_sel)
            self.ctx.save_profile()

        if diffs:
            cur_d = self.hotel_difficulty.currentData()
            roman = {1: "I", 2: "II", 3: "III", 4: "IV", 5: "V"}
            self.hotel_difficulty.clear()
            for d in diffs:
                self.hotel_difficulty.addItem(f"难度 {roman.get(d, str(d))} ({d})", userData=d)
            idx = self.hotel_difficulty.findData(cur_d)
            self.hotel_difficulty.setCurrentIndex(idx if idx >= 0 else 0)

        msg_parts: list[str] = []
        if tiers:
            msg_parts.append(f"类别：{', '.join(tiers)}")
        if diffs:
            msg_parts.append(f"难度：{', '.join(str(d) for d in diffs)}")
        InfoBar.success("已识别旅馆选项", "；".join(msg_parts), parent=self)

    def _save(self) -> None:
        p = self.ctx.profile
        p.property_income.claim_income = self.cb_prop_claim.isChecked()
        p.property_income.reassign_assistants = self.cb_prop_reassign.isChecked()
        p.hilbert_hotel.tier = self.hotel_tier.currentText().strip() or "摩登时代层级"
        diff_val = self.hotel_difficulty.currentData()
        if isinstance(diff_val, int) and 1 <= diff_val <= 5:
            p.hilbert_hotel.difficulty = diff_val
        p.hilbert_hotel.strategy = self.hotel_strategy.currentText()  # type: ignore[assignment]
        p.hilbert_hotel.max_runs = self.hotel_runs.value()
        p.hilbert_hotel.claim_stamina_revelation = self.cb_hotel_stamina_claim.isChecked()
        hm_val = self.hotel_stamina_mult.currentData()
        if hm_val in (1, 2):
            p.hilbert_hotel.stamina_revelation_multiplier = hm_val
        rm_val = self.hotel_reward_mode.currentData()
        if rm_val in ("keep_existing", "auto_guide", "manual"):
            p.hilbert_hotel.reward_selection_mode = rm_val
        picks = [
            str(self.hotel_rev_pick1.currentData() or "").strip(),
            str(self.hotel_rev_pick2.currentData() or "").strip(),
        ]
        p.hilbert_hotel.preferred_revelations = [x for x in picks if x]
        p.daily_claims.claim_agenda_activity = self.cb_agenda.isChecked()
        p.daily_claims.claim_mail = self.cb_mail.isChecked()
        p.daily_claims.claim_battle_pass = self.cb_bp.isChecked()
        p.affinity_gift.daily_character_limit = self.gift_char_limit.value()
        p.affinity_gift.enable_silver_city_stroll = self.cb_stroll_enabled.isChecked()
        p.affinity_gift.daily_stroll_limit = self.stroll_limit_spin.value()
        p.affinity_gift.enable_priority_character = self.cb_priority_char.isChecked()
        p.affinity_gift.priority_character_id = (
            str(self.priority_char_combo.currentData() or "")
            if self.cb_priority_char.isChecked()
            else str(self.priority_char_combo.currentData() or "")
        )
        p.affinity_gift.auto_buy_when_empty = self.cb_gift_buy.isChecked()
        ratio_val = self.gift_ratio_combo.currentData()
        if ratio_val in ("P3G0", "G1P2", "G2P1", "G3P0", "P2G0", "P1G0", "G1P1"):
            p.affinity_gift.gift_ratio_preset = ratio_val
        p.affinity_gift.auto_buy_purple = self.cb_buy_purple.isChecked()
        p.affinity_gift.auto_buy_gold = self.cb_buy_gold.isChecked()
        p.affinity_gift.min_coin_reserve = self.gift_coin_reserve.value()
        p.affinity_gift.daily_budget_cap = self.gift_budget.value()
        cf_mode = self.coffee_mode_combo.currentData()
        if cf_mode in ("daily", "peak"):
            p.coffee_workshop.mode = cf_mode
        p.coffee_workshop.target_runs = self.coffee_runs_spin.value()
        p.coffee_workshop.claim_rewards = self.cb_coffee_claim.isChecked()
        p.scarlet_gambit.difficulty = self.sg_diff_spin.value()
        p.scarlet_gambit.target_runs = self.sg_runs_spin.value()
        p.scarlet_gambit.claim_rewards = self.cb_sg_claim.isChecked()
        p.notification.enabled = self.cb_notif.isChecked()
        p.notification.webhook_url = self.webhook_input.text().strip()
        self.ctx.save_profile()
        InfoBar.success("已保存", "日常与周常专项配置已保存", parent=self)
