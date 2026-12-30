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
    ScrollArea,
    SpinBox,
    SubtitleLabel,
    TitleLabel,
)

from sp_assistant.core.context import SPContext


class TasksPage(ScrollArea):
    def __init__(self, ctx: SPContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx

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
        hl.addWidget(SubtitleLabel("2. 周常·希尔伯特旅馆"))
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

        # 4. Affinity Gifting + Auto-buy Card
        gift_card = CardWidget()
        gl = QVBoxLayout(gift_card)
        gl.setContentsMargins(16, 14, 16, 14)
        gl.addWidget(SubtitleLabel("4. 自动送礼（按顺序送未满好感角色）"))
        row_gc = QHBoxLayout()
        row_gc.addWidget(BodyLabel("每日赠送角色人数上限（默认 4 人，每人最多 3 礼）："))
        self.gift_char_limit = SpinBox()
        self.gift_char_limit.setRange(1, 12)
        self.gift_char_limit.setValue(getattr(ctx.profile.affinity_gift, "daily_character_limit", 4))
        row_gc.addWidget(self.gift_char_limit)
        row_gc.addStretch(1)
        gl.addLayout(row_gc)
        self.cb_gift_buy = CheckBox("礼物库存不足时自动跳转商店购买（可选，默认关闭）")
        self.cb_gift_buy.setChecked(ctx.profile.affinity_gift.auto_buy_when_empty)
        gl.addWidget(self.cb_gift_buy)
        row_g = QHBoxLayout()
        row_g.addWidget(BodyLabel("每日自动购礼预算上限（安全护栏）："))
        self.gift_budget = SpinBox()
        self.gift_budget.setRange(0, 500000)
        self.gift_budget.setSingleStep(5000)
        self.gift_budget.setValue(ctx.profile.affinity_gift.daily_budget_cap)
        row_g.addWidget(self.gift_budget)
        row_g.addStretch(1)
        gl.addLayout(row_g)
        layout.addWidget(gift_card)

        # 5. Notification Webhook Card
        notif_card = CardWidget()
        nl = QVBoxLayout(notif_card)
        nl.setContentsMargins(16, 14, 16, 14)
        nl.addWidget(SubtitleLabel("5. 完成后推送通知（可选）"))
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

    def _save(self) -> None:
        p = self.ctx.profile
        p.property_income.claim_income = self.cb_prop_claim.isChecked()
        p.property_income.reassign_assistants = self.cb_prop_reassign.isChecked()
        p.hilbert_hotel.strategy = self.hotel_strategy.currentText()  # type: ignore[assignment]
        p.hilbert_hotel.max_runs = self.hotel_runs.value()
        p.daily_claims.claim_agenda_activity = self.cb_agenda.isChecked()
        p.daily_claims.claim_mail = self.cb_mail.isChecked()
        p.daily_claims.claim_battle_pass = self.cb_bp.isChecked()
        p.affinity_gift.daily_character_limit = self.gift_char_limit.value()
        p.affinity_gift.auto_buy_when_empty = self.cb_gift_buy.isChecked()
        p.affinity_gift.daily_budget_cap = self.gift_budget.value()
        p.notification.enabled = self.cb_notif.isChecked()
        p.notification.webhook_url = self.webhook_input.text().strip()
        self.ctx.save_profile()
        InfoBar.success("已保存", "日常与周常专项配置已保存", parent=self)
