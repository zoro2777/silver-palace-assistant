"""Task: Auto-send affinity gifts to characters, with budget-capped auto-buying when out of stock."""

from __future__ import annotations

import re

from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node
from sp_assistant.game.catalog import GameCatalog


class AffinityGiftTask(Operation):
    TASK_ID = "affinity_gift"
    TASK_NAME = "自动送礼（库存不足自动购礼）"

    def __init__(
        self,
        ctx: SPContext,
        stock_overrides: dict[str, int] | None = None,
    ) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME, max_steps=160)
        game_data_dir = ctx.assets_dir / "game_data"
        self.catalog = GameCatalog(game_data_dir)
        self.combat_repo = CombatAssetRepository(game_data_dir)
        # Optional stock map used in dry-runs or unit tests to exercise auto-buy branch
        self._stock_overrides: dict[str, int] = dict(stock_overrides or {})
        self.budget_spent: int = 0
        self.gifts_sent: dict[str, int] = {}
        self.gifts_bought: dict[str, int] = {}

    def _read_gift_stock(self, gift_id: str) -> int:
        if gift_id in self._stock_overrides:
            return self._stock_overrides[gift_id]
        if self.ctx.dry_run:
            # Default dry-run stock of 0 so the auto-buy path can be clearly demonstrated
            return 0
        area = self.ctx.screen_registry.get_area("acquaintances", "礼物库存数字区域")
        hits = self.ctx.vision.ocr_rect(self.ctx.controller.capture(), area.rect)
        for text, _conf, _rect in hits:
            m = re.search(r"(\d+)", text)
            if m:
                return int(m.group(1))
        return 0

    def _buy_gift_from_shop(self, gift_id: str, missing_qty: int) -> int:
        cfg = self.ctx.profile.affinity_gift
        gift = self.catalog.get_gift(gift_id)
        if gift is None or missing_qty <= 0:
            return 0
        remaining_budget = max(0, cfg.daily_budget_cap - self.budget_spent)
        affordable = remaining_budget // max(1, gift.unit_price)
        buy_qty = min(missing_qty, affordable)
        if buy_qty <= 0:
            self.ctx.log(
                f"[送礼] 自动购礼跳过：{gift.name} 单价 {gift.unit_price}，剩余预算 {remaining_budget} 不足"
            )
            return 0

        self.ctx.log(
            f"[送礼] 礼物 {gift.name} 库存不足，前往商店自动购买 ×{buy_qty}（预计花费 {buy_qty * gift.unit_price}）"
        )
        self.ctx.goto_screen("gift_shop")
        self.ctx.click_area("gift_shop", "礼仪杂货页签", wait_sec=0.35)

        if not self.ctx.dry_run:
            shelf = self.ctx.screen_registry.get_area("gift_shop", "商品货架区")
            hit = self.ctx.vision.find_text(self.ctx.controller.capture(), shelf.rect, gift.name, lcs_threshold=0.5)
            if hit.found and hit.center:
                self.ctx.controller.click(hit.center)
                self.ctx.sleep(0.3)
        else:
            self.ctx.click_area("gift_shop", "商品货架区", wait_sec=0.2)

        for _ in range(max(0, buy_qty - 1)):
            self.ctx.click_area("gift_shop", "数量加号按钮", wait_sec=0.15)
        self.ctx.click_area("gift_shop", "确认购买按钮", wait_sec=0.45)

        cost = buy_qty * gift.unit_price
        self.budget_spent += cost
        self.gifts_bought[gift_id] = self.gifts_bought.get(gift_id, 0) + buy_qty
        if gift_id in self._stock_overrides:
            self._stock_overrides[gift_id] += buy_qty
        return buy_qty

    @operation_node("进入伙伴送礼界面", is_start=True)
    def goto_acquaintances(self) -> NodeResult:
        cfg = self.ctx.profile.affinity_gift
        if not cfg.enabled:
            return NodeResult.skipped("自动送礼任务未启用")
        active_targets = [t for t in cfg.targets if t.enabled and t.daily_count > 0]
        if not active_targets:
            return NodeResult.skipped("未配置待送礼目标角色")
        self.ctx.goto_screen("acquaintances")
        return NodeResult.ok()

    @node_from("进入伙伴送礼界面")
    @operation_node("逐角色检查库存并送礼")
    def process_targets(self) -> NodeResult:
        cfg = self.ctx.profile.affinity_gift
        for target in cfg.targets:
            if self.ctx.should_stop():
                break
            if not target.enabled or target.daily_count <= 0:
                continue

            char = self.combat_repo.get_character(target.character_id)
            gift = self.catalog.get_gift(target.gift_id)
            char_name = char.name if char else target.character_id
            gift_name = gift.name if gift else target.gift_id

            if self.ctx.current_screen != "acquaintances":
                self.ctx.goto_screen("acquaintances")

            if not self.ctx.dry_run:
                char_list = self.ctx.screen_registry.get_area("acquaintances", "角色列表区域")
                hit = self.ctx.vision.find_text(self.ctx.controller.capture(), char_list.rect, char_name, lcs_threshold=0.5)
                if hit.found and hit.center:
                    self.ctx.controller.click(hit.center)
                    self.ctx.sleep(0.35)
            self.ctx.click_area("acquaintances", "赠礼页签", wait_sec=0.35)

            stock = self._read_gift_stock(target.gift_id)
            missing = max(0, target.daily_count - stock)
            if missing > 0 and cfg.auto_buy_when_empty:
                bought = self._buy_gift_from_shop(target.gift_id, missing)
                stock += bought
                self.ctx.goto_screen("acquaintances")
                self.ctx.click_area("acquaintances", "赠礼页签", wait_sec=0.35)

            send_qty = min(target.daily_count, stock)
            if send_qty <= 0:
                self.ctx.log(f"[送礼] 跳过 {char_name}：{gift_name} 库存为 0 且未补货")
                continue

            self.ctx.log(f"[送礼] 向 {char_name} 赠送 {gift_name} ×{send_qty}")
            for _ in range(send_qty):
                if self.ctx.should_stop():
                    break
                self.ctx.click_area("acquaintances", "礼物选择区域", wait_sec=0.2)
                self.ctx.click_area("acquaintances", "赠送按钮", wait_sec=0.35)

            self.gifts_sent[target.character_id] = self.gifts_sent.get(target.character_id, 0) + send_qty
            if target.gift_id in self._stock_overrides:
                self._stock_overrides[target.gift_id] = max(0, self._stock_overrides[target.gift_id] - send_qty)

        return NodeResult.ok(
            gifts_sent=self.gifts_sent,
            gifts_bought=self.gifts_bought,
            budget_spent=self.budget_spent,
        )

    @node_from("逐角色检查库存并送礼")
    @operation_node("返回大世界")
    def finish(self) -> NodeResult:
        self.ctx.goto_screen("world")
        total_sent = sum(self.gifts_sent.values())
        total_bought = sum(self.gifts_bought.values())
        return NodeResult.ok(
            f"自动送礼完成：送出 {total_sent} 件，自动补购 {total_bought} 件（花费 {self.budget_spent}）",
            gifts_sent=self.gifts_sent,
            gifts_bought=self.gifts_bought,
            budget_spent=self.budget_spent,
        )
