"""Harbor Gift Catalog (18 items), 14-character favorite cache & 3-phase batch gifting planner.

Catalog data, 9x2 银河商港 shop layout, verified favorite mapping, and 3-phase
(Scan -> Batch Buy -> Batch Gift) planning algorithm adapted from YXHXianYu/MaaSP (MIT License).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from sp_assistant.core.resolution import Point, Rect

MAX_GIFTS_PER_CHAR = 3
MAX_GIFTS_PER_DAY = 12

GOLD_GIFT_PRICE = 10000
PURPLE_GIFT_PRICE = 2000

# 1920x1080 exact 1.5x scaling of verified 1280x720 银河商港 → 礼物 9x2 card grid
SHOP_COL_XS_1080P: tuple[int, ...] = (147, 347, 546, 746, 945, 1143, 1343, 1542, 1742)
SHOP_ROW_YS_1080P: tuple[int, ...] = (315, 623)
MODAL_PLUS_BTN_1080P = Point(1289, 641)
MODAL_QTY_ROI_1080P = Rect(672, 518, 1248, 670)

# Strictly forbidden keywords inside a Harbor Gift purchase confirmation modal
FORBIDDEN_HARBOR_KEYWORDS: tuple[str, ...] = (
    "充值",
    "星辉",
    "哲人石",
    "哲石炼取",
    "月卡",
    "兑换码",
    "补充精力",
    "购买精力",
    "反应釜晶体",
    "破幕",
    "¥",
    "￥",
)

# Valid gold/purple ratio presets (always sum <= MAX_GIFTS_PER_CHAR)
RATIO_PRESETS: dict[str, tuple[int, int]] = {
    "P3G0": (0, 3),
    "G1P2": (1, 2),
    "G2P1": (2, 1),
    "G3P0": (3, 0),
    "P2G0": (0, 2),
    "P1G0": (0, 1),
    "G1P0": (1, 0),
    "G2P0": (2, 0),
    "G1P1": (1, 1),
}


@dataclass(frozen=True)
class HarborGiftItem:
    """Single gift item sold in 银河商港 → 礼物."""

    key: str
    name: str
    tier: str  # "gold" | "purple"
    price: int
    shop_row: int  # 0 = top gold row, 1 = bottom purple row
    shop_col: int  # 0..8 left-to-right

    @property
    def shop_center_1080p(self) -> Point:
        return Point(SHOP_COL_XS_1080P[self.shop_col], SHOP_ROW_YS_1080P[self.shop_row])


# Verified 18 gifts in 银河商港 → 礼物 (9 gold top row, 9 purple bottom row)
HARBOR_GIFT_ITEMS: tuple[HarborGiftItem, ...] = (
    # Top row: Gold (10,000 silver coins each)
    HarborGiftItem("eternal_bouquet", "永生花束", "gold", GOLD_GIFT_PRICE, 0, 0),
    HarborGiftItem("honey_gin", "柔蜜金酒", "gold", GOLD_GIFT_PRICE, 0, 1),
    HarborGiftItem("mini_gym_set", "小型训练器械组", "gold", GOLD_GIFT_PRICE, 0, 2),
    HarborGiftItem("silver_caliper", "袖珍液银卡尺", "gold", GOLD_GIFT_PRICE, 0, 3),
    HarborGiftItem("silver_creature", "观赏型液银生物", "gold", GOLD_GIFT_PRICE, 0, 4),
    HarborGiftItem("key_intel", "关键情报", "gold", GOLD_GIFT_PRICE, 0, 5),
    HarborGiftItem("limited_lipstick", "限量口红", "gold", GOLD_GIFT_PRICE, 0, 6),
    HarborGiftItem("exotic_attire", "精致的异国衣装", "gold", GOLD_GIFT_PRICE, 0, 7),
    HarborGiftItem("tropical_fruit", "珍稀热带水果", "gold", GOLD_GIFT_PRICE, 0, 8),
    # Bottom row: Purple (2,000 silver coins each)
    HarborGiftItem("rabbit_candy", "大耳兔奶糖", "purple", PURPLE_GIFT_PRICE, 1, 0),
    HarborGiftItem("tabloid_mag", "花边杂志", "purple", PURPLE_GIFT_PRICE, 1, 1),
    HarborGiftItem("science_frontier", "《科学前沿》合订本", "purple", PURPLE_GIFT_PRICE, 1, 2),
    HarborGiftItem("potted_plant", "观叶植物", "purple", PURPLE_GIFT_PRICE, 1, 3),
    HarborGiftItem("robot_cat_plush", "自律机械猫咪玩偶", "purple", PURPLE_GIFT_PRICE, 1, 4),
    HarborGiftItem("vintage_record", "复古唱片", "purple", PURPLE_GIFT_PRICE, 1, 5),
    HarborGiftItem("enamel_watch", "珐琅怀表", "purple", PURPLE_GIFT_PRICE, 1, 6),
    HarborGiftItem("lucky_charm", "好运护符", "purple", PURPLE_GIFT_PRICE, 1, 7),
    HarborGiftItem("magic_cards", "魔术扑克", "purple", PURPLE_GIFT_PRICE, 1, 8),
)

HARBOR_GIFT_CATALOG: dict[str, HarborGiftItem] = {item.key: item for item in HARBOR_GIFT_ITEMS}
HARBOR_GIFT_NAME_TO_KEY: dict[str, str] = {item.name: item.key for item in HARBOR_GIFT_ITEMS}


@dataclass(frozen=True)
class CharacterFavorites:
    """Verified favorite gifts for a character (gold keys and purple keys)."""

    name: str
    gold: tuple[str, ...]
    purple: tuple[str, ...]

    @property
    def all_keys(self) -> tuple[str, ...]:
        return self.gold + self.purple


# Live-verified favorite gifts for 14 characters (同谋 → 记录 → 送礼指南)
CHARACTER_FAVORITES_CACHE: dict[str, CharacterFavorites] = {
    "阿芙": CharacterFavorites("阿芙", ("silver_creature",), ("rabbit_candy", "robot_cat_plush")),
    "菲斯": CharacterFavorites("菲斯", ("limited_lipstick", "tropical_fruit"), ("tabloid_mag",)),
    "法索": CharacterFavorites("法索", ("silver_creature",), ("science_frontier", "enamel_watch")),
    "考狄莱": CharacterFavorites("考狄莱", ("limited_lipstick", "exotic_attire"), ("potted_plant",)),
    "边沁": CharacterFavorites("边沁", ("key_intel",), ("vintage_record", "enamel_watch")),
    "厄什栗": CharacterFavorites("厄什栗", ("eternal_bouquet", "exotic_attire"), ("science_frontier",)),
    "雷可司": CharacterFavorites("雷可司", ("mini_gym_set",), ("enamel_watch",)),
    "馨西亚二世": CharacterFavorites("馨西亚二世", ("tropical_fruit",), ("rabbit_candy", "robot_cat_plush")),
    "格林": CharacterFavorites("格林", ("exotic_attire",), ("tabloid_mag", "magic_cards")),
    "劳伦": CharacterFavorites("劳伦", ("honey_gin", "key_intel"), ("robot_cat_plush",)),
    "咯噔队长": CharacterFavorites("咯噔队长", ("silver_caliper",), ("rabbit_candy", "magic_cards")),
    "蓝舌": CharacterFavorites("蓝舌", ("key_intel",), ("vintage_record", "magic_cards")),
    "梭闪": CharacterFavorites("梭闪", ("mini_gym_set", "tropical_fruit"), ("robot_cat_plush",)),
    "古科": CharacterFavorites("古科", ("silver_caliper", "silver_creature"), ("potted_plant",)),
}

# Bridge SP Assistant character_id / aliases to canonical favorite-table names
CHARACTER_ALIAS_MAP: dict[str, str] = {
    "cinderella": "厄什栗",
    "灰姑娘": "厄什栗",
    "ashley": "厄什栗",
    "afu": "阿芙",
    "fess": "菲斯",
    "faith": "菲斯",
    "fasol": "法索",
    "法索医生": "法索",
    "kaodilai": "考狄莱",
    "bianqin": "边沁",
    "bentham": "边沁",
    "rex": "雷可司",
    "雷克斯": "雷可司",
    "cynthia_ii": "馨西亚二世",
    "馨西亚": "馨西亚二世",
    "green": "格林",
    "lauren": "劳伦",
    "captain_gedeng": "咯噔队长",
    "blue_tongue": "蓝舌",
    "suoshan": "梭闪",
    "guke": "古科",
}


def resolve_character_favorites(name_or_id: str) -> CharacterFavorites | None:
    """Resolve a character_id, nickname, or OCR Chinese name into verified CharacterFavorites."""
    cleaned = re.sub(r"[\s·•\-_()（）]+", "", name_or_id or "").strip()
    if not cleaned:
        return None
    if cleaned in CHARACTER_FAVORITES_CACHE:
        return CHARACTER_FAVORITES_CACHE[cleaned]
    lower = cleaned.lower()
    if lower in CHARACTER_ALIAS_MAP:
        return CHARACTER_FAVORITES_CACHE.get(CHARACTER_ALIAS_MAP[lower])
    if cleaned in CHARACTER_ALIAS_MAP:
        return CHARACTER_FAVORITES_CACHE.get(CHARACTER_ALIAS_MAP[cleaned])
    for canonical, favs in CHARACTER_FAVORITES_CACHE.items():
        if canonical in cleaned or cleaned in canonical:
            return favs
    return None


def parse_ratio_preset(
    ratio_key: str | None,
    *,
    default_gold: int = 0,
    default_purple: int = MAX_GIFTS_PER_CHAR,
) -> tuple[int, int]:
    """Decode ratio preset (e.g. 'P3G0', 'G1P2') into `(gold_count, purple_count)`."""
    if not ratio_key:
        return default_gold, default_purple
    return RATIO_PRESETS.get(ratio_key.upper(), (default_gold, default_purple))


@dataclass(frozen=True)
class CharacterGiftPlan:
    character: str
    gold_count: int = 0
    purple_count: int = MAX_GIFTS_PER_CHAR
    auto_buy_gold: bool = False
    auto_buy_purple: bool = False

    def normalized(self, max_per_char: int = MAX_GIFTS_PER_CHAR) -> CharacterGiftPlan:
        g = max(0, min(max_per_char, int(self.gold_count)))
        p = max(0, min(max_per_char - g, int(self.purple_count)))
        return CharacterGiftPlan(
            character=self.character.strip(),
            gold_count=g,
            purple_count=p,
            auto_buy_gold=bool(self.auto_buy_gold),
            auto_buy_purple=bool(self.auto_buy_purple),
        )


@dataclass(frozen=True)
class ResolvedCharPlan:
    character: str
    favorites: CharacterFavorites
    gold_target: int
    purple_target: int
    planned_gifts: dict[str, int]
    buy_gifts: dict[str, int]


@dataclass(frozen=True)
class GiftExecutionPlan:
    char_plans: list[ResolvedCharPlan] = field(default_factory=list)
    shopping_list: dict[str, int] = field(default_factory=dict)
    estimated_cost: int = 0
    total_gifts: int = 0


def _allocate_tier(
    need: int,
    fav_keys: tuple[str, ...],
    auto_buy: bool,
    virtual_inv: dict[str, int],
) -> tuple[dict[str, int], dict[str, int]]:
    planned: dict[str, int] = {}
    to_buy: dict[str, int] = {}
    if need <= 0 or not fav_keys:
        return planned, to_buy

    rem = need
    ranked = sorted(fav_keys, key=lambda k: (-virtual_inv.get(k, 0), fav_keys.index(k)))
    for key in ranked:
        avail = virtual_inv.get(key, 0)
        if avail <= 0 or rem <= 0:
            continue
        take = min(avail, rem)
        virtual_inv[key] = avail - take
        planned[key] = planned.get(key, 0) + take
        rem -= take

    if rem > 0 and auto_buy:
        buy_key = ranked[0]
        to_buy[buy_key] = to_buy.get(buy_key, 0) + rem
        planned[buy_key] = planned.get(buy_key, 0) + rem

    return planned, to_buy


def build_gift_execution_plan(
    entries: list[CharacterGiftPlan],
    inventory: dict[str, int],
    *,
    favorites_map: dict[str, CharacterFavorites] | None = None,
    max_per_char: int = MAX_GIFTS_PER_CHAR,
    max_per_day: int = MAX_GIFTS_PER_DAY,
) -> GiftExecutionPlan:
    """Compute per-character favorite gift plan & unified 银河商港 shopping list."""
    virtual_inv = {k: max(0, int(v)) for k, v in inventory.items()}
    seen_chars: set[str] = set()
    remaining_day = max(0, int(max_per_day))

    char_plans: list[ResolvedCharPlan] = []
    shopping_list: dict[str, int] = {}
    total_gifts = 0

    for raw_entry in entries:
        if remaining_day <= 0:
            break
        entry = raw_entry.normalized(max_per_char=max_per_char)
        if not entry.character:
            continue
        favs = (
            favorites_map.get(entry.character)
            if favorites_map is not None
            else resolve_character_favorites(entry.character)
        )
        if favs is None or favs.name in seen_chars:
            continue
        seen_chars.add(favs.name)

        gold_need = min(entry.gold_count, remaining_day)
        purple_need = min(entry.purple_count, remaining_day - gold_need)

        g_plan, g_buy = _allocate_tier(gold_need, favs.gold, entry.auto_buy_gold, virtual_inv)
        p_plan, p_buy = _allocate_tier(purple_need, favs.purple, entry.auto_buy_purple, virtual_inv)

        planned: dict[str, int] = {}
        for src in (g_plan, p_plan):
            for k, v in src.items():
                planned[k] = planned.get(k, 0) + v

        buy_for_char: dict[str, int] = {}
        for src in (g_buy, p_buy):
            for k, v in src.items():
                buy_for_char[k] = buy_for_char.get(k, 0) + v
                shopping_list[k] = shopping_list.get(k, 0) + v

        char_total = sum(planned.values())
        if char_total <= 0:
            continue

        remaining_day -= char_total
        total_gifts += char_total
        char_plans.append(
            ResolvedCharPlan(
                character=favs.name,
                favorites=favs,
                gold_target=sum(g_plan.values()),
                purple_target=sum(p_plan.values()),
                planned_gifts=planned,
                buy_gifts=buy_for_char,
            )
        )

    estimated_cost = sum(
        qty * HARBOR_GIFT_CATALOG[k].price
        for k, qty in shopping_list.items()
        if k in HARBOR_GIFT_CATALOG
    )
    return GiftExecutionPlan(
        char_plans=char_plans,
        shopping_list=shopping_list,
        estimated_cost=estimated_cost,
        total_gifts=total_gifts,
    )


def parse_shop_coin_balance(
    ocr_hits: list[tuple[str, float, Rect]],
    *,
    frame_width: int = 1920,
    top_y_max: int = 140,
) -> int | None:
    """Parse silver coin balance from top-right currency bar in 银河商港."""
    candidates: list[tuple[int, int]] = []
    for text, _conf, rect in ocr_hits:
        if rect.y1 > top_y_max or rect.x1 < int(frame_width * 0.48):
            continue
        cleaned = text.replace(",", "").replace("，", "").replace(" ", "")
        # Skip ratios like '120/240' or time stamps
        if "/" in cleaned or ":" in cleaned:
            continue
        m = re.fullmatch(r"(\d{3,9})", cleaned)
        if m:
            candidates.append((rect.x1, int(m.group(1))))
    if not candidates:
        return None
    # Silver coin counter is typically the largest integer or leftmost of top-right currency badges
    candidates.sort(key=lambda item: (-item[1], item[0]))
    return candidates[0][1]


def parse_modal_exchange_qty(ocr_hits: list[tuple[str, float, Rect]]) -> int | None:
    """Parse selected exchange quantity (1..99) shown inside the 银河商港 purchase modal."""
    for text, _conf, _rect in ocr_hits:
        cleaned = text.replace(" ", "").strip()
        m_label = re.search(r"兑换数量[:：](\d{1,2})", cleaned)
        if m_label:
            val = int(m_label.group(1))
            if 1 <= val <= 99:
                return val
    for text, _conf, _rect in ocr_hits:
        cleaned = text.strip()
        m = re.fullmatch(r"(\d{1,2})", cleaned)
        if m:
            val = int(m.group(1))
            if 1 <= val <= 99:
                return val
    return None
