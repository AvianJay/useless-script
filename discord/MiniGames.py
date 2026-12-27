from globalenv import (
    bot,
    start_bot,
    get_user_data,
    set_user_data,
    get_server_config,
    set_server_config,
    get_all_server_config_key,
    get_emoji_mention_by_name,
)
import discord
from Economy import (
    get_balance,
    mutate_balance_atomic,
    mutate_balances_atomic,
    display_currency,
    get_currency_name as _raw_currency_name,
    record_transaction,
    log_transaction,
    queue_economy_audit_log,
    GLOBAL_GUILD_ID,
    interaction_uses_server_scope,
)
from casino_rules import (
    BET_MAX,
    BET_MIN,
    BJ_RANKS,
    BJ_SUITS,
    HL_HOUSE_FACTOR,
    HL_MAX_MULT,
    HL_RANK_NAMES,
    LOTTERY_CONFIG_KEY,
    LOTTERY_PAYOUT_RATIO,
    ROULETTE_RED_NUMBERS,
    SCRATCH_SYMBOLS,
    SLOT_PAIR_PAYOUT,
    SLOT_SYMBOLS,
    SLOT_TRIPLE_PAYOUT,
    TOWER_CACTUS_PER_LEVEL,
    TOWER_LEVELS,
    TOWER_MULTIPLIERS,
    TOWER_TILES_PER_LEVEL,
    allocate_lottery_payouts,
    bj_hand_str,
    bj_hand_value,
    bj_is_blackjack,
    bj_new_deck,
    bj_settle,
    create_scratch_grid,
    create_tower_grid,
    default_lottery_state,
    draw_scratch_prize,
    hl_draw_next,
    hl_apply_win,
    hl_probs,
    hl_rank_name,
    normalize_lottery_state,
    next_lottery_draw_at,
    parse_lottery_draw_at,
    play_coinflip,
    play_dice,
    play_roulette,
    play_scratchcard,
    play_slots,
    roulette_bet_label,
    roulette_color,
    roulette_is_win,
    scratch_grid_text,
    slots_multiplier,
    spin_slots,
)
from casino_service import CasinoError, default_casino_service
from discord.ext import commands, tasks
from discord import app_commands
from logger import log
import logging

import random
import secrets
import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Dict, Tuple, Any
from collections import Counter
from contextlib import asynccontextmanager

import i18n
from i18n import t


def get_currency_name(guild_id: int) -> str:
    """顯示用貨幣名稱；全域幣 token 依語言對映，guild 自訂名稱原樣通過。

    寫進 DB 的 currency 欄位一律用 _raw_currency_name()。
    """
    return display_currency(_raw_currency_name(guild_id))


# -----------------------------
# DOOM (from doomcord.py)
# -----------------------------

def generate_doom_embed(link="https://doom.p2r3.com/i.webp", step=None):
    embed = discord.Embed(color=0xff0000)
    if step:
        if step not in ["w", "a", "s", "d", "q", "e"]:
            raise ValueError("Invalid step")
        link = link.replace("i", step + "i")
    embed.set_image(url=link)
    embed.set_footer(text="Doomcord by PortalRunner", icon_url="https://yt3.ggpht.com/ytc/AIdro_mWb-zYQYCfaIC0pRsxHQqxQiIIpDLXOhB1YZXPgMKGsQ=s68-c-k-c0x00ffffff-no-rj")
    return embed, link


# -----------------------------
# Card / Rules
# -----------------------------

SUITS = ["♣", "♦", "♥", "♠"]          # low -> high
RANKS = ["3","4","5","6","7","8","9","10","J","Q","K","A","2"]  # low -> high

def r_value(rank: str) -> int:
    return RANKS.index(rank)

def s_value(suit: str) -> int:
    return SUITS.index(suit)

@dataclass(frozen=True)
class Card:
    rank: str
    suit: str

    @property
    def power(self) -> Tuple[int, int]:
        # rank then suit
        return (r_value(self.rank), s_value(self.suit))

    def __str__(self) -> str:
        return f"{self.rank}{self.suit}"

@dataclass
class Ruleset:
    must_start_with_3d: bool = True      # 首手必包含 3♦
    allow_2_in_straight: bool = False    # 一般規則：2 不算順子
    # 之後可擴充：花色順序、同花比較規則等


# -----------------------------
# Game State
# -----------------------------

@dataclass
class PlayerState:
    user_id: int
    hand: List[Card] = field(default_factory=list)
    passed: bool = False
    finished: bool = False

@dataclass
class Game:
    channel_id: int
    owner_id: int
    guild_id: int = 0  # 伺服器 ID，DM 為 0 用全域幣
    rules: Ruleset = field(default_factory=Ruleset)
    players: List[PlayerState] = field(default_factory=list)
    stake: float = 0  # 賭注（每人），0 = 不賭

    started: bool = False
    first_trick: bool = True

    turn_index: int = 0
    table_cards: Optional[List[Card]] = None
    table_owner: Optional[int] = None

    lobby_message_id: Optional[int] = None
    lobby_message: Optional[discord.Message] = None  # 存參考，user-install 時 fetch_message 常失敗
    finish_order: List[int] = field(default_factory=list)  # 依出完牌順序：第 1 名、第 2 名…
    stake_paid: bool = False  # 賭注局獎金是否已發放（只發一次）
    settlement_id: str = field(default_factory=lambda: f"big2:{uuid.uuid4().hex}", init=False)
    closing: bool = field(default=False, init=False)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    active_view: Optional[discord.ui.View] = field(default=None, init=False, repr=False)

    def current_player(self) -> PlayerState:
        return self.players[self.turn_index]

    def is_game_over(self) -> bool:
        return len(self.alive()) <= 1

    def ensure_turn_alive(self) -> None:
        """確保 turn_index 指向未出完的玩家，若全出完則不變。"""
        n = len(self.players)
        for _ in range(n):
            if not self.players[self.turn_index].finished:
                return
            self.turn_index = (self.turn_index + 1) % n

    def find_player(self, uid: int) -> PlayerState:
        return next(p for p in self.players if p.user_id == uid)

    def index_of(self, uid: int) -> int:
        for i, p in enumerate(self.players):
            if p.user_id == uid:
                return i
        return -1

    def alive(self) -> List[PlayerState]:
        return [p for p in self.players if not p.finished]

    def next_turn(self):
        n = len(self.players)
        for _ in range(n):
            self.turn_index = (self.turn_index + 1) % n
            if not self.players[self.turn_index].finished:
                return

    def trick_passed_count(self) -> int:
        # count passed players among unfinished players excluding table_owner
        c = 0
        for p in self.players:
            if p.finished:
                continue
            if self.table_owner is not None and p.user_id == self.table_owner:
                continue
            if p.passed:
                c += 1
        return c

    def trick_active_count(self) -> int:
        # number of unfinished players excluding table_owner
        c = 0
        for p in self.players:
            if p.finished:
                continue
            if self.table_owner is not None and p.user_id == self.table_owner:
                continue
            c += 1
        return c

    def reset_trick(self):
        # Clear table and reset passed flags (new trick starts)
        self.table_cards = None
        self.table_owner = None
        for p in self.players:
            p.passed = False


# -----------------------------
# Hand evaluation and comparison
# -----------------------------

# Hand Types: higher number = stronger
HT_SINGLE = 1
HT_PAIR = 2
HT_TRIPLE = 3
HT_STRAIGHT = 4
HT_FLUSH = 5
HT_FULLHOUSE = 6
HT_FOUROK = 7
HT_STRAIGHTFLUSH = 8

def sort_cards(cards: List[Card]) -> List[Card]:
    return sorted(cards, key=lambda c: c.power)

def max_card(cards: List[Card]) -> Card:
    return max(cards, key=lambda c: c.power)

def is_straight_5(cards: List[Card], rules: Ruleset) -> Tuple[bool, Card]:
    # Big Two typical: 2 not allowed in straight (unless rules allow).
    sc = sort_cards(cards)
    ranks = [r_value(c.rank) for c in sc]

    if not rules.allow_2_in_straight and r_value("2") in ranks:
        return False, sc[-1]

    # must be consecutive ranks
    for i in range(4):
        if ranks[i+1] - ranks[i] != 1:
            return False, sc[-1]
    # highest card determines straight strength (rank then suit)
    return True, sc[-1]

def hand_signature(cards: List[Card], rules: Ruleset) -> Tuple[int, Any]:
    """
    Return (hand_type, key) where key is comparable tuple for tie-break.
    Higher (hand_type, key) means stronger.
    """
    n = len(cards)
    cards_sorted = sort_cards(cards)

    if n == 1:
        c = cards_sorted[0]
        return (HT_SINGLE, c.power)

    if n == 2:
        if cards_sorted[0].rank != cards_sorted[1].rank:
            raise ValueError(t("minigames.err.not_pair"))
        # compare by rank, then highest suit among the pair
        rank = r_value(cards_sorted[0].rank)
        high_suit = max(s_value(cards_sorted[0].suit), s_value(cards_sorted[1].suit))
        return (HT_PAIR, (rank, high_suit))

    if n == 3:
        if not (cards_sorted[0].rank == cards_sorted[1].rank == cards_sorted[2].rank):
            raise ValueError(t("minigames.err.not_triple"))
        rank = r_value(cards_sorted[0].rank)
        high_suit = max(s_value(c.suit) for c in cards_sorted)
        return (HT_TRIPLE, (rank, high_suit))

    if n != 5:
        raise ValueError(t("minigames.err.card_count"))

    # count ranks/suits
    rank_counts = Counter(c.rank for c in cards_sorted)
    suit_counts = Counter(c.suit for c in cards_sorted)

    is_flush = (len(suit_counts) == 1)
    is_straight, top = is_straight_5(cards_sorted, rules)

    if is_straight and is_flush:
        # highest card decides
        return (HT_STRAIGHTFLUSH, top.power)

    # Four of a kind: 4 + 1
    if sorted(rank_counts.values()) == [1,4]:
        quad_rank = None
        kicker = None
        for r, cnt in rank_counts.items():
            if cnt == 4:
                quad_rank = r
            else:
                kicker = r
        # tie-break: quad rank, then kicker highest suit (for completeness)
        quad_val = r_value(quad_rank)
        kicker_cards = [c for c in cards_sorted if c.rank == kicker]
        return (HT_FOUROK, (quad_val, max_card(kicker_cards).power))

    # Full house: 3 + 2
    if sorted(rank_counts.values()) == [2,3]:
        trip_rank = None
        pair_rank = None
        for r, cnt in rank_counts.items():
            if cnt == 3:
                trip_rank = r
            else:
                pair_rank = r
        return (HT_FULLHOUSE, (r_value(trip_rank), r_value(pair_rank)))

    if is_flush:
        # flush: compare the sorted powers from highest to lowest
        powers_desc = sorted((c.power for c in cards_sorted), reverse=True)
        return (HT_FLUSH, tuple(powers_desc))

    if is_straight:
        return (HT_STRAIGHT, top.power)

    raise ValueError(t("minigames.err.not_five_card_hand"))

def legal_size(cards: List[Card]) -> bool:
    return len(cards) in (1,2,3,5)

def must_follow_table(prev: Optional[List[Card]], new: List[Card]) -> bool:
    if prev is None:
        return True
    return len(prev) == len(new)

def can_pass(game: Game, player: PlayerState) -> Tuple[bool, str]:
    # cannot pass when table is empty (lead required)
    if game.table_cards is None:
        return False, t("minigames.err.cannot_pass_empty")
    return True, ""

def _has_3d(cards: List[Card]) -> bool:
    """用數字索引判斷，避免字元比對問題。"""
    return any(r_value(c.rank) == 0 and s_value(c.suit) == 1 for c in cards)


def deal_big2(game: Game) -> None:
    deck = [Card(r, s) for r in RANKS for s in SUITS]
    random.shuffle(deck)
    count = len(game.players) * 13
    if game.rules.must_start_with_3d:
        # If 3♦ landed in the undealt tail, swap with a uniformly chosen dealt card.
        index = deck.index(Card("3", "♦"))
        if index >= count:
            target = random.randrange(count)
            deck[index], deck[target] = deck[target], deck[index]
    game.turn_index = max(0, game.index_of(game.owner_id))
    for i, player in enumerate(game.players):
        player.hand = sort_cards(deck[i * 13 : (i + 1) * 13])
        player.passed = player.finished = False
        if game.rules.must_start_with_3d and _has_3d(player.hand):
            game.turn_index = i
    game.first_trick = True
    game.reset_trick()


def is_first_move_requires_3d(game: Game, chosen: List[Card]) -> Tuple[bool, str]:
    if game.rules.must_start_with_3d and game.first_trick and game.table_cards is None:
        if not _has_3d(chosen):
            return False, t("minigames.err.first_move_3d")
    return True, ""

def beats(prev: Optional[List[Card]], new: List[Card], rules: Ruleset) -> bool:
    # if no previous, always ok
    if prev is None:
        return True

    if len(prev) != len(new):
        return False

    prev_type, prev_key = hand_signature(prev, rules)
    new_type, new_key = hand_signature(new, rules)

    # For same size: 1/2/3 must be same type; 5 can be different but compares by type strength.
    if len(new) in (1,2,3):
        if prev_type != new_type:
            return False
        return (new_key > prev_key)

    # 5-card: compare type first, then key
    if new_type != prev_type:
        return new_type > prev_type
    return new_key > prev_key


# -----------------------------
# Tower Game
# -----------------------------

EMOJI_SAFE = "🟦"
EMOJI_REVEALED_SAFE = "✅"
EMOJI_CACTUS = "🌵"


@dataclass
class TowerGame:
    """Tower 爬塔遊戲狀態"""
    user_id: int
    channel_id: int
    guild_id: int
    bet: float
    current_level: int  # 1-based，1~5
    grid: List[List[int]]  # grid[level][tile_idx] = 0=安全, 1=仙人掌
    picked_per_level: Dict[int, Tuple[int, bool]] = field(default_factory=dict)  # level -> (tile_idx, is_cactus)
    awaiting_continue: bool = False  # 選到安全格後等待 繼續/提現
    game_over_cactus: bool = False  # 踩到仙人掌，仙人掌按鈕變紅
    game_over_reveal_all: bool = False  # 遊戲結束後揭露全部仙人掌
    message_id: Optional[int] = None
    message: Optional[discord.Message] = None
    active_view: Optional[discord.ui.View] = field(default=None, init=False, repr=False)

    def safe_level(self) -> int:
        """目前已安全達到的層數（可提現的倍率層）"""
        safe_levels = [lv for lv, (_, is_cactus) in self.picked_per_level.items() if not is_cactus]
        return max(safe_levels) if safe_levels else 0

# -----------------------------
# 賭博遊戲共用
# -----------------------------


def resolve_game_guild_id(interaction: discord.Interaction, use_global: bool = False) -> int:
    """決定遊戲使用的經濟範圍：use_global 或非伺服器情境走全域幣。"""
    if use_global or not interaction_uses_server_scope(interaction):
        return GLOBAL_GUILD_ID
    return interaction.guild.id


async def game_emoji(name: str, fallback: str) -> str:
    """取得已上傳的 app emoji，沒有就用 Unicode fallback。"""
    mention = await get_emoji_mention_by_name(name)
    if mention == f":{name}:":
        return fallback
    return mention


# -----------------------------
# Roulette / Dice / Coinflip / Scratchcard / Lottery
# -----------------------------

@dataclass
class ScratchcardGame:
    user_id: int
    channel_id: int
    guild_id: int
    bet: float
    prize_key: str
    prize_name: str
    multiplier: float
    grid: List[str]
    settled: bool = False
    message: Optional[discord.Message] = None
    active_view: Optional[discord.ui.View] = field(default=None, init=False, repr=False)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


# -----------------------------
# Slots 拉霸機
# -----------------------------

# -----------------------------
# HighLow 比大小
# -----------------------------


@dataclass
class HighLowGame:
    user_id: int
    channel_id: int
    guild_id: int
    bet: float
    current_rank: int
    current_suit: str
    streak: int = 0
    pot: float = 0.0
    message: Optional[discord.Message] = None
    active_view: Optional[discord.ui.View] = field(default=None, init=False, repr=False)


# -----------------------------
# Blackjack 21點
# -----------------------------

@dataclass
class BlackjackGame:
    user_id: int
    channel_id: int
    guild_id: int
    bet: float  # 總下注（Double 後翻倍）
    deck: List[Tuple[str, str]]
    player_hand: List[Tuple[str, str]] = field(default_factory=list)
    dealer_hand: List[Tuple[str, str]] = field(default_factory=list)
    doubled: bool = False
    settled: bool = False
    message: Optional[discord.Message] = None
    active_view: Optional[discord.ui.View] = field(default=None, init=False, repr=False)


# -----------------------------
# Discord Views
# -----------------------------

class LobbyView(i18n.I18nView):
    def __init__(self, cog: "MiniGamesCog", game: Game):
        super().__init__(timeout=600)
        self.cog = cog
        self.game = game
        self.message = None

        self.rule_select = discord.ui.Select(
            placeholder=i18n.K("minigames.bigtwo.select.rules_ph"),
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(label=t("minigames.bigtwo.rules.classic"), value="classic"),
                discord.SelectOption(label=t("minigames.bigtwo.rules.free_start"), value="free_start"),
            ]
        )
        self.rule_select.callback = self.on_rule_change
        self.add_item(self.rule_select)

        self.stake_select = discord.ui.Select(
            placeholder=i18n.K("minigames.bigtwo.select.stake_ph"),
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(label=t("minigames.bigtwo.stake.none"), value="0"),
                discord.SelectOption(label=t("minigames.bigtwo.stake.amount", amount=10), value="10"),
                discord.SelectOption(label=t("minigames.bigtwo.stake.amount", amount=50), value="50"),
                discord.SelectOption(label=t("minigames.bigtwo.stake.amount", amount=100), value="100"),
                discord.SelectOption(label=t("minigames.bigtwo.stake.amount", amount=500), value="500"),
            ]
        )
        self.stake_select.callback = self.on_stake_change
        self.add_item(self.stake_select)

    @discord.ui.button(label=i18n.K("minigames.btn.rules"), style=discord.ButtonStyle.secondary, row=1)
    async def rules_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message(
            embed=self.cog.big2_rules_embed(),
            ephemeral=True,
        )

    async def on_rule_change(self, interaction: discord.Interaction):
        if self.game.started or self.game.closing:
            return await interaction.response.send_message(t("minigames.err.game_over"), ephemeral=True)
        if interaction.user.id != self.game.owner_id:
            return await interaction.response.send_message(t("minigames.err.host_only_rules"), ephemeral=True)

        v = self.rule_select.values[0]
        if v == "classic":
            self.game.rules.must_start_with_3d = True
        elif v == "free_start":
            self.game.rules.must_start_with_3d = False

        await interaction.response.send_message(t("minigames.msg.rules_updated"), ephemeral=True)
        await self.cog.edit_lobby_message(interaction, self.game)

    async def on_stake_change(self, interaction: discord.Interaction):
        if self.game.started or self.game.closing:
            return await interaction.response.send_message(t("minigames.err.game_over"), ephemeral=True)
        if interaction.user.id != self.game.owner_id:
            return await interaction.response.send_message(t("minigames.err.host_only_stake"), ephemeral=True)
        v = self.stake_select.values[0]
        self.game.stake = float(v)
        await interaction.response.send_message(t("minigames.msg.stake_updated"), ephemeral=True)
        await self.cog.edit_lobby_message(interaction, self.game)

    @discord.ui.button(label=i18n.K("minigames.btn.join"), style=discord.ButtonStyle.primary)
    async def join_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.join(interaction, self.game)

    @discord.ui.button(label=i18n.K("minigames.btn.start"), style=discord.ButtonStyle.success)
    async def start_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.start(interaction, self.game)

    @discord.ui.button(label=i18n.K("minigames.btn.cancel"), style=discord.ButtonStyle.danger)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.game.owner_id:
            return await interaction.response.send_message(t("minigames.err.host_only_cancel"), ephemeral=True)
        if self.game.started or self.game.closing:
            return await interaction.response.send_message(t("minigames.err.game_over"), ephemeral=True)
        self.game.closing = True
        self.cog.games.pop(self.game.channel_id, None)
        await interaction.response.edit_message(content=t("minigames.bigtwo.table_cancelled"), embed=None, view=None)
        self.stop()

    async def on_timeout(self):
        if self.game.active_view is not self or self.game.started or self.game.closing:
            return
        self.game.closing = True
        self.game.active_view = None
        self.cog.games.pop(self.game.channel_id, None)
        for child in self.children:
            child.disabled = True
        if self.game.lobby_message is not None:
            try:
                await self.game.lobby_message.edit(content=t("minigames.bigtwo.lobby_timeout"), embed=None, view=self)
            except (discord.NotFound, discord.HTTPException):
                pass
        self.stop()


# -----------------------------
# Tower Views
# -----------------------------

class TowerConfirmView(i18n.I18nView):
    """確認開始 Tower 遊戲"""

    def __init__(self, cog: "MiniGamesCog", guild_id: int, bet: float):
        super().__init__(timeout=60)
        self.cog = cog
        self.guild_id = guild_id
        self.bet = bet
        self.message = None

    @discord.ui.button(label=i18n.K("minigames.btn.confirm_start"), style=discord.ButtonStyle.success)
    async def confirm_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self.cog.start_tower(interaction, self.bet, self.guild_id):
            self.stop()

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(content=t("minigames.tower.confirm_timeout"), embed=None, view=self)
            except (discord.NotFound, discord.HTTPException):
                pass


class TowerGameView(i18n.I18nView):
    """Tower 遊戲主介面：5 層按鈕恆顯 + 結束按鈕（第一層右邊）"""

    def __init__(self, cog: "MiniGamesCog", game: TowerGame):
        super().__init__(timeout=120)
        self.cog = cog
        self.game = game
        self.message = None
        self._build_buttons()

    def _build_buttons(self):
        self.clear_items()
        g = self.game
        safe = g.safe_level()
        current = g.current_level
        awaiting = g.awaiting_continue

        # 建立 5 層（L5 在上、L1 在下），每層 3 格，L1 右側加結束按鈕
        for level in range(TOWER_LEVELS, 0, -1):
            row_idx = TOWER_LEVELS - level
            for i in range(TOWER_TILES_PER_LEVEL):
                btn = discord.ui.Button(
                    label=EMOJI_SAFE,
                    custom_id=f"tile_{level}_{i}",
                    style=discord.ButtonStyle.primary,
                    row=row_idx,
                )
                self._set_tile_state(btn, level, i, safe, current, awaiting)
                self.add_item(btn)
            if level == 1:
                end_btn = discord.ui.Button(
                    label=t("minigames.btn.tower_stop"),
                    custom_id="tower_end",
                    style=discord.ButtonStyle.success,
                    row=row_idx,
                )
                self.add_item(end_btn)

        self._attach_callbacks()

    def _set_tile_state(self, btn: discord.ui.Button, level: int, tile_idx: int,
                        safe: int, current: int, awaiting: bool):
        """依狀態設定 label、style 與 disabled"""
        g = self.game
        is_cactus_tile = g.grid[level - 1][tile_idx] == 1

        # 遊戲結束：揭露全部仙人掌
        if g.game_over_reveal_all:
            btn.disabled = True
            if is_cactus_tile:
                btn.label = EMOJI_CACTUS
                if g.game_over_cactus:
                    btn.style = discord.ButtonStyle.danger
            else:
                if level in g.picked_per_level:
                    picked_idx, _ = g.picked_per_level[level]
                    btn.label = EMOJI_REVEALED_SAFE if tile_idx == picked_idx else EMOJI_SAFE
                else:
                    btn.label = EMOJI_SAFE
            return

        # 已通過的層：揭露仙人掌位置（安全格 ✅、仙人掌 🌵）
        if level in g.picked_per_level:
            picked_idx, hit_cactus = g.picked_per_level[level]
            btn.disabled = True
            if is_cactus_tile:
                btn.label = EMOJI_CACTUS
            elif tile_idx == picked_idx:
                btn.label = EMOJI_REVEALED_SAFE
            else:
                btn.label = EMOJI_REVEALED_SAFE
            return

        if awaiting:
            if level == current + 1:
                btn.label = EMOJI_SAFE
                btn.disabled = False
            else:
                btn.label = EMOJI_SAFE
                btn.disabled = True
        else:
            if level == current:
                btn.label = EMOJI_SAFE
                btn.disabled = False
            else:
                btn.label = EMOJI_SAFE
                btn.disabled = True

    def _attach_callbacks(self):
        async def on_tile_click(interaction: discord.Interaction, button: discord.ui.Button):
            parts = button.custom_id.split("_")
            if parts[0] == "tile":
                level = int(parts[1])
                tile_idx = int(parts[2])
                await self.cog.tower_pick_tile(interaction, self.game, level, tile_idx)
            elif button.custom_id == "tower_end":
                await self.cog.tower_cashout(interaction, self.game)

        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.callback = lambda i, b=child: on_tile_click(i, b)

    async def on_timeout(self):
        if self.game.active_view is not self:
            return
        self.game.active_view = None
        key = (self.game.channel_id, self.game.user_id)
        self.cog.tower_games.pop(key, None)
        for child in self.children:
            child.disabled = True
        if self.game.message is not None:
            try:
                await self.game.message.edit(content=t("minigames.msg.game_timeout"), embed=None, view=self)
            except (discord.NotFound, discord.HTTPException):
                pass
        self.stop()


class TableView(i18n.I18nView):
    def __init__(self, cog: "MiniGamesCog", game: Game):
        super().__init__(timeout=600)
        self.cog = cog
        self.game = game
        self.message = None

    @discord.ui.button(label=i18n.K("minigames.btn.my_hand"), style=discord.ButtonStyle.primary)
    async def myhand_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.game.closing or self.game.active_view is not self:
            return await interaction.response.send_message(t("minigames.err.game_over"), ephemeral=True)
        if not self.game.started:
            return await interaction.response.send_message(t("minigames.err.not_started"), ephemeral=True)
        if not any(p.user_id == interaction.user.id for p in self.game.players):
            return await interaction.response.send_message(t("minigames.err.not_at_table"), ephemeral=True)

        player = self.game.find_player(interaction.user.id)
        if player.finished:
            return await interaction.response.send_message(t("minigames.err.hand_empty"), ephemeral=True)
        if self.game.is_game_over():
            return await interaction.response.send_message(t("minigames.err.game_over"), ephemeral=True)

        view = HandView(self.cog, self.game, player.user_id)
        view.build_options(player.hand)

        embed = discord.Embed(
            title=t("minigames.bigtwo.your_hand_title"),
            description=" ".join(map(str, player.hand)),
            color=discord.Color.gold(),
        )
        embed.set_footer(text=t("minigames.bigtwo.hand_footer", count=len(player.hand)))
        await interaction.response.send_message(embed=embed, ephemeral=True, view=view)
        sent = await interaction.original_response()
        view.message = sent

    @discord.ui.button(label=i18n.K("minigames.btn.end_host"), style=discord.ButtonStyle.danger)
    async def end_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.game.owner_id:
            return await interaction.response.send_message(t("minigames.err.host_only_end"), ephemeral=True)
        if self.game.active_view is not self or self.game.closing or self.game.lock.locked():
            return await interaction.response.send_message(t("minigames.err.game_over"), ephemeral=True)
        self.game.closing = True
        # 先退還已收取的底注，否則房主一按結束就把全桌的錢銷毀了。
        self.cog.games.pop(self.game.channel_id, None)
        refunded = await self.cog.refund_big2_stakes(
            self.game, reason_detail=f"Host {interaction.user.id} ended the Big2 table early.")
        content = (t("minigames.bigtwo.game_ended_refunded")
                   if refunded else t("minigames.bigtwo.game_ended"))
        if self.game.stake and not refunded:
            content += "\n" + t("minigames.bigtwo.payment_pending")
        await interaction.response.edit_message(content=content, embed=None, view=None)
        self.stop()

    async def on_timeout(self):
        async with self.game.lock:
            if self.game.active_view is not self or self.game.closing:
                return
            self.game.closing = True
            self.game.active_view = None
            self.cog.games.pop(self.game.channel_id, None)
            refunded = await self.cog.refund_big2_stakes(
                self.game, reason_detail="Big2 table timed out before a winner was decided.")
        for child in self.children:
            child.disabled = True
        if self.game.lobby_message is not None:
            try:
                content = (t("minigames.bigtwo.timeout_refunded")
                           if refunded else t("minigames.msg.ended_by_timeout"))
                if self.game.stake and not refunded:
                    content += "\n" + t("minigames.bigtwo.payment_pending")
                await self.game.lobby_message.edit(content=content, view=self)
            except (discord.NotFound, discord.HTTPException):
                pass
        self.stop()


class HandView(i18n.I18nView):
    def __init__(self, cog: "MiniGamesCog", game: Game, player_id: int):
        super().__init__(timeout=60)
        self.cog = cog
        self.game = game
        self.player_id = player_id
        self.selected: List[str] = []
        self.message = None

        self.select = discord.ui.Select(
            placeholder=t("minigames.bigtwo.select.cards_ph"),
            min_values=1,
            max_values=5,
            options=[]
        )
        self.select.callback = self.on_select
        self.add_item(self.select)

    def build_options(self, cards: List[Card]):
        # 用數字索引當 value，避免 Discord 回傳時 ♦ 等符號編碼跑掉導致對不到 3♦
        # Discord Select 規定至少 5 個選項，不足時用佔位項補滿（parse 時會略過）
        self.select.options = [
            discord.SelectOption(label=str(c), value=f"{r_value(c.rank)}|{s_value(c.suit)}")
            for c in cards
        ]
        while len(self.select.options) < 5:
            i = len(self.select.options)
            self.select.options.append(
                discord.SelectOption(label="—", value=f"pad|{i}")
            )

    async def on_select(self, interaction: discord.Interaction):
        self.selected = self.select.values
        await interaction.response.defer(ephemeral=True)

    def parse_selected_cards(self, player: PlayerState) -> List[Card]:
        chosen: List[Card] = []
        for v in self.selected:
            try:
                ri, si = v.strip().split("|")
                if ri == "pad":
                    continue  # 佔位選項，略過
                rank, suit = RANKS[int(ri)], SUITS[int(si)]
            except (ValueError, IndexError):
                continue
            for c in player.hand:
                if c.rank == rank and c.suit == suit:
                    chosen.append(c)
                    break
        return chosen

    async def _edit_ephemeral_result(self, interaction: discord.Interaction, text: str, is_error: bool = False):
        """用 edit_original_response 編輯本次互動的 ephemeral 回覆。"""
        embed = discord.Embed(
            description=text,
            color=discord.Color.red() if is_error else discord.Color.green(),
        )
        try:
            await interaction.edit_original_response(content=None, embed=embed, view=None)
        except (discord.NotFound, discord.HTTPException):
            await interaction.followup.send(text, ephemeral=True)

    @discord.ui.button(label=i18n.K("minigames.btn.play_cards"), style=discord.ButtonStyle.success)
    async def play_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        async with self.game.lock:
            if self.game.closing or self.game.is_game_over():
                return await self._edit_ephemeral_result(interaction, t("minigames.err.game_over"), is_error=True)
            if interaction.user.id != self.player_id:
                return await self._edit_ephemeral_result(interaction, t("minigames.err.not_your_ui"), is_error=True)

            if self.game.current_player().user_id != self.player_id:
                return await self._edit_ephemeral_result(interaction, t("minigames.err.not_your_turn"), is_error=True)

            player = self.game.find_player(self.player_id)

            chosen = self.parse_selected_cards(player)
            if not chosen:
                return await self._edit_ephemeral_result(interaction, t("minigames.err.no_cards_selected"), is_error=True)

            if not legal_size(chosen):
                return await self._edit_ephemeral_result(interaction, t("minigames.err.card_count"), is_error=True)

            if not must_follow_table(self.game.table_cards, chosen):
                return await self._edit_ephemeral_result(interaction, t("minigames.err.must_match_count"), is_error=True)

            # validate shape
            try:
                _ = hand_signature(chosen, self.game.rules)
            except ValueError as e:
                return await self._edit_ephemeral_result(interaction, t("minigames.err.illegal_hand", reason=e), is_error=True)

            ok, reason = is_first_move_requires_3d(self.game, chosen)
            if not ok:
                return await self._edit_ephemeral_result(interaction, reason, is_error=True)

            # beat check
            try:
                if not beats(self.game.table_cards, chosen, self.game.rules):
                    return await self._edit_ephemeral_result(interaction, t("minigames.err.does_not_beat"), is_error=True)
            except ValueError as e:
                return await self._edit_ephemeral_result(interaction, t("minigames.err.compare_failed", reason=e), is_error=True)

            # apply play
            for c in chosen:
                player.hand.remove(c)

            player.passed = False
            self.game.table_cards = sort_cards(chosen)
            self.game.table_owner = player.user_id
            self.game.first_trick = False

            if len(player.hand) == 0:
                player.finished = True
                self.game.finish_order.append(player.user_id)

            # after a valid play, next turn continues（會跳過已出完的人）
            self.game.next_turn()
            self.game.ensure_turn_alive()
            if self.game.is_game_over() and len(self.game.finish_order) < len(self.game.players):
                for p in self.game.players:
                    if not p.finished:
                        self.game.finish_order.append(p.user_id)
                        break

            try:
                await self._edit_ephemeral_result(interaction, t("minigames.bigtwo.you_played", cards=' '.join(map(str, chosen))))
            finally:
                await self.cog.update_table_message(interaction.channel, self.game)
            self.stop()

    @discord.ui.button(label="Pass", style=discord.ButtonStyle.secondary)
    async def pass_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        async with self.game.lock:
            if self.game.closing or self.game.is_game_over():
                return await self._edit_ephemeral_result(interaction, t("minigames.err.game_over"), is_error=True)
            if interaction.user.id != self.player_id:
                return await self._edit_ephemeral_result(interaction, t("minigames.err.not_your_ui"), is_error=True)

            if self.game.current_player().user_id != self.player_id:
                return await self._edit_ephemeral_result(interaction, t("minigames.err.not_your_turn"), is_error=True)

            player = self.game.find_player(self.player_id)
            ok, reason = can_pass(self.game, player)
            if not ok:
                return await self._edit_ephemeral_result(interaction, reason, is_error=True)

            player.passed = True

            # If everyone else passed, reset trick and return to table_owner
            if self.game.table_owner is not None:
                if self.game.trick_active_count() > 0 and self.game.trick_passed_count() >= self.game.trick_active_count():
                    owner_idx = self.game.index_of(self.game.table_owner)
                    self.game.reset_trick()
                    if owner_idx >= 0:
                        self.game.turn_index = owner_idx
                    self.game.ensure_turn_alive()
                    if self.game.is_game_over() and len(self.game.finish_order) < len(self.game.players):
                        for p in self.game.players:
                            if not p.finished:
                                self.game.finish_order.append(p.user_id)
                                break
                    await self._edit_ephemeral_result(
                        interaction, t("minigames.bigtwo.all_passed")
                    )
                    await self.cog.update_table_message(interaction.channel, self.game)
                    self.stop()
                    return

            self.game.next_turn()
            self.game.ensure_turn_alive()
            if self.game.is_game_over() and len(self.game.finish_order) < len(self.game.players):
                for p in self.game.players:
                    if not p.finished:
                        self.game.finish_order.append(p.user_id)
                        break
            await self._edit_ephemeral_result(interaction, t("minigames.bigtwo.you_passed"))
            await self.cog.update_table_message(interaction.channel, self.game)
            self.stop()

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(content=t("minigames.msg.choice_timeout"), view=self)
            except (discord.NotFound, discord.HTTPException):
                pass


# -----------------------------
# Dice / Coinflip / Scratchcard / Slots / HighLow / Blackjack Views
# -----------------------------


class DiceChoiceView(i18n.I18nView):
    def __init__(self, cog: "MiniGamesCog", user_id: int, guild_id: int, bet: float):
        super().__init__(timeout=60)
        self.cog = cog
        self.user_id = user_id
        self.guild_id = guild_id
        self.bet = bet
        self.message = None
        self.resolved = False
        self.lock = asyncio.Lock()

        for guess, face in enumerate(("⚀", "⚁", "⚂", "⚃", "⚄", "⚅"), start=1):
            button = discord.ui.Button(
                label=f"{face} {guess}",
                style=discord.ButtonStyle.primary,
                row=0 if guess <= 3 else 1,
            )

            async def callback(interaction: discord.Interaction, value: int = guess):
                await self.cog.play_dice_choice(interaction, self, value)

            button.callback = callback
            self.add_item(button)

    async def on_timeout(self):
        if self.resolved:
            return
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except (discord.NotFound, discord.HTTPException):
                pass
        self.stop()


class CoinflipChoiceView(i18n.I18nView):
    def __init__(self, cog: "MiniGamesCog", user_id: int, guild_id: int, bet: float):
        super().__init__(timeout=60)
        self.cog = cog
        self.user_id = user_id
        self.guild_id = guild_id
        self.bet = bet
        self.message = None
        self.resolved = False
        self.lock = asyncio.Lock()

    @discord.ui.button(label=i18n.K("minigames.coinflip.heads"), emoji="🪙", style=discord.ButtonStyle.primary)
    async def heads_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.play_coinflip_choice(interaction, self, "heads")

    @discord.ui.button(label=i18n.K("minigames.coinflip.tails"), emoji="🌙", style=discord.ButtonStyle.primary)
    async def tails_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.play_coinflip_choice(interaction, self, "tails")

    async def on_timeout(self):
        if self.resolved:
            return
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except (discord.NotFound, discord.HTTPException):
                pass
        self.stop()


class BetAgainView(i18n.I18nView):
    def __init__(self, cog: "MiniGamesCog", game_type: str, user_id: int, guild_id: int, bet: float):
        super().__init__(timeout=60)
        self.cog = cog
        self.game_type = game_type
        self.user_id = user_id
        self.guild_id = guild_id
        self.bet = bet
        self.message = None

    @discord.ui.button(label=i18n.K("minigames.btn.bet_again"), emoji="🔁", style=discord.ButtonStyle.success)
    async def again_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message(t("minigames.err.not_your_game"), ephemeral=True)
        if self.game_type == "dice":
            await self.cog.show_dice_choices(interaction, self.guild_id, self.bet, edit=True)
        else:
            await self.cog.show_coinflip_choices(interaction, self.guild_id, self.bet, edit=True)
        self.stop()

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except (discord.NotFound, discord.HTTPException):
                pass
        self.stop()


class ScratchcardView(i18n.I18nView):
    def __init__(self, cog: "MiniGamesCog", game: ScratchcardGame):
        super().__init__(timeout=90)
        self.cog = cog
        self.game = game
        self.message = None

    @discord.ui.button(label=i18n.K("minigames.btn.scratch"), style=discord.ButtonStyle.primary)
    async def reveal_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.settle_scratchcard(interaction, self.game, self)

    async def on_timeout(self):
        if self.game.active_view is not self:
            return
        await self.cog.scratchcard_timeout(self.game, self)
        self.stop()


class SlotsAgainView(i18n.I18nView):
    """拉霸結果附「再轉一次」按鈕"""

    def __init__(self, cog: "MiniGamesCog", user_id: int, guild_id: int, bet: float):
        super().__init__(timeout=60)
        self.cog = cog
        self.user_id = user_id
        self.guild_id = guild_id
        self.bet = bet
        self.message = None

    @discord.ui.button(label=i18n.K("minigames.btn.spin_again"), style=discord.ButtonStyle.primary)
    async def again_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message(t("minigames.err.not_your_game"), ephemeral=True)
        button.disabled = True
        await self.cog.do_slots_spin(interaction, self.guild_id, self.bet, edit=True)
        self.stop()

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except (discord.NotFound, discord.HTTPException):
                pass


class HighLowView(i18n.I18nView):
    def __init__(self, cog: "MiniGamesCog", game: HighLowGame):
        super().__init__(timeout=120)
        self.cog = cog
        self.game = game
        self.message = None
        p_high, p_low = hl_probs(game.current_rank)
        self.high_btn.disabled = p_high <= 0
        self.low_btn.disabled = p_low <= 0
        self.cashout_btn.disabled = game.streak < 1

    @discord.ui.button(label=i18n.K("minigames.btn.higher"), style=discord.ButtonStyle.primary)
    async def high_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.highlow_guess(interaction, self.game, "high", self)

    @discord.ui.button(label=i18n.K("minigames.btn.lower"), style=discord.ButtonStyle.primary)
    async def low_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.highlow_guess(interaction, self.game, "low", self)

    @discord.ui.button(label=i18n.K("minigames.btn.cashout"), style=discord.ButtonStyle.success)
    async def cashout_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.highlow_cashout(interaction, self.game, self)

    async def on_timeout(self):
        if self.game.active_view is not self:
            return
        self.game.active_view = None
        await self.cog.highlow_timeout(self.game)
        self.stop()


class BlackjackView(i18n.I18nView):
    def __init__(self, cog: "MiniGamesCog", game: BlackjackGame):
        super().__init__(timeout=120)
        self.cog = cog
        self.game = game
        self.message = None
        # Double 僅首兩張可用
        self.double_btn.disabled = len(game.player_hand) != 2

    @discord.ui.button(label=i18n.K("minigames.btn.hit"), style=discord.ButtonStyle.primary)
    async def hit_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.bj_hit(interaction, self.game, self)

    @discord.ui.button(label=i18n.K("minigames.btn.stand"), style=discord.ButtonStyle.success)
    async def stand_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.bj_stand(interaction, self.game, self)

    @discord.ui.button(label=i18n.K("minigames.btn.double"), style=discord.ButtonStyle.danger)
    async def double_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.bj_double(interaction, self.game, self)

    async def on_timeout(self):
        if self.game.active_view is not self:
            return
        self.game.active_view = None
        await self.cog.bj_timeout(self.game)
        self.stop()


# -----------------------------
# Cog
# -----------------------------

@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
@app_commands.allowed_installs(guilds=True, users=True)
class MiniGamesCog(
    commands.GroupCog,
    group_name=app_commands.locale_str(
        "games", i18n_key="cmd.minigames.minigamescog.root.name"
    ),
    group_description=app_commands.locale_str(
        "Minigames", i18n_key="cmd.minigames.minigamescog.root.desc"
    ),
):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.games: Dict[int, Game] = {}
        self.tower_games: Dict[Tuple[int, int], TowerGame] = {}  # (channel_id, user_id) -> TowerGame
        self.highlow_games: Dict[Tuple[int, int], HighLowGame] = {}
        self.blackjack_games: Dict[Tuple[int, int], BlackjackGame] = {}
        self.scratchcard_games: Dict[Tuple[int, int], ScratchcardGame] = {}
        self.slots_spinning: set = set()  # (channel_id, user_id) 轉動中防連點
        self.lottery_locks: Dict[int, asyncio.Lock] = {}
        self._unstored_credits: dict[str, tuple] = {}

    async def cog_load(self):
        # 模組由 asyncio.run(add_cog) 載入；只有 bot 已在正式 loop ready 時才在這裡啟動。
        if self.bot.is_ready() and not self.lottery_draw_task.is_running():
            self.lottery_draw_task.start()

    async def cog_unload(self):
        if self.lottery_draw_task.is_running():
            self.lottery_draw_task.cancel()

    @commands.Cog.listener()
    async def on_ready(self):
        if not self.lottery_draw_task.is_running():
            self.lottery_draw_task.start()

    def _audit_credit(self, receipt: dict | None) -> None:
        """Only a new credit has a receipt; audit failures must never replay money."""
        if receipt is None:
            return
        guild_id, event = receipt["guild_id"], receipt["event"]
        for uid, (amount, before, after) in receipt["balances"].items():
            try:
                if event == "lottery_payout":
                    round_id = receipt["credit_id"].split(":", 3)[2]
                    asyncio.create_task(self._notify_lottery_winner(guild_id, uid, receipt["number"], amount, round_id))
                queue_economy_audit_log(
                    event, guild_id=guild_id, target=self._resolve_audit_user(guild_id, uid),
                    currency=receipt["currency"], amount=amount, balance_before=before,
                    balance_after=after, detail=receipt["detail"],
                    color=0x95A5A6 if event.endswith("_refund") else 0xF1C40F,
                )
            except Exception as exc:
                log(f"Game credit notification failed: {type(exc).__name__}", module_name="MiniGames", level=logging.WARNING)

    async def _issue_credit(self, credit_id: str, guild_id: int, event: str, amounts: dict, label: str, detail: str) -> bool:
        args = (guild_id, event, amounts, label, detail)
        # Preserve intent even when cancelled while waiting for the database.
        self._unstored_credits.setdefault(credit_id, args)
        try:
            await asyncio.to_thread(default_casino_service.queue_credit, credit_id, *args, _raw_currency_name(guild_id))
            self._unstored_credits.pop(credit_id, None)
        except Exception as exc:
            log(f"Unable to persist {credit_id}; retrying: {type(exc).__name__}", module_name="MiniGames", level=logging.ERROR)
            return False
        return await self._pay_credit(credit_id)

    async def _pay_credit(self, credit_id: str) -> bool:
        try:
            receipt = await asyncio.to_thread(default_casino_service.pay_credit, credit_id)
        except Exception as exc:
            log(f"Payment pending for {credit_id}: {type(exc).__name__}", module_name="MiniGames", level=logging.WARNING)
            return False
        self._audit_credit(receipt)
        return True

    async def _pay_pending(self, credit_ids: list[str]) -> None:
        for credit_id in credit_ids:
            # One capped wallet or failed write must not block any other winner.
            await self._pay_credit(credit_id)

    @asynccontextmanager
    async def _opening_round(self, registry, game, kind):
        """Compensate only a failed first send, never a later original_response() fetch."""
        key = (game.channel_id, game.user_id)
        registry[key] = game
        try:
            yield
        except (Exception, asyncio.CancelledError):
            if registry.get(key) is game:
                registry.pop(key)
                await self._issue_credit(
                    f"{kind}:{uuid.uuid4().hex}", game.guild_id, f"{kind}_refund",
                    {game.user_id: game.bet}, "開局失敗退還",  # i18n: skip (stored tx data)
                    f"{kind} opening message failed; refunded original stake.",
                )
            raise

    @staticmethod
    async def _bind_opening(interaction, game, view):
        game.active_view = view
        try:
            message = await interaction.original_response()
        except Exception:
            # The view is already registered. Its callbacks and timeout remain valid.
            message = getattr(interaction, "message", None)
        if game.active_view is not view or message is None:
            return
        if isinstance(game, Game):
            game.lobby_message_id = message.id
            game.lobby_message = message
        else:
            game.message = message
            if isinstance(game, TowerGame):
                game.message_id = message.id
        if view is not None:
            view.message = message

    async def _edit_game_message(
        self,
        game: Game,
        message: discord.Message,
        *,
        content: Any = discord.utils.MISSING,
        embed: Any = discord.utils.MISSING,
        view: Optional[discord.ui.View],
    ) -> None:
        old_view = game.active_view
        edit_kwargs: Dict[str, Any] = {"view": view}
        if content is not discord.utils.MISSING:
            edit_kwargs["content"] = content
        if embed is not discord.utils.MISSING:
            edit_kwargs["embed"] = embed
        # 停舊 view 必須早於 message.edit 註冊新 view，理由同 tower_pick_tile 的註解。
        if old_view is not None and old_view is not view:
            old_view.stop()
        await message.edit(**edit_kwargs)
        game.lobby_message = message
        game.lobby_message_id = message.id
        game.active_view = view
        if view is not None and hasattr(view, "message"):
            view.message = message

    def _resolve_audit_user(self, guild_id: int, user_id: int):
        if guild_id != GLOBAL_GUILD_ID:
            guild = self.bot.get_guild(guild_id)
            if guild is not None:
                member = guild.get_member(user_id)
                if member is not None:
                    return member
        return self.bot.get_user(user_id)

    def _log_economy_history(self, guild_id: int, user_id: int, tx_type: str, amount: float, detail: str = "") -> str:
        currency = _raw_currency_name(guild_id)  # i18n: skip (stored tx data)
        log_transaction(guild_id, user_id, tx_type, amount, currency, detail)
        return currency

    def _charge_bet(
        self,
        interaction: discord.Interaction,
        guild_id: int,
        bet: float,
        tx_label: str,
        audit_event: str,
        detail: str,
    ) -> bool:
        """扣注 + 記錄。回傳是否成功（餘額不足回 False）。"""
        currency = _raw_currency_name(guild_id)  # 營運稽核頻道用原文
        success, balance_before, balance_after = mutate_balance_atomic(
            guild_id,
            interaction.user.id,
            -bet,
        )
        if not success:
            return False
        # The debit is committed. A failed audit must not abort opening or skip compensation.
        try:
            self._log_economy_history(guild_id, interaction.user.id, tx_label, -bet, detail)
            queue_economy_audit_log(
                audit_event,
                guild_id=guild_id,
                actor=interaction.user,
                interaction=interaction,
                currency=currency,
                amount=bet,
                balance_before=balance_before,
                balance_after=balance_after,
                detail=detail,
                color=0xE67E22,
            )
            if guild_id != GLOBAL_GUILD_ID:
                record_transaction(guild_id)
        except Exception as exc:
            log(f"Bet audit failed for {audit_event}: {type(exc).__name__}", module_name="MiniGames", level=logging.WARNING)
        return True

    def _pay_out(
        self,
        guild_id: int,
        user_id: int,
        amount: float,
        tx_label: str,
        audit_event: str,
        detail: str,
        interaction: Optional[discord.Interaction] = None,
        color: int = 0x2ECC71,
    ):
        """發放獎金 + 記錄。"""
        if amount <= 0:
            return
        currency = _raw_currency_name(guild_id)  # 營運稽核頻道用原文
        _, balance_before, balance_after = mutate_balance_atomic(guild_id, user_id, amount)
        self._log_economy_history(guild_id, user_id, tx_label, amount, detail)
        queue_economy_audit_log(
            audit_event,
            guild_id=guild_id,
            actor=interaction.user if interaction else self._resolve_audit_user(guild_id, user_id),
            interaction=interaction,
            currency=currency,
            amount=amount,
            balance_before=balance_before,
            balance_after=balance_after,
            detail=detail,
            color=color,
        )
        if guild_id != GLOBAL_GUILD_ID:
            record_transaction(guild_id)

    @staticmethod
    def _validate_bet(bet: int) -> Optional[str]:
        if bet < BET_MIN or bet > BET_MAX:
            return t("minigames.err.bet_range", min=BET_MIN, max=BET_MAX)
        return None

    @staticmethod
    def _roulette_result_label(number: int) -> str:
        color = roulette_color(number)
        if color == "green":
            return f"🟢 **{number}**"
        if color == "red":
            return f"🔴 **{number}**"
        return f"⚫ **{number}**"

    def _lottery_lock(self, guild_id: int) -> asyncio.Lock:
        lock = self.lottery_locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self.lottery_locks[guild_id] = lock
        return lock

    @staticmethod
    def _load_lottery_state(guild_id: int) -> Dict[str, Any]:
        if guild_id == GLOBAL_GUILD_ID:
            return default_casino_service.get_lottery_state(guild_id)
        return normalize_lottery_state(get_server_config(guild_id, LOTTERY_CONFIG_KEY, {}))

    @staticmethod
    def _save_lottery_state(guild_id: int, state: Dict[str, Any]) -> bool:
        if guild_id == GLOBAL_GUILD_ID:
            return default_casino_service.save_lottery_state(guild_id, state)
        return set_server_config(guild_id, LOTTERY_CONFIG_KEY, state)

    def _lottery_status_embed(self, guild_id: int, state: Dict[str, Any]) -> discord.Embed:
        currency = get_currency_name(guild_id)
        jackpot = float(state.get("jackpot", 0.0) or 0.0)
        tickets = state.get("tickets", {}) or {}
        unique_users = {
            user_id
            for entries in tickets.values()
            if isinstance(entries, dict)
            for user_id in entries
        }
        current_stake = sum(
            float(stake)
            for entries in tickets.values()
            if isinstance(entries, dict)
            for stake in entries.values()
        )

        pending = state.get("pending_settlement")
        draw_at = parse_lottery_draw_at(state.get("draw_at"))
        if pending:
            timing = t("minigames.lottery.timing.settling")
        elif draw_at is not None:
            timing = t("minigames.lottery.timing.scheduled", at=i18n.fmt_ts(draw_at, "F"), rel=i18n.fmt_ts(draw_at, "R"))
        elif jackpot > 0:
            timing = t("minigames.lottery.timing.waiting")
        else:
            timing = t("minigames.lottery.timing.not_started")

        embed = discord.Embed(
            title=t("minigames.lottery.title"),
            description=(
                t("minigames.lottery.status_desc",
                  jackpot=i18n.fmt_num(jackpot, decimals=2), currency=currency,
                  stake=i18n.fmt_num(current_stake, decimals=2),
                  players=len(unique_users), timing=timing)
            ),
            color=discord.Color.gold(),
        )
        last_result = state.get("last_result")
        if isinstance(last_result, dict):
            number = str(last_result.get("number", "??")).zfill(2)
            winner_count = int(last_result.get("winner_count", 0) or 0)
            draw_jackpot = float(last_result.get("jackpot", 0.0) or 0.0)
            payout_total = float(last_result.get("payout_total", 0.0) or 0.0)
            if winner_count:
                result_line = (
                    t("minigames.lottery.result_hit", number=number,
                      winners=winner_count,
                      total=i18n.fmt_num(payout_total, decimals=2), currency=currency)
                )
            else:
                result_line = (
                    t("minigames.lottery.result_rollover", number=number,
                      jackpot=i18n.fmt_num(draw_jackpot, decimals=2), currency=currency)
                )
            drawn_at = parse_lottery_draw_at(last_result.get("drawn_at"))
            if drawn_at is not None:
                result_line += "\n" + t("minigames.lottery.drawn_at", at=i18n.fmt_ts(drawn_at, "f"))
            embed.add_field(name=t("minigames.lottery.field.last_result"), value=result_line, inline=False)
        embed.set_footer(text=t("minigames.lottery.status_footer"))
        return embed

    async def _notify_lottery_winner(
        self,
        guild_id: int,
        user_id: int,
        number: str,
        payout: float,
        round_id: str,
    ) -> None:
        try:
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            async with i18n.guild_scope(guild_id, user_id=user_id):
                embed = discord.Embed(
                    title=t("minigames.lottery.win_title"),
                    description=t("minigames.lottery.win_desc", number=number,
                                  payout=i18n.fmt_num(payout, decimals=2), currency=get_currency_name(guild_id),
                                  balance=i18n.fmt_num(get_balance(guild_id, user_id), decimals=2)),
                    color=discord.Color.gold(),
                )
                embed.set_footer(text=t("minigames.lottery.round_footer", round_id=round_id))
            await user.send(embed=embed)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException, AttributeError) as exc:
            log(
                f"Failed to DM lottery winner {user_id} for round {round_id}: {exc}",
                module_name="MiniGames",
                level=logging.WARNING,
            )

    async def _resume_lottery_settlement_locked(self, guild_id: int) -> None:
        ids = await asyncio.to_thread(
            default_casino_service.queue_lottery_credits, guild_id, _raw_currency_name(guild_id),
        )
        await self._pay_pending(ids)

    async def _settle_lottery_scope(self, guild_id: int) -> None:
        async with self._lottery_lock(guild_id):
            if guild_id == GLOBAL_GUILD_ID:
                state, prepared = default_casino_service.prepare_lottery_settlement(
                    guild_id,
                    secrets.randbelow(100),
                )
                if state.get("pending_settlement"):
                    await self._resume_lottery_settlement_locked(guild_id)
                elif prepared:
                    last_result = state.get("last_result") or {}
                    log(
                        f"Lottery round {last_result.get('round_id')} in scope {guild_id} "
                        f"drew {last_result.get('number')}; no winners, jackpot rolled over.",
                        module_name="MiniGames",
                        level=logging.INFO,
                    )
                return

            state = self._load_lottery_state(guild_id)
            if state.get("pending_settlement"):
                await self._resume_lottery_settlement_locked(guild_id)
                return

            draw_at = parse_lottery_draw_at(state.get("draw_at"))
            if draw_at is None or draw_at > datetime.now(timezone.utc):
                return

            tickets = state.get("tickets", {}) or {}
            round_id = str(state.get("round_id") or uuid.uuid4().hex)
            jackpot = round(float(state.get("jackpot", 0.0) or 0.0), 2)
            drawn_at = datetime.now(timezone.utc)
            winning_number = secrets.randbelow(100)
            number_key = f"{winning_number:02d}"
            winning_entries = tickets.get(number_key, {}) if isinstance(tickets, dict) else {}
            winning_stakes = {
                int(user_id): float(stake)
                for user_id, stake in winning_entries.items()
                if float(stake) > 0
            }

            if not winning_stakes:
                state.update({
                    "draw_at": None,
                    "round_id": None,
                    "tickets": {},
                    "last_result": {
                        "round_id": round_id,
                        "number": number_key,
                        "jackpot": jackpot,
                        "payout_total": 0.0,
                        "winner_count": 0,
                        "rolled_over": True,
                        "drawn_at": drawn_at.isoformat(),
                    },
                })
                if self._save_lottery_state(guild_id, state):
                    log(
                        f"Lottery round {round_id} in scope {guild_id} drew {number_key}; no winners, jackpot rolled over.",
                        module_name="MiniGames",
                        level=logging.INFO,
                    )
                return

            payouts = allocate_lottery_payouts(jackpot, winning_stakes)
            payout_total = round(sum(payouts.values()), 2)
            pending = {
                "round_id": round_id,
                "number": number_key,
                "payouts": {str(user_id): payout for user_id, payout in payouts.items()},
                "paid_user_ids": [],
                "last_result": {
                    "round_id": round_id,
                    "number": number_key,
                    "jackpot": jackpot,
                    "payout_total": payout_total,
                    "house_cut": round(jackpot - payout_total, 2),
                    "winner_count": len(payouts),
                    "rolled_over": False,
                    "drawn_at": drawn_at.isoformat(),
                },
            }
            state.update({
                "jackpot": 0.0,
                "draw_at": None,
                "round_id": None,
                "tickets": {},
                "pending_settlement": pending,
            })
            if not self._save_lottery_state(guild_id, state):
                log(
                    f"Failed to persist lottery settlement in scope {guild_id}, round {round_id}.",
                    module_name="MiniGames",
                    level=logging.ERROR,
                )
                return
            await self._resume_lottery_settlement_locked(guild_id)

    @tasks.loop(minutes=1)
    async def lottery_draw_task(self):
        for credit_id, args in list(self._unstored_credits.items()):
            await self._issue_credit(credit_id, *args)
        try:
            await self._pay_pending(await asyncio.to_thread(default_casino_service.pending_credit_ids))
        except Exception as exc:
            log(f"Failed to scan game credits: {type(exc).__name__}", module_name="MiniGames", level=logging.ERROR)
        try:
            states = get_all_server_config_key(LOTTERY_CONFIG_KEY) or {}
        except Exception as exc:
            log(
                f"Failed to load lottery states: {exc}",
                module_name="MiniGames",
                level=logging.ERROR,
            )
            return
        now = datetime.now(timezone.utc)
        for raw_guild_id, raw_state in states.items():
            try:
                guild_id = int(raw_guild_id)
            except (TypeError, ValueError):
                continue
            state = normalize_lottery_state(raw_state)
            draw_at = parse_lottery_draw_at(state.get("draw_at"))
            if state.get("pending_settlement") or (draw_at is not None and draw_at <= now):
                try:
                    await self._settle_lottery_scope(guild_id)
                except Exception as exc:
                    log(
                        f"Lottery draw failed in scope {guild_id}: {exc}",
                        module_name="MiniGames",
                        level=logging.ERROR,
                    )

    @lottery_draw_task.before_loop
    async def before_lottery_draw_task(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name=app_commands.locale_str("roulette", i18n_key="cmd.minigames.minigamescog.roulette.name"), description=app_commands.locale_str("Roulette: pick a bet type and place your bet", i18n_key="cmd.minigames.minigamescog.roulette.desc"))
    @app_commands.describe(
        bet=app_commands.locale_str("Bet amount (50-2000)", i18n_key="cmd.minigames.minigamescog.roulette.param.bet"),
        bet_type=app_commands.locale_str("Bet type", i18n_key="cmd.minigames.minigamescog.roulette.param.bet_type"),
        number=app_commands.locale_str("Pick 0-36 for single-number bets", i18n_key="cmd.minigames.minigamescog.roulette.param.number"),
        use_global=app_commands.locale_str("Use global currency (defaults to the server setting)", i18n_key="cmd.minigames.minigamescog.roulette.param.use_global"),
    )
    @app_commands.choices(bet_type=[
        app_commands.Choice(name=app_commands.locale_str("Red", i18n_key="cmd.minigames.minigamescog.roulette.choice.red"), value="red"),
        app_commands.Choice(name=app_commands.locale_str("Black", i18n_key="cmd.minigames.minigamescog.roulette.choice.black"), value="black"),
        app_commands.Choice(name=app_commands.locale_str("Odd", i18n_key="cmd.minigames.minigamescog.roulette.choice.odd"), value="odd"),
        app_commands.Choice(name=app_commands.locale_str("Even", i18n_key="cmd.minigames.minigamescog.roulette.choice.even"), value="even"),
        app_commands.Choice(name=app_commands.locale_str("Low (1-18)", i18n_key="cmd.minigames.minigamescog.roulette.choice.low"), value="low"),
        app_commands.Choice(name=app_commands.locale_str("High (19-36)", i18n_key="cmd.minigames.minigamescog.roulette.choice.high"), value="high"),
        app_commands.Choice(name=app_commands.locale_str("Single number", i18n_key="cmd.minigames.minigamescog.roulette.choice.number"), value="number"),
    ])
    async def roulette(
        self,
        interaction: discord.Interaction,
        bet: int,
        bet_type: app_commands.Choice[str],
        number: Optional[app_commands.Range[int, 0, 36]] = None,
        use_global: bool = False,
    ):
        err = self._validate_bet(bet)
        if err:
            return await interaction.response.send_message(err, ephemeral=True)
        if bet_type.value == "number" and number is None:
            return await interaction.response.send_message(t("minigames.roulette.err.number_required"), ephemeral=True)
        if bet_type.value != "number" and number is not None:
            return await interaction.response.send_message(t("minigames.roulette.err.number_not_allowed"), ephemeral=True)

        guild_id = resolve_game_guild_id(interaction, use_global)
        currency = get_currency_name(guild_id)
        if not self._charge_bet(
            interaction,
            guild_id,
            float(bet),
            "輪盤下注",  # i18n: skip (stored tx data)
            "roulette_bet",
            f"輪盤 {roulette_bet_label(bet_type.value)} 下注 {bet:,.0f} {currency}",  # i18n: skip (stored tx data)
        ):
            balance = get_balance(guild_id, interaction.user.id)
            return await interaction.response.send_message(
                t("minigames.err.insufficient", balance=i18n.fmt_num(balance, decimals=0),
                  currency=currency, needed=i18n.fmt_num(bet, decimals=0)),
                ephemeral=True,
            )

        roulette_result = play_roulette(
            bet_type.value,
            int(number) if number is not None else None,
        )
        result = int(roulette_result["result"])
        won = bool(roulette_result["won"])
        multiplier = float(roulette_result["multiplier"])
        payout = round(bet * multiplier, 2) if won else 0.0
        selection = (t("minigames.roulette.selection_number", number=int(number))
                     if bet_type.value == "number" else roulette_bet_label(bet_type.value))
        if payout:
            self._pay_out(
                guild_id,
                interaction.user.id,
                payout,
                "輪盤派彩",  # i18n: skip (stored tx data)
                "roulette_payout",
                f"投注 {selection}，開出 {result}，倍率 x{multiplier:.0f}",  # i18n: skip (stored tx data)
                interaction=interaction,
            )

        spinning = discord.Embed(
            title=t("minigames.roulette.title"),
            description=t("minigames.roulette.spinning"),
            color=discord.Color.blurple(),
        )
        spinning.set_footer(text=t("minigames.roulette.footer", selection=selection,
                                   bet=i18n.fmt_num(bet, decimals=0), currency=currency))
        await interaction.response.send_message(embed=spinning)
        message = await interaction.original_response()
        await asyncio.sleep(1.5)

        profit = payout - bet
        if won:
            result_text = (
                t("minigames.roulette.won", result=self._roulette_result_label(result),
                  payout=i18n.fmt_num(payout, decimals=2), currency=currency,
                  profit=i18n.fmt_num(profit, decimals=2))
            )
            color = discord.Color.green()
        else:
            result_text = (
                t("minigames.roulette.lost", result=self._roulette_result_label(result),
                  bet=i18n.fmt_num(bet, decimals=0), currency=currency)
            )
            color = discord.Color.red()
        result_text += "\n" + t("minigames.line.new_balance",
                                 balance=i18n.fmt_num(get_balance(guild_id, interaction.user.id), decimals=2),
                                 currency=currency)
        embed = discord.Embed(title=t("minigames.roulette.title"), description=result_text, color=color)
        embed.set_footer(text=t("minigames.roulette.footer", selection=selection,
                                bet=i18n.fmt_num(bet, decimals=0), currency=currency))
        try:
            await message.edit(embed=embed)
        except (discord.NotFound, discord.HTTPException):
            pass

    @app_commands.command(name=app_commands.locale_str("dice", i18n_key="cmd.minigames.minigamescog.dice.name"), description=app_commands.locale_str("Dice game: guess the roll from 1-6", i18n_key="cmd.minigames.minigamescog.dice.desc"))
    @app_commands.describe(bet=app_commands.locale_str("Bet amount (50-2000)", i18n_key="cmd.minigames.minigamescog.dice.param.bet"))
    async def dice(self, interaction: discord.Interaction, bet: int):
        err = self._validate_bet(bet)
        if err:
            return await interaction.response.send_message(err, ephemeral=True)
        guild_id = resolve_game_guild_id(interaction)
        await self.show_dice_choices(interaction, guild_id, float(bet), edit=False)

    async def show_dice_choices(
        self,
        interaction: discord.Interaction,
        guild_id: int,
        bet: float,
        edit: bool,
    ):
        currency = get_currency_name(guild_id)
        embed = discord.Embed(
            title=t("minigames.dice.title"),
            description=t("minigames.dice.pick_prompt"),
            color=discord.Color.blurple(),
        )
        embed.set_footer(text=t("minigames.dice.pick_footer",
                                bet=i18n.fmt_num(bet, decimals=0), currency=currency))
        view = DiceChoiceView(self, interaction.user.id, guild_id, bet)
        if edit:
            await interaction.response.edit_message(embed=embed, view=view)
        else:
            await interaction.response.send_message(embed=embed, view=view)
        view.message = await interaction.original_response()

    async def play_dice_choice(
        self,
        interaction: discord.Interaction,
        view: DiceChoiceView,
        guess: int,
    ):
        if interaction.user.id != view.user_id:
            return await interaction.response.send_message(t("minigames.err.not_your_game"), ephemeral=True)
        async with view.lock:
            if view.resolved:
                return await interaction.response.send_message(t("minigames.err.round_settled"), ephemeral=True)
            currency = get_currency_name(view.guild_id)
            if not self._charge_bet(
                interaction,
                view.guild_id,
                view.bet,
                "骰子下注",  # i18n: skip (stored tx data)
                "dice_bet",
                f"猜 {guess}，下注 {view.bet:,.0f} {currency}",  # i18n: skip (stored tx data)
            ):
                balance = get_balance(view.guild_id, interaction.user.id)
                return await interaction.response.send_message(
                    t("minigames.err.insufficient", balance=i18n.fmt_num(balance, decimals=0),
                      currency=currency, needed=i18n.fmt_num(view.bet, decimals=0)),
                    ephemeral=True,
                )

            dice_result = play_dice(guess)
            result = int(dice_result["result"])
            won = bool(dice_result["won"])
            payout = round(view.bet * float(dice_result["multiplier"]), 2) if won else 0.0
            if payout:
                self._pay_out(
                    view.guild_id,
                    interaction.user.id,
                    payout,
                    "骰子派彩",  # i18n: skip (stored tx data)
                    "dice_payout",
                    f"猜中點數 {result}，倍率 x5.70",  # i18n: skip (stored tx data)
                    interaction=interaction,
                )
            view.resolved = True
            view.stop()

        await interaction.response.edit_message(
            embed=discord.Embed(title=t("minigames.dice.title"),
                                description=t("minigames.dice.rolling"),
                                color=discord.Color.blurple()),
            view=None,
        )
        message = await interaction.original_response()

        await asyncio.sleep(1.0)
        if won:
            text = (
                t("minigames.dice.won", guess=guess, result=result,
                  payout=i18n.fmt_num(payout, decimals=2), currency=currency,
                  profit=i18n.fmt_num(payout - view.bet, decimals=2))
            )
            color = discord.Color.green()
        else:
            text = (
                t("minigames.dice.lost", guess=guess, result=result,
                  bet=i18n.fmt_num(view.bet, decimals=0), currency=currency)
            )
            color = discord.Color.red()
        text += "\n" + t("minigames.line.new_balance",
                         balance=i18n.fmt_num(get_balance(view.guild_id, interaction.user.id), decimals=2),
                         currency=currency)
        embed = discord.Embed(title=t("minigames.dice.title"), description=text, color=color)
        embed.set_footer(text=t("minigames.dice.result_footer",
                                bet=i18n.fmt_num(view.bet, decimals=0), currency=currency))
        again_view = BetAgainView(self, "dice", interaction.user.id, view.guild_id, view.bet)
        try:
            await message.edit(embed=embed, view=again_view)
            again_view.message = message
        except (discord.NotFound, discord.HTTPException):
            pass

    @app_commands.command(name=app_commands.locale_str("coinflip", i18n_key="cmd.minigames.minigamescog.coinflip.name"), description=app_commands.locale_str("Coin flip: call heads or tails", i18n_key="cmd.minigames.minigamescog.coinflip.desc"))
    @app_commands.describe(bet=app_commands.locale_str("Bet amount (50-2000)", i18n_key="cmd.minigames.minigamescog.coinflip.param.bet"))
    async def coinflip(self, interaction: discord.Interaction, bet: int):
        err = self._validate_bet(bet)
        if err:
            return await interaction.response.send_message(err, ephemeral=True)
        guild_id = resolve_game_guild_id(interaction)
        await self.show_coinflip_choices(interaction, guild_id, float(bet), edit=False)

    async def show_coinflip_choices(
        self,
        interaction: discord.Interaction,
        guild_id: int,
        bet: float,
        edit: bool,
    ):
        currency = get_currency_name(guild_id)
        embed = discord.Embed(
            title=t("minigames.coinflip.title"),
            description=t("minigames.coinflip.pick_prompt"),
            color=discord.Color.blurple(),
        )
        embed.set_footer(text=t("minigames.coinflip.pick_footer",
                                bet=i18n.fmt_num(bet, decimals=0), currency=currency))
        view = CoinflipChoiceView(self, interaction.user.id, guild_id, bet)
        if edit:
            await interaction.response.edit_message(embed=embed, view=view)
        else:
            await interaction.response.send_message(embed=embed, view=view)
        view.message = await interaction.original_response()

    async def play_coinflip_choice(
        self,
        interaction: discord.Interaction,
        view: CoinflipChoiceView,
        side: str,
    ):
        if interaction.user.id != view.user_id:
            return await interaction.response.send_message(t("minigames.err.not_your_game"), ephemeral=True)
        side_label = t("minigames.coinflip.heads" if side == "heads" else "minigames.coinflip.tails")
        async with view.lock:
            if view.resolved:
                return await interaction.response.send_message(t("minigames.err.round_settled"), ephemeral=True)
            currency = get_currency_name(view.guild_id)
            if not self._charge_bet(
                interaction,
                view.guild_id,
                view.bet,
                "擲硬幣下注",  # i18n: skip (stored tx data)
                "coinflip_bet",
                f"選擇 {side_label}，下注 {view.bet:,.0f} {currency}",  # i18n: skip (stored tx data)
            ):
                balance = get_balance(view.guild_id, interaction.user.id)
                return await interaction.response.send_message(
                    t("minigames.err.insufficient", balance=i18n.fmt_num(balance, decimals=0),
                      currency=currency, needed=i18n.fmt_num(view.bet, decimals=0)),
                    ephemeral=True,
                )

            coin_result = play_coinflip(side)
            result = str(coin_result["result"])
            won = bool(coin_result["won"])
            payout = round(view.bet * float(coin_result["multiplier"]), 2) if won else 0.0
            result_label = t("minigames.coinflip.heads" if result == "heads" else "minigames.coinflip.tails")
            if payout:
                self._pay_out(
                    view.guild_id,
                    interaction.user.id,
                    payout,
                    "擲硬幣派彩",  # i18n: skip (stored tx data)
                    "coinflip_payout",
                    f"選擇 {side_label}，開出 {result_label}，倍率 x1.90",  # i18n: skip (stored tx data)
                    interaction=interaction,
                )
            view.resolved = True
            view.stop()

        await interaction.response.edit_message(
            embed=discord.Embed(title=t("minigames.coinflip.title"),
                                description=t("minigames.coinflip.flipping"),
                                color=discord.Color.blurple()),
            view=None,
        )
        message = await interaction.original_response()

        await asyncio.sleep(1.0)
        if won:
            text = (
                t("minigames.coinflip.won", side=side_label, result=result_label,
                  payout=i18n.fmt_num(payout, decimals=2), currency=currency,
                  profit=i18n.fmt_num(payout - view.bet, decimals=2))
            )
            color = discord.Color.green()
        else:
            text = (
                t("minigames.coinflip.lost", side=side_label, result=result_label,
                  bet=i18n.fmt_num(view.bet, decimals=0), currency=currency)
            )
            color = discord.Color.red()
        text += "\n" + t("minigames.line.new_balance",
                         balance=i18n.fmt_num(get_balance(view.guild_id, interaction.user.id), decimals=2),
                         currency=currency)
        embed = discord.Embed(title=t("minigames.coinflip.title"), description=text, color=color)
        embed.set_footer(text=t("minigames.coinflip.result_footer",
                                bet=i18n.fmt_num(view.bet, decimals=0), currency=currency))
        again_view = BetAgainView(self, "coinflip", interaction.user.id, view.guild_id, view.bet)
        try:
            await message.edit(embed=embed, view=again_view)
            again_view.message = message
        except (discord.NotFound, discord.HTTPException):
            pass

    @app_commands.command(name=app_commands.locale_str("scratchcard", i18n_key="cmd.minigames.minigamescog.scratchcard.name"), description=app_commands.locale_str("Buy and scratch a 3x3 scratch card", i18n_key="cmd.minigames.minigamescog.scratchcard.desc"))
    @app_commands.describe(
        bet=app_commands.locale_str("Bet amount (50-2000)", i18n_key="cmd.minigames.minigamescog.scratchcard.param.bet"),
        use_global=app_commands.locale_str("Use global currency (defaults to the server setting)", i18n_key="cmd.minigames.minigamescog.scratchcard.param.use_global"),
    )
    async def scratchcard(self, interaction: discord.Interaction, bet: int, use_global: bool = False):
        err = self._validate_bet(bet)
        if err:
            return await interaction.response.send_message(err, ephemeral=True)
        key = (interaction.channel_id, interaction.user.id)
        if key in self.scratchcard_games:
            return await interaction.response.send_message(t("minigames.scratch.err.already_holding"), ephemeral=True)

        guild_id = resolve_game_guild_id(interaction, use_global)
        currency = get_currency_name(guild_id)
        scratch_result = play_scratchcard()
        game = ScratchcardGame(
            user_id=interaction.user.id,
            channel_id=interaction.channel_id,
            guild_id=guild_id,
            bet=float(bet),
            prize_key=str(scratch_result["prize_key"]),
            prize_name=str(scratch_result["prize_name"]),
            multiplier=float(scratch_result["multiplier"]),
            grid=list(scratch_result["grid"]),
        )
        if not self._charge_bet(
            interaction,
            guild_id,
            float(bet),
            "刮刮樂下注",  # i18n: skip (stored tx data)
            "scratchcard_bet",
            f"購買刮刮樂，下注 {bet:,.0f} {currency}",  # i18n: skip (stored tx data)
        ):
            balance = get_balance(guild_id, interaction.user.id)
            return await interaction.response.send_message(
                t("minigames.err.insufficient", balance=i18n.fmt_num(balance, decimals=0),
                  currency=currency, needed=i18n.fmt_num(bet, decimals=0)),
                ephemeral=True,
            )

        async with self._opening_round(self.scratchcard_games, game, "scratchcard"):
            view = ScratchcardView(self, game)
            embed = discord.Embed(
                title=t("minigames.scratch.title"),
                description=("# " + scratch_grid_text(game.grid, hidden=True) + "\n\n"
                             + t("minigames.scratch.reveal_prompt")),
                color=discord.Color.gold(),
            )
            embed.set_footer(text=t("minigames.scratch.pending_footer",
                                    bet=i18n.fmt_num(bet, decimals=0), currency=currency))
            await interaction.response.send_message(embed=embed, view=view)
        await self._bind_opening(interaction, game, view)

    def _settle_scratchcard_finances(
        self,
        game: ScratchcardGame,
        interaction: Optional[discord.Interaction] = None,
    ) -> discord.Embed:
        currency = get_currency_name(game.guild_id)
        payout = round(game.bet * game.multiplier, 2)
        if payout > 0:
            self._pay_out(
                game.guild_id,
                game.user_id,
                payout,
                "刮刮樂派彩",  # i18n: skip (stored tx data)
                "scratchcard_payout",
                f"{game.prize_name}，倍率 x{game.multiplier:.2f}，下注 {game.bet:,.0f} {currency}",  # i18n: skip (stored tx data)
                interaction=interaction,
                color=0xF1C40F if game.prize_key == "jackpot" else 0x2ECC71,
            )
        profit = payout - game.bet
        if payout > 0:
            result = (
                t("minigames.scratch.won", prize=game.prize_name,
                  multiplier=f"{game.multiplier:.2f}",
                  payout=i18n.fmt_num(payout, decimals=2), currency=currency,
                  profit=('+' if profit >= 0 else '') + i18n.fmt_num(profit, decimals=2))
            )
            color = discord.Color.gold() if game.prize_key == "jackpot" else discord.Color.green()
        else:
            result = t("minigames.scratch.lost", bet=i18n.fmt_num(game.bet, decimals=0), currency=currency)
            color = discord.Color.red()
        description = (
            f"# {scratch_grid_text(game.grid)}\n\n{result}\n"
            + t("minigames.line.new_balance",
                balance=i18n.fmt_num(get_balance(game.guild_id, game.user_id), decimals=2),
                currency=currency)
        )
        embed = discord.Embed(title=t("minigames.scratch.title"), description=description, color=color)
        embed.set_footer(text=t("minigames.footer.bet",
                                bet=i18n.fmt_num(game.bet, decimals=0), currency=currency))
        return embed

    async def settle_scratchcard(
        self,
        interaction: discord.Interaction,
        game: ScratchcardGame,
        view: ScratchcardView,
    ):
        if interaction.user.id != game.user_id:
            return await interaction.response.send_message(t("minigames.scratch.err.not_yours"), ephemeral=True)
        async with game.lock:
            key = (game.channel_id, game.user_id)
            if game.settled or self.scratchcard_games.get(key) is not game:
                return await interaction.response.send_message(t("minigames.scratch.err.settled"), ephemeral=True)
            game.settled = True
            game.active_view = None
            self.scratchcard_games.pop(key, None)
            embed = self._settle_scratchcard_finances(game, interaction)
            await interaction.response.edit_message(embed=embed, view=None)
            view.stop()

    async def scratchcard_timeout(self, game: ScratchcardGame, view: ScratchcardView):
        async with game.lock:
            key = (game.channel_id, game.user_id)
            if game.settled or self.scratchcard_games.get(key) is not game:
                return
            game.settled = True
            game.active_view = None
            self.scratchcard_games.pop(key, None)
            embed = self._settle_scratchcard_finances(game)
            embed.description += "\n\n" + t("minigames.scratch.auto_revealed")
            if game.message is not None:
                try:
                    await game.message.edit(embed=embed, view=None)
                except (discord.NotFound, discord.HTTPException):
                    pass
            view.stop()

    @app_commands.command(name=app_commands.locale_str("lottery", i18n_key="cmd.minigames.minigamescog.lottery.name"), description=app_commands.locale_str("Buy a 00-99 lottery ticket or view the current pot", i18n_key="cmd.minigames.minigamescog.lottery.desc"))
    @app_commands.describe(
        bet=app_commands.locale_str("Bet per ticket (50-2000; leave empty to check status)", i18n_key="cmd.minigames.minigamescog.lottery.param.bet"),
        number=app_commands.locale_str("Pick 00-99 (leave empty to check status)", i18n_key="cmd.minigames.minigamescog.lottery.param.number"),
        use_global=app_commands.locale_str("Use global currency (defaults to the server setting)", i18n_key="cmd.minigames.minigamescog.lottery.param.use_global"),
    )
    async def lottery(
        self,
        interaction: discord.Interaction,
        bet: Optional[int] = None,
        number: Optional[app_commands.Range[int, 0, 99]] = None,
        use_global: bool = False,
    ):
        if (bet is None) != (number is None):
            return await interaction.response.send_message(
                t("minigames.lottery.err.need_both"),
                ephemeral=True,
            )
        guild_id = resolve_game_guild_id(interaction, use_global)
        if bet is None and number is None:
            state = self._load_lottery_state(guild_id)
            return await interaction.response.send_message(embed=self._lottery_status_embed(guild_id, state))

        err = self._validate_bet(int(bet))
        if err:
            return await interaction.response.send_message(err, ephemeral=True)

        if guild_id == GLOBAL_GUILD_ID:
            try:
                purchase = default_casino_service.buy_lottery(
                    interaction.user.id,
                    {
                        "request_id": uuid.uuid4().hex,
                        "bet": int(bet),
                        "number": int(number),
                    },
                    source="Discord",
                )
            except CasinoError as exc:
                return await interaction.response.send_message(exc.message, ephemeral=True)

            lottery = purchase["lottery"]
            number_key = purchase["number"]
            draw_at = parse_lottery_draw_at(lottery.get("draw_at"))
            my_stake = float(lottery.get("my_tickets", {}).get(number_key, 0.0))
            currency = get_currency_name(guild_id)
            queue_economy_audit_log(
                "lottery_bet",
                guild_id=guild_id,
                actor=interaction.user,
                interaction=interaction,
                currency=currency,
                amount=float(bet),
                balance_before=float(purchase["balance"]) + float(bet),
                balance_after=float(purchase["balance"]),
                detail=f"購買號碼 {number_key}，投注 {int(bet):,.0f} {currency}",  # i18n: skip (stored tx data)
                color=0xE67E22,
            )
            draw_text = (
                t("minigames.lottery.draw_time", at=i18n.fmt_ts(draw_at, "F"), rel=i18n.fmt_ts(draw_at, "R"))
                if draw_at else t("minigames.lottery.not_scheduled")
            )
            embed = discord.Embed(
                title=t("minigames.lottery.bought_title"),
                description=t("minigames.lottery.bought_desc",
                              number=number_key,
                              bet=i18n.fmt_num(int(bet), decimals=0), currency=currency,
                              my_stake=i18n.fmt_num(my_stake, decimals=2),
                              jackpot=i18n.fmt_num(float(lottery["jackpot"]), decimals=2),
                              draw_at=draw_text),
                color=discord.Color.gold(),
            )
            embed.set_footer(text=t("minigames.lottery.bought_footer"))
            return await interaction.response.send_message(embed=embed)

        async with self._lottery_lock(guild_id):
            state = self._load_lottery_state(guild_id)
            draw_at = parse_lottery_draw_at(state.get("draw_at"))
            if state.get("pending_settlement") or (draw_at is not None and draw_at <= datetime.now(timezone.utc)):
                return await interaction.response.send_message(t("minigames.lottery.err.round_closing"), ephemeral=True)

            currency = get_currency_name(guild_id)
            if not self._charge_bet(
                interaction,
                guild_id,
                float(bet),
                "彩票購票",  # i18n: skip (stored tx data)
                "lottery_bet",
                f"購買號碼 {int(number):02d}，投注 {int(bet):,.0f} {currency}",  # i18n: skip (stored tx data)
            ):
                balance = get_balance(guild_id, interaction.user.id)
                return await interaction.response.send_message(
                    t("minigames.err.insufficient", balance=i18n.fmt_num(balance, decimals=0),
                      currency=currency, needed=i18n.fmt_num(int(bet), decimals=0)),
                    ephemeral=True,
                )

            now = datetime.now(timezone.utc)
            if draw_at is None or not state.get("round_id"):
                draw_at = next_lottery_draw_at(now)
                state["draw_at"] = draw_at.isoformat()
                state["round_id"] = uuid.uuid4().hex

            number_key = f"{int(number):02d}"
            tickets = state.setdefault("tickets", {})
            entries = tickets.setdefault(number_key, {})
            user_key = str(interaction.user.id)
            entries[user_key] = round(float(entries.get(user_key, 0.0)) + float(bet), 2)
            state["jackpot"] = round(float(state.get("jackpot", 0.0)) + float(bet), 2)

            if not self._save_lottery_state(guild_id, state):
                self._pay_out(
                    guild_id,
                    interaction.user.id,
                    float(bet),
                    "彩票退款",  # i18n: skip (stored tx data)
                    "lottery_refund",
                    "彩票狀態寫入失敗，退還本次購票金額",  # i18n: skip (stored tx data)
                    interaction=interaction,
                    color=0x95A5A6,
                )
                return await interaction.response.send_message(t("minigames.lottery.err.save_failed"), ephemeral=True)

            embed = discord.Embed(
                title=t("minigames.lottery.bought_title"),
                description=t("minigames.lottery.bought_desc",
                              number=number_key,
                              bet=i18n.fmt_num(int(bet), decimals=0), currency=currency,
                              my_stake=i18n.fmt_num(entries[user_key], decimals=2),
                              jackpot=i18n.fmt_num(state["jackpot"], decimals=2),
                              draw_at=t("minigames.lottery.draw_time",
                                        at=i18n.fmt_ts(draw_at, "F"), rel=i18n.fmt_ts(draw_at, "R"))),
                color=discord.Color.gold(),
            )
            embed.set_footer(text=t("minigames.lottery.bought_footer"))
            await interaction.response.send_message(embed=embed)

    @app_commands.command(name=app_commands.locale_str("big2", i18n_key="cmd.minigames.minigamescog.big2.name"), description=app_commands.locale_str("Start a table of Big Two", i18n_key="cmd.minigames.minigamescog.big2.desc"))
    @app_commands.describe(use_global=app_commands.locale_str("Use global currency (defaults to the server setting)", i18n_key="cmd.minigames.minigamescog.big2.param.use_global"))
    async def startbig2(self, interaction: discord.Interaction, use_global: bool = False):
        cid = interaction.channel_id
        if cid in self.games:
            return await interaction.response.send_message(t("minigames.bigtwo.err.table_exists"), ephemeral=True)

        guild_id = resolve_game_guild_id(interaction, use_global)
        g = Game(channel_id=cid, owner_id=interaction.user.id, guild_id=guild_id)
        g.players.append(PlayerState(user_id=interaction.user.id))
        self.games[cid] = g

        try:
            view = LobbyView(self, g)
            await interaction.response.send_message(embed=self.lobby_embed(g), view=view)
        except (Exception, asyncio.CancelledError):
            self.games.pop(cid, None)
            raise
        await self._bind_opening(interaction, g, view)

    # -----------------------------
    # Tower 遊戲
    # -----------------------------

    @app_commands.command(name=app_commands.locale_str("tower", i18n_key="cmd.minigames.minigamescog.tower.name"), description=app_commands.locale_str("Tower climbing game", i18n_key="cmd.minigames.minigamescog.tower.desc"))
    @app_commands.describe(bet=app_commands.locale_str("Bet amount (50-2000)", i18n_key="cmd.minigames.minigamescog.tower.param.bet"), use_global=app_commands.locale_str("Use global currency (defaults to the server setting)", i18n_key="cmd.minigames.minigamescog.tower.param.use_global"))
    async def tower(self, interaction: discord.Interaction, bet: int, use_global: bool = False):
        err = self._validate_bet(bet)
        if err:
            return await interaction.response.send_message(err, ephemeral=True)
        bet_val = bet
        key = (interaction.channel_id, interaction.user.id)
        if key in self.tower_games:
            return await interaction.response.send_message(t("minigames.tower.err.in_progress"), ephemeral=True)

        guild_id = resolve_game_guild_id(interaction, use_global)
        currency = get_currency_name(guild_id)
        balance = get_balance(guild_id, interaction.user.id)

        # 檢查餘額
        if balance < bet_val:
            return await interaction.response.send_message(
                t("minigames.err.insufficient", balance=i18n.fmt_num(balance, decimals=0),
                  currency=currency, needed=i18n.fmt_num(bet_val, decimals=0)),
                ephemeral=True,
            )

        # 顯示注意事項與確認
        notices = (
            t("minigames.tower.notices")
        )
        embed = discord.Embed(
            title=t("minigames.tower.title"),
            description=t("minigames.tower.confirm_desc",
                          bet=i18n.fmt_num(bet_val, decimals=0), currency=currency,
                          balance=i18n.fmt_num(balance, decimals=0), notices=notices),
            color=discord.Color.blue(),
        )
        embed.set_footer(text=t("minigames.tower.confirm_footer"))
        view = TowerConfirmView(self, guild_id, float(bet_val))
        await interaction.response.send_message(embed=embed, view=view)
        sent = await interaction.original_response()
        view.message = sent

    async def start_tower(self, interaction: discord.Interaction, bet: float, guild_id: Optional[int] = None) -> bool:
        """選擇賭注後開始遊戲"""
        if guild_id is None:
            guild_id = resolve_game_guild_id(interaction)
        currency = get_currency_name(guild_id)
        key = (interaction.channel_id, interaction.user.id)
        if key in self.tower_games:
            await interaction.response.send_message(t("minigames.tower.err.already_playing"), ephemeral=True)
            return False

        game = TowerGame(
            user_id=interaction.user.id,
            channel_id=interaction.channel_id,
            guild_id=guild_id,
            bet=bet,
            current_level=1,
            grid=create_tower_grid(),
        )
        if not self._charge_bet(
            interaction, guild_id, bet,
            "Tower 下注",  # i18n: skip (stored tx data)
            "tower_bet",
            f"下注 {bet:,.0f} {currency}",  # i18n: skip (stored tx data)
        ):
            await interaction.response.send_message(
                t("minigames.tower.err.insufficient", bet=i18n.fmt_num(bet, decimals=0), currency=currency),
                ephemeral=True)
            return False

        async with self._opening_round(self.tower_games, game, "tower"):
            embed = self._tower_embed(game, phase="pick")
            view = TowerGameView(self, game)
            await interaction.response.edit_message(embed=embed, view=view)
        await self._bind_opening(interaction, game, view)
        return True

    def _tower_embed(self, game: TowerGame, phase: str = "pick") -> discord.Embed:
        """phase: pick=選格中, result_safe=選到安全可繼續/提現, result_cactus=踩到仙人掌, cashout=提現成功"""
        currency = get_currency_name(game.guild_id)
        level = game.current_level
        safe = game.safe_level()
        mult = TOWER_MULTIPLIERS[safe] if phase == "cashout" else TOWER_MULTIPLIERS[level]

        if phase == "pick":
            desc = t("minigames.tower.pick", level=level, total=TOWER_LEVELS,
                     multiplier=f"{TOWER_MULTIPLIERS[safe]:.2f}")
        elif phase == "result_safe":
            desc = t("minigames.tower.safe", level=level, total=TOWER_LEVELS)
        elif phase == "result_cactus":
            desc = t("minigames.tower.cactus", bet=i18n.fmt_num(game.bet, decimals=0), currency=currency)
        elif phase == "cashout":
            mult_actual = TOWER_MULTIPLIERS[safe]
            payout = round(game.bet * mult_actual, 2)
            profit = round(payout - game.bet, 2)
            desc = (
                t("minigames.tower.cashout_desc", level=safe, total=TOWER_LEVELS,
                  bet=i18n.fmt_num(game.bet, decimals=0), currency=currency,
                  multiplier=f"{mult_actual:.2f}",
                  payout=i18n.fmt_num(payout, decimals=0),
                  profit=i18n.fmt_num(profit, decimals=0),
                  balance=i18n.fmt_num(get_balance(game.guild_id, game.user_id), decimals=0))
            )
        else:
            desc = ""

        embed = discord.Embed(
            title=t("minigames.tower.title"),
            description=desc,
            color=discord.Color.green() if phase in ("result_safe", "cashout") else discord.Color.red() if phase == "result_cactus" else discord.Color.blue(),
        )
        embed.set_footer(text=t("minigames.footer.bet",
                                bet=i18n.fmt_num(game.bet, decimals=0), currency=currency))
        return embed

    async def tower_pick_tile(self, interaction: discord.Interaction, game: TowerGame, level: int, tile_idx: int):
        if interaction.user.id != game.user_id:
            return await interaction.response.send_message(t("minigames.err.not_your_game"), ephemeral=True)
        key = (game.channel_id, game.user_id)
        if key not in self.tower_games or self.tower_games[key] is not game:
            return await interaction.response.send_message(t("minigames.err.game_over"), ephemeral=True)

        if level < 1 or level > TOWER_LEVELS or tile_idx < 0 or tile_idx >= TOWER_TILES_PER_LEVEL:
            return await interaction.response.send_message(t("minigames.err.invalid_choice"), ephemeral=True)

        if game.awaiting_continue:
            if level != game.current_level + 1:
                return await interaction.response.send_message(t("minigames.tower.err.pick_next"), ephemeral=True)
            game.awaiting_continue = False
            game.current_level = level
        else:
            if level != game.current_level:
                return await interaction.response.send_message(t("minigames.tower.err.pick_current_level"), ephemeral=True)

        is_cactus = game.grid[level - 1][tile_idx] == 1
        game.picked_per_level[level] = (tile_idx, is_cactus)

        if is_cactus:
            game.game_over_cactus = True
            game.game_over_reveal_all = True
            self.tower_games.pop(key, None)
            embed = self._tower_embed(game, phase="result_cactus")
            view = TowerGameView(self, game)
            for child in view.children:
                if isinstance(child, discord.ui.Button):
                    child.disabled = True
            old_view = game.active_view
            # 停舊 view 必須早於 edit_message 註冊新 view，理由同 tower_pick_tile 的註解。
            if old_view is not None and old_view is not view:
                old_view.stop()
            await interaction.response.edit_message(embed=embed, view=view)
            msg = await interaction.original_response()
            game.message = msg
            game.message_id = msg.id
            game.active_view = None
            view.message = msg
            view.stop()
            return

        safe = game.safe_level()
        if level >= TOWER_LEVELS:
            game.game_over_reveal_all = True
            mult = TOWER_MULTIPLIERS[TOWER_LEVELS]
            payout = round(game.bet * mult, 2)
            currency = get_currency_name(game.guild_id)
            _, balance_before, balance_after = mutate_balance_atomic(game.guild_id, game.user_id, payout)
            self._log_economy_history(
                game.guild_id,
                game.user_id,
                "Tower 提現",  # i18n: skip (stored tx data)
                payout,
                f"通關自動提現，倍率 x{mult:.2f}，下注 {game.bet:,.0f} {currency}",  # i18n: skip (stored tx data)
            )
            queue_economy_audit_log(
                "tower_cashout",
                guild_id=game.guild_id,
                actor=interaction.user,
                interaction=interaction,
                currency=currency,
                amount=payout,
                balance_before=balance_before,
                balance_after=balance_after,
                detail=f"Tower auto cashout at top level with multiplier x{mult:.2f}.",
                color=0x2ECC71,
            )
            if game.guild_id != GLOBAL_GUILD_ID:
                record_transaction(game.guild_id)
            self.tower_games.pop(key, None)
            embed = self._tower_embed(game, phase="cashout")
            embed.description = (
                t("minigames.tower.top_desc", total=TOWER_LEVELS,
                  bet=i18n.fmt_num(game.bet, decimals=0),
                  currency=get_currency_name(game.guild_id),
                  multiplier=f"{mult:.2f}",
                  payout=i18n.fmt_num(payout, decimals=0),
                  balance=i18n.fmt_num(get_balance(game.guild_id, game.user_id), decimals=0))
            )
            view = TowerGameView(self, game)
            for child in view.children:
                if isinstance(child, discord.ui.Button):
                    child.disabled = True
            old_view = game.active_view
            # 停舊 view 必須早於 edit_message 註冊新 view，理由同 tower_pick_tile 的註解。
            if old_view is not None and old_view is not view:
                old_view.stop()
            await interaction.response.edit_message(embed=embed, view=view)
            msg = await interaction.original_response()
            game.message = msg
            game.message_id = msg.id
            game.active_view = None
            view.message = msg
            view.stop()
            return

        game.awaiting_continue = True
        embed = self._tower_embed(game, phase="result_safe")
        view = TowerGameView(self, game)
        old_view = game.active_view
        # 舊 view 一定要在 edit_message 註冊新 view 之前停掉。ViewStore 的 dispatch
        # 表以 message_id 為 key 共用，而 Tower 的 custom_id（tile_{層}_{格}）在每個
        # view 之間都相同；晚一步呼叫 stop() 會連剛註冊好的新按鈕一起移除，導致第一層
        # 之後的每次點擊都變成「互動失敗」。
        if old_view is not None and old_view is not view:
            old_view.stop()
        await interaction.response.edit_message(embed=embed, view=view)
        msg = await interaction.original_response()
        game.message = msg
        game.message_id = msg.id
        game.active_view = view
        view.message = msg

    async def tower_cashout(self, interaction: discord.Interaction, game: TowerGame):
        if interaction.user.id != game.user_id:
            return await interaction.response.send_message(t("minigames.err.not_your_game"), ephemeral=True)
        key = (game.channel_id, game.user_id)
        if key not in self.tower_games or self.tower_games[key] is not game:
            return await interaction.response.send_message(t("minigames.err.game_over"), ephemeral=True)

        game.game_over_reveal_all = True
        safe = game.safe_level()
        mult = TOWER_MULTIPLIERS[safe]
        payout = round(game.bet * mult, 2)
        currency = get_currency_name(game.guild_id)
        _, balance_before, balance_after = mutate_balance_atomic(game.guild_id, game.user_id, payout)
        self._log_economy_history(
            game.guild_id,
            game.user_id,
            "Tower 提現",  # i18n: skip (stored tx data)
            payout,
            f"手動提現，倍率 x{mult:.2f}，下注 {game.bet:,.0f} {currency}",  # i18n: skip (stored tx data)
        )
        queue_economy_audit_log(
            "tower_cashout",
            guild_id=game.guild_id,
            actor=interaction.user,
            interaction=interaction,
            currency=currency,
            amount=payout,
            balance_before=balance_before,
            balance_after=balance_after,
            detail=f"Tower manual cashout at safe level {safe} with multiplier x{mult:.2f}.",
            color=0x2ECC71,
        )
        if game.guild_id != GLOBAL_GUILD_ID:
            record_transaction(game.guild_id)
        self.tower_games.pop(key, None)

        embed = self._tower_embed(game, phase="cashout")
        view = TowerGameView(self, game)
        for child in view.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        old_view = game.active_view
        # 停舊 view 必須早於 edit_message 註冊新 view，理由同 tower_pick_tile 的註解。
        if old_view is not None and old_view is not view:
            old_view.stop()
        await interaction.response.edit_message(embed=embed, view=view)
        msg = await interaction.original_response()
        game.message = msg
        game.message_id = msg.id
        game.active_view = None
        view.message = msg
        view.stop()

    # -----------------------------
    # Slots 拉霸機
    # -----------------------------

    @app_commands.command(name=app_commands.locale_str("slots", i18n_key="cmd.minigames.minigamescog.slots.name"), description=app_commands.locale_str("Slot machine", i18n_key="cmd.minigames.minigamescog.slots.desc"))
    @app_commands.describe(bet=app_commands.locale_str("Bet amount (50-2000)", i18n_key="cmd.minigames.minigamescog.slots.param.bet"), use_global=app_commands.locale_str("Use global currency (defaults to the server setting)", i18n_key="cmd.minigames.minigamescog.slots.param.use_global"))
    async def slots(self, interaction: discord.Interaction, bet: int, use_global: bool = False):
        err = self._validate_bet(bet)
        if err:
            return await interaction.response.send_message(err, ephemeral=True)
        guild_id = resolve_game_guild_id(interaction, use_global)
        await self.do_slots_spin(interaction, guild_id, float(bet), edit=False)

    async def do_slots_spin(self, interaction: discord.Interaction, guild_id: int, bet: float, edit: bool):
        currency = get_currency_name(guild_id)
        key = (interaction.channel_id, interaction.user.id)
        if key in self.slots_spinning:
            return await interaction.response.send_message(t("minigames.slots.err.spinning"), ephemeral=True)

        if not self._charge_bet(
            interaction, guild_id, bet,
            "拉霸下注", "slots_bet",  # i18n: skip (stored tx data)
            f"拉霸下注 {bet:,.0f} {currency}",  # i18n: skip (stored tx data)
        ):
            balance = get_balance(guild_id, interaction.user.id)
            msg = t("minigames.err.insufficient", balance=i18n.fmt_num(balance, decimals=0),
                    currency=currency, needed=i18n.fmt_num(bet, decimals=0))
            return await interaction.response.send_message(msg, ephemeral=True)

        self.slots_spinning.add(key)
        try:
            slot_result = play_slots()
            reels = list(slot_result["reels"])
            mult = float(slot_result["multiplier"])
            prize_name = str(slot_result["prize_name"])
            payout = round(bet * mult, 2)
            if payout > 0:
                self._pay_out(
                    guild_id, interaction.user.id, payout,
                    "拉霸派彩", "slots_payout",  # i18n: skip (stored tx data)
                    f"{prize_name}，倍率 x{mult:.2f}，下注 {bet:,.0f} {currency}",  # i18n: skip (stored tx data)
                    interaction=interaction,
                )

            emoji_pool = [s[0] for s in SLOT_SYMBOLS]

            def reels_line(revealed: int) -> str:
                parts = []
                for i in range(3):
                    if i < revealed:
                        parts.append(reels[i])
                    else:
                        parts.append(random.choice(emoji_pool))
                return " | ".join(parts)

            def spin_embed(revealed: int) -> discord.Embed:
                e = discord.Embed(
                    title=t("minigames.slots.title"),
                    description="# " + reels_line(revealed) + "\n\n" + t("minigames.slots.spinning"),
                    color=discord.Color.blurple(),
                )
                e.set_footer(text=t("minigames.footer.bet",
                                    bet=i18n.fmt_num(bet, decimals=0), currency=currency))
                return e

            # 動畫：先全轉，再逐輪停下
            if edit:
                await interaction.response.edit_message(embed=spin_embed(0), view=None)
            else:
                await interaction.response.send_message(embed=spin_embed(0))
            msg = await interaction.original_response()
            for revealed in (1, 2):
                await asyncio.sleep(0.9)
                try:
                    await msg.edit(embed=spin_embed(revealed))
                except (discord.NotFound, discord.HTTPException):
                    pass
            await asyncio.sleep(0.9)

            profit = payout - bet
            balance = get_balance(guild_id, interaction.user.id)
            final_line = " | ".join(reels)
            if payout > 0:
                desc = "# " + final_line + "\n\n" + t(
                    "minigames.slots.won", prize=prize_name, multiplier=f"{mult:.2f}",
                    payout=i18n.fmt_num(payout, decimals=0), currency=currency,
                    profit=('+' if profit >= 0 else '') + i18n.fmt_num(profit, decimals=0))
                color = discord.Color.green()
            else:
                desc = "# " + final_line + "\n\n" + t(
                    "minigames.slots.lost", prize=prize_name,
                    bet=i18n.fmt_num(bet, decimals=0), currency=currency)
                color = discord.Color.red()
            desc += "\n" + t("minigames.line.new_balance",
                             balance=i18n.fmt_num(balance, decimals=0), currency=currency)

            embed = discord.Embed(title=t("minigames.slots.title"), description=desc, color=color)
            embed.set_footer(text=t("minigames.footer.bet",
                                    bet=i18n.fmt_num(bet, decimals=0), currency=currency))
            view = SlotsAgainView(self, interaction.user.id, guild_id, bet)
            try:
                await msg.edit(embed=embed, view=view)
                view.message = msg
            except (discord.NotFound, discord.HTTPException):
                pass
        finally:
            self.slots_spinning.discard(key)

    # -----------------------------
    # HighLow 比大小
    # -----------------------------

    @app_commands.command(name=app_commands.locale_str("highlow", i18n_key="cmd.minigames.minigamescog.highlow.name"), description=app_commands.locale_str("High-low: guess if the next card is higher or lower", i18n_key="cmd.minigames.minigamescog.highlow.desc"))
    @app_commands.describe(bet=app_commands.locale_str("Bet amount (50-2000)", i18n_key="cmd.minigames.minigamescog.highlow.param.bet"), use_global=app_commands.locale_str("Use global currency (defaults to the server setting)", i18n_key="cmd.minigames.minigamescog.highlow.param.use_global"))
    async def highlow(self, interaction: discord.Interaction, bet: int, use_global: bool = False):
        err = self._validate_bet(bet)
        if err:
            return await interaction.response.send_message(err, ephemeral=True)
        key = (interaction.channel_id, interaction.user.id)
        if key in self.highlow_games:
            return await interaction.response.send_message(t("minigames.highlow.err.in_progress"), ephemeral=True)

        guild_id = resolve_game_guild_id(interaction, use_global)
        currency = get_currency_name(guild_id)
        game = HighLowGame(
            user_id=interaction.user.id,
            channel_id=interaction.channel_id,
            guild_id=guild_id,
            bet=float(bet),
            current_rank=random.randint(1, 13),
            current_suit=random.choice(BJ_SUITS),
            pot=float(bet),
        )
        if not self._charge_bet(
            interaction, guild_id, float(bet),
            "比大小下注", "highlow_bet",  # i18n: skip (stored tx data)
            f"比大小下注 {bet:,.0f} {currency}",  # i18n: skip (stored tx data)
        ):
            balance = get_balance(guild_id, interaction.user.id)
            return await interaction.response.send_message(
                t("minigames.err.insufficient", balance=i18n.fmt_num(balance, decimals=0),
                  currency=currency, needed=i18n.fmt_num(bet, decimals=0)),
                ephemeral=True,
            )

        async with self._opening_round(self.highlow_games, game, "highlow"):
            view = HighLowView(self, game)
            await interaction.response.send_message(embed=self._highlow_embed(game), view=view)
        await self._bind_opening(interaction, game, view)

    def _highlow_embed(self, game: HighLowGame, result_text: str = "") -> discord.Embed:
        currency = get_currency_name(game.guild_id)
        p_high, p_low = hl_probs(game.current_rank)
        mult_high = HL_HOUSE_FACTOR / p_high if p_high > 0 else 0
        mult_low = HL_HOUSE_FACTOR / p_low if p_low > 0 else 0
        card = f"`{hl_rank_name(game.current_rank)}{game.current_suit}`"
        lines = []
        if result_text:
            lines.append(result_text)
        lines.append(t("minigames.highlow.current_card", card=card))
        lines.append(t("minigames.highlow.streak_pot", streak=game.streak,
                       pot=i18n.fmt_num(game.pot, decimals=1), currency=currency))
        opts = []
        if p_high > 0:
            opts.append(t("minigames.highlow.opt_high", multiplier=f"{mult_high:.2f}"))
        if p_low > 0:
            opts.append(t("minigames.highlow.opt_low", multiplier=f"{mult_low:.2f}"))
        lines.append("｜".join(opts))
        embed = discord.Embed(
            title=t("minigames.highlow.title"),
            description="\n".join(lines),
            color=discord.Color.blue(),
        )
        embed.set_footer(text=t("minigames.highlow.footer",
                                bet=i18n.fmt_num(game.bet, decimals=0), currency=currency,
                                cap=f"{HL_MAX_MULT:.0f}"))
        return embed

    async def highlow_guess(self, interaction: discord.Interaction, game: HighLowGame, guess: str, view: HighLowView):
        if interaction.user.id != game.user_id:
            return await interaction.response.send_message(t("minigames.err.not_your_game"), ephemeral=True)
        key = (game.channel_id, game.user_id)
        if self.highlow_games.get(key) is not game:
            return await interaction.response.send_message(t("minigames.err.game_over"), ephemeral=True)

        currency = get_currency_name(game.guild_id)
        p_high, p_low = hl_probs(game.current_rank)
        p_chosen = p_high if guess == "high" else p_low
        if p_chosen <= 0:
            return await interaction.response.send_message(t("minigames.err.invalid_choice"), ephemeral=True)

        previous_rank = game.current_rank
        next_rank = hl_draw_next(previous_rank)
        next_suit = random.choice(BJ_SUITS)
        correct = (next_rank > previous_rank) if guess == "high" else (next_rank < previous_rank)
        old_card = f"`{hl_rank_name(previous_rank)}{game.current_suit}`"
        new_card = f"`{hl_rank_name(next_rank)}{next_suit}`"
        game.current_rank = next_rank
        game.current_suit = next_suit

        if not correct:
            self.highlow_games.pop(key, None)
            game.active_view = None
            embed = discord.Embed(
                title=t("minigames.highlow.title"),
                description=(
                    f"{old_card} → # {new_card}\n\n"
                    + t("minigames.highlow.lost", pot=i18n.fmt_num(game.pot, decimals=1),
                        currency=currency, streak=game.streak)
                ),
                color=discord.Color.red(),
            )
            embed.set_footer(text=t("minigames.footer.bet",
                                bet=i18n.fmt_num(game.bet, decimals=0), currency=currency))
            await interaction.response.edit_message(embed=embed, view=None)
            view.stop()
            return

        game.streak += 1
        game.pot, reached_cap = hl_apply_win(game.pot, game.bet, previous_rank, guess)

        if reached_cap:
            await self._highlow_do_cashout(interaction, game, view, auto=True)
            return

        result = t("minigames.highlow.correct", old=old_card, new=new_card)
        new_view = HighLowView(self, game)
        old_view = game.active_view
        # 停舊 view 必須早於 edit_message 註冊新 view，理由同 tower_pick_tile 的註解。
        if old_view is not None and old_view is not new_view:
            old_view.stop()
        await interaction.response.edit_message(embed=self._highlow_embed(game, result), view=new_view)
        msg = await interaction.original_response()
        game.message = msg
        game.active_view = new_view
        new_view.message = msg

    async def highlow_cashout(self, interaction: discord.Interaction, game: HighLowGame, view: HighLowView):
        if interaction.user.id != game.user_id:
            return await interaction.response.send_message(t("minigames.err.not_your_game"), ephemeral=True)
        key = (game.channel_id, game.user_id)
        if self.highlow_games.get(key) is not game:
            return await interaction.response.send_message(t("minigames.err.game_over"), ephemeral=True)
        if game.streak < 1:
            return await interaction.response.send_message(t("minigames.highlow.err.cashout_streak"), ephemeral=True)
        await self._highlow_do_cashout(interaction, game, view, auto=False)

    async def _highlow_do_cashout(self, interaction: discord.Interaction, game: HighLowGame, view: HighLowView, auto: bool):
        key = (game.channel_id, game.user_id)
        self.highlow_games.pop(key, None)
        game.active_view = None
        currency = get_currency_name(game.guild_id)
        payout = round(game.pot, 2)
        self._pay_out(
            game.guild_id, game.user_id, payout,
            "比大小提現", "highlow_cashout",  # i18n: skip (stored tx data)
            f"{'達彩池上限自動' if auto else '手動'}提現，連勝 {game.streak}，下注 {game.bet:,.0f} {currency}",  # i18n: skip (stored tx data)
            interaction=interaction,
        )
        profit = payout - game.bet
        embed = discord.Embed(
            title=t("minigames.highlow.title"),
            description=(
                t("minigames.highlow.cashout_auto" if auto else "minigames.highlow.cashout",
                  streak=game.streak, payout=i18n.fmt_num(payout, decimals=1), currency=currency,
                  profit=('+' if profit >= 0 else '') + i18n.fmt_num(profit, decimals=1),
                  balance=i18n.fmt_num(get_balance(game.guild_id, game.user_id), decimals=0))
            ),
            color=discord.Color.green(),
        )
        embed.set_footer(text=t("minigames.footer.bet",
                                bet=i18n.fmt_num(game.bet, decimals=0), currency=currency))
        await interaction.response.edit_message(embed=embed, view=None)
        view.stop()

    async def highlow_timeout(self, game: HighLowGame):
        """超時：streak 0 退注，否則自動提現。"""
        key = (game.channel_id, game.user_id)
        if self.highlow_games.get(key) is not game:
            return
        self.highlow_games.pop(key, None)
        currency = get_currency_name(game.guild_id)
        payout = round(game.pot, 2)
        if game.streak < 1:
            label, detail = "比大小退還", f"超時退還賭注 {game.bet:,.0f} {currency}"  # i18n: skip (stored tx data)
            event = "highlow_refund"
        else:
            label, detail = "比大小提現", f"超時自動提現，連勝 {game.streak}，下注 {game.bet:,.0f} {currency}"  # i18n: skip (stored tx data)
            event = "highlow_cashout"
        self._pay_out(game.guild_id, game.user_id, payout, label, event, detail, color=0x95A5A6)
        if game.message is not None:
            embed = discord.Embed(
                title=t("minigames.highlow.title"),
                description=t("minigames.highlow.timeout_refund" if game.streak < 1
                              else "minigames.highlow.timeout_cashout",
                              payout=i18n.fmt_num(payout, decimals=1), currency=currency),
                color=discord.Color.light_grey(),
            )
            try:
                await game.message.edit(embed=embed, view=None)
            except (discord.NotFound, discord.HTTPException):
                pass

    # -----------------------------
    # Blackjack 21點
    # -----------------------------

    @app_commands.command(name=app_commands.locale_str("blackjack", i18n_key="cmd.minigames.minigamescog.blackjack.name"), description=app_commands.locale_str("Blackjack: play against the dealer", i18n_key="cmd.minigames.minigamescog.blackjack.desc"))
    @app_commands.describe(bet=app_commands.locale_str("Bet amount (50-2000)", i18n_key="cmd.minigames.minigamescog.blackjack.param.bet"), use_global=app_commands.locale_str("Use global currency (defaults to the server setting)", i18n_key="cmd.minigames.minigamescog.blackjack.param.use_global"))
    async def blackjack(self, interaction: discord.Interaction, bet: int, use_global: bool = False):
        err = self._validate_bet(bet)
        if err:
            return await interaction.response.send_message(err, ephemeral=True)
        key = (interaction.channel_id, interaction.user.id)
        if key in self.blackjack_games:
            return await interaction.response.send_message(t("minigames.blackjack.err.in_progress"), ephemeral=True)

        guild_id = resolve_game_guild_id(interaction, use_global)
        currency = get_currency_name(guild_id)
        deck = bj_new_deck()
        game = BlackjackGame(
            user_id=interaction.user.id,
            channel_id=interaction.channel_id,
            guild_id=guild_id,
            bet=float(bet),
            deck=deck,
        )
        game.player_hand = [deck.pop(), deck.pop()]
        game.dealer_hand = [deck.pop(), deck.pop()]
        immediate = bj_is_blackjack(game.player_hand) or bj_is_blackjack(game.dealer_hand)
        if not self._charge_bet(
            interaction, guild_id, float(bet),
            "21點下注", "blackjack_bet",  # i18n: skip (stored tx data)
            f"21點下注 {bet:,.0f} {currency}",  # i18n: skip (stored tx data)
        ):
            balance = get_balance(guild_id, interaction.user.id)
            return await interaction.response.send_message(
                t("minigames.err.insufficient", balance=i18n.fmt_num(balance, decimals=0),
                  currency=currency, needed=i18n.fmt_num(bet, decimals=0)),
                ephemeral=True,
            )

        async with self._opening_round(self.blackjack_games, game, "blackjack"):
            if immediate:
                view = None
                await interaction.response.send_message(embed=discord.Embed(
                    title=t("minigames.blackjack.title"), description=t("minigames.blackjack.dealing"),
                    color=discord.Color.blue()))
            else:
                view = BlackjackView(self, game)
                await interaction.response.send_message(embed=await self._bj_embed(game, reveal=False), view=view)
        if immediate:
            await self._bj_settle(interaction, game, view=None, immediate=True)
        else:
            await self._bind_opening(interaction, game, view)

    async def _bj_embed(self, game: BlackjackGame, reveal: bool, result_text: str = "", color: Optional[discord.Color] = None) -> discord.Embed:
        currency = get_currency_name(game.guild_id)
        p_total, p_soft = bj_hand_value(game.player_hand)
        p_label = (t("minigames.blackjack.soft_total", total=p_total)
                   if p_soft else str(p_total))
        if reveal:
            d_total, d_soft = bj_hand_value(game.dealer_hand)
            dealer_line = "{} ({})".format(
                bj_hand_str(game.dealer_hand),
                t("minigames.blackjack.soft_total", total=d_total) if d_soft else d_total)
        else:
            back = await game_emoji("card_back", "🂠")
            up = game.dealer_hand[0]
            dealer_line = f"`{up[0]}{up[1]}` {back}"
        desc = (
            t("minigames.blackjack.hands", dealer=dealer_line,
              player=bj_hand_str(game.player_hand), player_total=p_label)
        )
        if result_text:
            desc += f"\n\n{result_text}"
        embed = discord.Embed(
            title=t("minigames.blackjack.title"),
            description=desc,
            color=color or discord.Color.blue(),
        )
        embed.set_footer(text=t("minigames.blackjack.footer_doubled" if game.doubled
                                else "minigames.footer.bet",
                                bet=i18n.fmt_num(game.bet, decimals=0), currency=currency))
        return embed

    async def bj_hit(self, interaction: discord.Interaction, game: BlackjackGame, view: BlackjackView):
        if interaction.user.id != game.user_id:
            return await interaction.response.send_message(t("minigames.err.not_your_game"), ephemeral=True)
        key = (game.channel_id, game.user_id)
        if self.blackjack_games.get(key) is not game:
            return await interaction.response.send_message(t("minigames.err.game_over"), ephemeral=True)

        game.player_hand.append(game.deck.pop())
        total, _ = bj_hand_value(game.player_hand)
        if total >= 21:
            # 爆牌或 21 點：自動結算（21 自動停牌）
            await self._bj_settle(interaction, game, view)
            return

        new_view = BlackjackView(self, game)
        old_view = game.active_view
        # 停舊 view 必須早於 edit_message 註冊新 view，理由同 tower_pick_tile 的註解。
        if old_view is not None and old_view is not new_view:
            old_view.stop()
        await interaction.response.edit_message(embed=await self._bj_embed(game, reveal=False), view=new_view)
        msg = await interaction.original_response()
        game.message = msg
        game.active_view = new_view
        new_view.message = msg

    async def bj_stand(self, interaction: discord.Interaction, game: BlackjackGame, view: BlackjackView):
        if interaction.user.id != game.user_id:
            return await interaction.response.send_message(t("minigames.err.not_your_game"), ephemeral=True)
        key = (game.channel_id, game.user_id)
        if self.blackjack_games.get(key) is not game:
            return await interaction.response.send_message(t("minigames.err.game_over"), ephemeral=True)
        await self._bj_settle(interaction, game, view)

    async def bj_double(self, interaction: discord.Interaction, game: BlackjackGame, view: BlackjackView):
        if interaction.user.id != game.user_id:
            return await interaction.response.send_message(t("minigames.err.not_your_game"), ephemeral=True)
        key = (game.channel_id, game.user_id)
        if self.blackjack_games.get(key) is not game:
            return await interaction.response.send_message(t("minigames.err.game_over"), ephemeral=True)
        if len(game.player_hand) != 2 or game.doubled:
            return await interaction.response.send_message(t("minigames.blackjack.err.double_first_two"), ephemeral=True)

        currency = get_currency_name(game.guild_id)
        extra = game.bet
        if not self._charge_bet(
            interaction, game.guild_id, extra,
            "21點加倍", "blackjack_bet",  # i18n: skip (stored tx data)
            f"21點加倍，追加下注 {extra:,.0f} {currency}",  # i18n: skip (stored tx data)
        ):
            balance = get_balance(game.guild_id, interaction.user.id)
            return await interaction.response.send_message(
                t("minigames.err.insufficient_double", balance=i18n.fmt_num(balance, decimals=0),
                  currency=currency, needed=i18n.fmt_num(extra, decimals=0)),
                ephemeral=True,
            )
        game.bet += extra
        game.doubled = True
        game.player_hand.append(game.deck.pop())
        await self._bj_settle(interaction, game, view)

    async def _bj_settle(
        self,
        interaction: Optional[discord.Interaction],
        game: BlackjackGame,
        view: Optional[BlackjackView],
        immediate: bool = False,
    ):
        """結算：莊家補牌到 17（含軟17）停，派彩並更新訊息。"""
        if game.settled:
            return
        game.settled = True
        key = (game.channel_id, game.user_id)
        self.blackjack_games.pop(key, None)
        game.active_view = None
        currency = get_currency_name(game.guild_id)

        settlement = bj_settle(game.player_hand, game.dealer_hand, game.deck, game.bet)
        payout = float(settlement["payout"])
        outcome = settlement["outcome"]
        bet_text = i18n.fmt_num(game.bet, decimals=0)
        payout_text = i18n.fmt_num(payout, decimals=0)
        result_map = {
            "player_bust": (t("minigames.blackjack.player_bust", bet=bet_text, currency=currency), discord.Color.red()),
            "push": (t("minigames.blackjack.push"), discord.Color.light_grey()),
            "blackjack": (t("minigames.blackjack.blackjack", payout=payout_text, currency=currency), discord.Color.gold()),
            "dealer_blackjack": (t("minigames.blackjack.dealer_blackjack", bet=bet_text, currency=currency), discord.Color.red()),
            "dealer_bust": (t("minigames.blackjack.dealer_bust", payout=payout_text, currency=currency), discord.Color.green()),
            "win": (t("minigames.blackjack.win", payout=payout_text, currency=currency), discord.Color.green()),
            "lose": (t("minigames.blackjack.lose", bet=bet_text, currency=currency), discord.Color.red()),
        }
        result, color = result_map[outcome]

        if payout > 0:
            is_push = payout == game.bet
            self._pay_out(
                game.guild_id, game.user_id, payout,
                "21點退還" if is_push else "21點派彩",  # i18n: skip (stored tx data)
                "blackjack_push" if is_push else "blackjack_payout",
                f"{'平手退還' if is_push else '勝利派彩'} {payout:,.0f} {currency}，下注 {game.bet:,.0f} {currency}",  # i18n: skip (stored tx data)
                interaction=interaction,
                color=0x95A5A6 if is_push else 0x2ECC71,
            )

        result += "\n" + t("minigames.line.new_balance",
                           balance=i18n.fmt_num(get_balance(game.guild_id, game.user_id), decimals=0),
                           currency=currency)
        embed = await self._bj_embed(game, reveal=True, result_text=result, color=color)

        if immediate:
            await interaction.edit_original_response(embed=embed, view=None)
        elif interaction is not None and not interaction.response.is_done():
            await interaction.response.edit_message(embed=embed, view=None)
        elif game.message is not None:
            try:
                await game.message.edit(embed=embed, view=None)
            except (discord.NotFound, discord.HTTPException):
                pass
        if view is not None:
            view.stop()

    async def bj_timeout(self, game: BlackjackGame):
        """超時自動停牌結算，避免資金卡住。"""
        key = (game.channel_id, game.user_id)
        if self.blackjack_games.get(key) is not game:
            return
        await self._bj_settle(None, game, None)

    def big2_rules_embed(self) -> discord.Embed:
        """大老二規則玩法說明（給規則按鈕用）"""
        embed = discord.Embed(
            title=t("minigames.bigtwo.rules_title"),
            color=discord.Color.blue(),
            description=t("minigames.bigtwo.rules_desc"),
        )
        embed.add_field(
            name=t("minigames.bigtwo.rules.hand_ranks_title"),
            value=(
                t("minigames.bigtwo.rules.hand_ranks_body")
            ),
            inline=False,
        )
        embed.add_field(
            name=t("minigames.bigtwo.rules.play_title"),
            value=(
                t("minigames.bigtwo.rules.play_body")
            ),
            inline=False,
        )
        embed.add_field(
            name=t("minigames.bigtwo.rules.table_title"),
            value=(
                t("minigames.bigtwo.rules.table_body")
            ),
            inline=False,
        )
        embed.set_footer(text=t("minigames.bigtwo.rules_footer"))
        return embed

    def lobby_embed(self, g: Game) -> discord.Embed:
        rule = t("minigames.bigtwo.rule_3d" if g.rules.must_start_with_3d
                 else "minigames.bigtwo.rule_free")
        plist = "\n".join([f"- <@{p.user_id}>" for p in g.players]) or t("minigames.bigtwo.none")
        desc = t("minigames.bigtwo.lobby_desc", rule=rule, count=len(g.players))
        if g.stake > 0:
            currency = get_currency_name(g.guild_id)
            desc += "\n" + t("minigames.bigtwo.lobby_stake",
                             stake=i18n.fmt_num(g.stake, decimals=0), currency=currency)
        embed = discord.Embed(
            title=t("minigames.bigtwo.lobby_title"),
            color=discord.Color.green(),
            description=desc,
        )
        embed.add_field(name=t("minigames.bigtwo.field.players"), value=plist, inline=False)
        embed.set_footer(text=t("minigames.bigtwo.lobby_footer"))
        return embed

    async def edit_lobby_message(self, interaction: discord.Interaction, g: Game):
        async with g.lock:
            if g.started or g.closing:
                return
            try:
                message = g.lobby_message or getattr(interaction, "message", None)
                if message is None and g.lobby_message_id and hasattr(interaction.channel, "fetch_message"):
                    message = await interaction.channel.fetch_message(g.lobby_message_id)
                    if g.started or g.closing:
                        return
                if message is None:
                    raise RuntimeError("Missing Big2 lobby message")
                await self._edit_game_message(g, message, embed=self.lobby_embed(g), view=LobbyView(self, g))
                return
            except (Exception, asyncio.CancelledError) as exc:
                # The old view can no longer time out. If start() already charged the
                # stakes while the edit was pending, it owns the table and any refund.
                release = not g.started and not g.closing and self.games.get(g.channel_id) is g
                if release:
                    g.closing = True
                    self.games.pop(g.channel_id)
                    if g.active_view is not None:
                        g.active_view.stop()
                        g.active_view = None
                if isinstance(exc, asyncio.CancelledError):
                    raise
                log(f"Big2 lobby update failed: {type(exc).__name__}", module_name="MiniGames", level=logging.WARNING)
                if not release:
                    return
        try:
            await interaction.followup.send(
                t("minigames.bigtwo.err.table_update_failed") + "\n" + t("minigames.bigtwo.table_cancelled"),
                ephemeral=True,
            )
        except discord.HTTPException:
            pass

    async def join(self, interaction: discord.Interaction, g: Game):
        if g.started or g.closing:
            return await interaction.response.send_message(t("minigames.bigtwo.err.already_started"), ephemeral=True)
        if any(p.user_id == interaction.user.id for p in g.players):
            return await interaction.response.send_message(t("minigames.bigtwo.err.already_joined"), ephemeral=True)
        if len(g.players) >= 4:
            return await interaction.response.send_message(t("minigames.bigtwo.err.table_full"), ephemeral=True)

        g.players.append(PlayerState(user_id=interaction.user.id))
        await interaction.response.send_message(t("minigames.bigtwo.joined"), ephemeral=True)
        await self.edit_lobby_message(interaction, g)

    async def start(self, interaction: discord.Interaction, g: Game):
        if interaction.user.id != g.owner_id:
            return await interaction.response.send_message(t("minigames.err.host_only_start"), ephemeral=True)
        if g.started or g.closing:
            return await interaction.response.send_message(t("minigames.bigtwo.err.already_started_short"), ephemeral=True)
        if len(g.players) < 2:
            return await interaction.response.send_message(t("minigames.bigtwo.err.need_two"), ephemeral=True)

        # 有賭注時：檢查餘額並先扣款（失敗則全數退還）
        if g.stake > 0:
            currency = get_currency_name(g.guild_id)
            insufficient = [
                p for p in g.players
                if get_balance(g.guild_id, p.user_id) < g.stake
            ]
            if insufficient:
                names = "、".join(f"<@{p.user_id}>" for p in insufficient)
                return await interaction.response.send_message(
                    t("minigames.bigtwo.err.players_insufficient",
                      stake=i18n.fmt_num(g.stake, decimals=0), currency=currency, players=names),
                    ephemeral=True,
                )
            try:
                settlements = mutate_balances_atomic(
                    g.guild_id,
                    {p.user_id: -g.stake for p in g.players},
                )
            except Exception:
                return await interaction.response.send_message(
                    t("minigames.bigtwo.err.charge_failed"),
                    ephemeral=True,
                )
        g.started = True
        try:
            if g.stake > 0:
                self._record_big2_bets(interaction, g, settlements, currency)
            deal_big2(g)
            message = g.lobby_message or getattr(interaction, "message", None)
            if message is None and g.lobby_message_id and hasattr(interaction.channel, "fetch_message"):
                message = await interaction.channel.fetch_message(g.lobby_message_id)
            if message is None:
                raise RuntimeError("Missing Big2 table message")
            async with g.lock:
                await self._edit_game_message(g, message, embed=self.table_embed(g), view=TableView(self, g))
        except (Exception, asyncio.CancelledError) as error:
            g.closing = True
            self.games.pop(g.channel_id, None)
            if g.active_view is not None:
                g.active_view.stop()
            refunded = await self.refund_big2_stakes(g, reason_detail="Opening table failed.")
            if isinstance(error, asyncio.CancelledError):
                raise
            log(f"Big2 opening failed: {type(error).__name__}", module_name="MiniGames", level=logging.WARNING)
            result = t("minigames.bigtwo.err.table_update_failed")
            if g.stake:
                result += "\n" + t("minigames.bigtwo.opening_refunded" if refunded else "minigames.bigtwo.payment_pending")
            return await interaction.response.send_message(result, ephemeral=True)
        # A failed private acknowledgement cannot undo a successfully delivered table.
        await interaction.response.send_message(t("minigames.bigtwo.started"), ephemeral=True)

    def _record_big2_bets(self, interaction, g, settlements, currency):
        for p in g.players:
            balance_before, balance_after = settlements[p.user_id]
            self._log_economy_history(
                g.guild_id,
                p.user_id,
                "大老二下注",  # i18n: skip (stored tx data)
                -g.stake,
                f"房主 {g.owner_id} 開局，下注 {g.stake:,.0f} {currency}",  # i18n: skip (stored tx data)
            )
            queue_economy_audit_log(
                "big2_bet",
                guild_id=g.guild_id,
                actor=interaction.user,
                target=self._resolve_audit_user(g.guild_id, p.user_id),
                interaction=interaction,
                currency=currency,
                amount=g.stake,
                balance_before=balance_before,
                balance_after=balance_after,
                detail=f"Collected Big2 stake from player {p.user_id}.",
                color=0xF39C12,
            )
        if g.guild_id != GLOBAL_GUILD_ID:
            record_transaction(g.guild_id)

    def table_embed(self, g: Game) -> discord.Embed:
        if g.is_game_over() and g.finish_order:
            # 遊戲結束：公布名次與獎金
            rank_text = "\n".join(
                t("minigames.bigtwo.rank_line", rank=i, user=f"<@{uid}>")
                for i, uid in enumerate(g.finish_order, 1)
            )
            embed = discord.Embed(
                title=t("minigames.bigtwo.over_title"),
                color=discord.Color.gold(),
                description=t("minigames.bigtwo.over_desc"),
            )
            embed.add_field(name=t("minigames.bigtwo.field.ranking"), value=rank_text, inline=False)
            if g.stake > 0:
                winner_id = g.finish_order[0]
                prize = g.stake * len(g.players)
                currency = get_currency_name(g.guild_id)
                embed.add_field(
                    name=t("minigames.bigtwo.field.prize"),
                    value=(t("minigames.bigtwo.prize_line", user=f"<@{winner_id}>",
                             prize=i18n.fmt_num(prize, decimals=0), currency=currency)
                           if g.stake_paid else t("minigames.bigtwo.payment_pending")),
                    inline=False,
                )
            embed.set_footer(text=t("minigames.bigtwo.over_footer"))
            return embed
        cur = g.current_player().user_id
        table = t("minigames.bigtwo.none") if g.table_cards is None else " ".join(map(str, g.table_cards))
        statuses = []
        for p in g.players:
            tag = t("minigames.bigtwo.player_tag", user=f"<@{p.user_id}>", count=len(p.hand))
            if p.finished:
                tag += " ✅"
            elif p.passed:
                tag += " ⛔"
            statuses.append(tag)
        rule = t("minigames.bigtwo.rule_3d" if g.rules.must_start_with_3d
                 else "minigames.bigtwo.rule_free")
        desc = t("minigames.bigtwo.table_rule", rule=rule)
        if g.stake > 0:
            desc += t("minigames.bigtwo.table_stake",
                      stake=i18n.fmt_num(g.stake, decimals=0),
                      currency=get_currency_name(g.guild_id))
        embed = discord.Embed(
            title=t("minigames.bigtwo.table_title"),
            color=discord.Color.blue(),
            description=desc,
        )
        embed.add_field(name=t("minigames.bigtwo.field.last_play"), value=table, inline=False)
        embed.add_field(name=t("minigames.bigtwo.field.turn"), value=f"<@{cur}>", inline=True)
        embed.add_field(name=t("minigames.bigtwo.field.status"), value=" ".join(statuses), inline=False)
        embed.set_footer(text=t("minigames.bigtwo.table_footer"))
        return embed

    async def refund_big2_stakes(self, g: Game, *, reason_detail: str) -> bool:
        if g.stake <= 0 or g.stake_paid or not g.players or (g.is_game_over() and g.finish_order):
            return False
        g.stake_paid = await self._issue_credit(
            g.settlement_id, g.guild_id, "big2_refund", {p.user_id: g.stake for p in g.players},
            "大老二退還", reason_detail,  # i18n: skip (stored tx data)
        )
        return g.stake_paid

    async def update_table_message(self, channel: discord.abc.Messageable, g: Game):
        game_over = g.is_game_over() and bool(g.finish_order)
        try:
            if game_over:
                g.closing = True
                if g.stake > 0 and not g.stake_paid:
                    winner_id = g.finish_order[0]
                    g.stake_paid = await self._issue_credit(
                        g.settlement_id, g.guild_id, "big2_payout", {winner_id: g.stake * len(g.players)},
                        "大老二獎金",  # i18n: skip (stored tx data)
                        f"Big2 winner {winner_id}, players={len(g.players)}, stake={g.stake}.",
                    )
            message = g.lobby_message
            if message is None and g.lobby_message_id and hasattr(channel, "fetch_message"):
                message = await channel.fetch_message(g.lobby_message_id)
            if message is None:
                raise RuntimeError("Missing Big2 table message")
            view = None if game_over else TableView(self, g)
            await self._edit_game_message(g, message, embed=self.table_embed(g), view=view)
        except (Exception, asyncio.CancelledError) as exc:
            # The old view has already been stopped; it cannot refund on timeout.
            if not game_over:
                g.closing = True
                await self.refund_big2_stakes(g, reason_detail="Big2 table could not be updated.")
            if isinstance(exc, asyncio.CancelledError):
                raise
            log(f"Big2 table update failed: {type(exc).__name__}", module_name="MiniGames", level=logging.WARNING)
        finally:
            if g.closing:
                if self.games.get(g.channel_id) is g:
                    self.games.pop(g.channel_id)
                if g.active_view:
                    g.active_view.stop()

    # -----------------------------
    # DOOM Command
    # -----------------------------

    @app_commands.command(name=app_commands.locale_str("doom", i18n_key="cmd.minigames.minigamescog.doom.name"), description=app_commands.locale_str("Play DOOM", i18n_key="cmd.minigames.minigamescog.doom.desc"))
    async def doom(self, interaction: discord.Interaction):
        link = "https://doom.p2r3.com/i.webp"
        user = interaction.user

        class StepButton(discord.ui.Button):
            def __init__(self, step, label=None, emoji=None, style=discord.ButtonStyle.primary, row: int = 0):
                super().__init__(style=style, row=row, emoji=emoji)
                self.step = step

            async def callback(self, interaction: discord.Interaction):
                nonlocal link
                if interaction.user.id != user.id:
                    await interaction.response.send_message(t("minigames.err.not_your_game"), ephemeral=True)
                    return
                embed, link = generate_doom_embed(link=link, step=self.step)
                await interaction.response.edit_message(embed=embed, view=self.view)

        class SaveButton(discord.ui.Button):
            def __init__(self):
                super().__init__(label=None, style=discord.ButtonStyle.primary, row=0, emoji="💾")

            async def callback(self, interaction: discord.Interaction):
                user_id = str(interaction.user.id)
                if interaction.user.id != user.id:
                    await interaction.response.send_message(t("minigames.err.not_your_game"), ephemeral=True)
                    return
                guild_id = None
                set_user_data(guild_id, user_id, "doom_link", link)
                await interaction.response.send_message(t("minigames.doom.saved"), ephemeral=True)

        class LoadButton(discord.ui.Button):
            def __init__(self):
                super().__init__(label=None, style=discord.ButtonStyle.primary, row=1, emoji="📂")

            async def callback(self, interaction: discord.Interaction):
                user_id = str(interaction.user.id)
                if interaction.user.id != user.id:
                    await interaction.response.send_message(t("minigames.err.not_your_game"), ephemeral=True)
                    return
                guild_id = None
                saved_link = get_user_data(guild_id, user_id, "doom_link")
                if not saved_link:
                    await interaction.response.send_message(t("minigames.doom.no_save"), ephemeral=True)
                    return
                nonlocal link
                link = saved_link
                embed, link = generate_doom_embed(link=link)
                await interaction.response.edit_message(embed=embed, view=self.view)
                await interaction.followup.send(t("minigames.doom.loaded"), ephemeral=True)

        embed, link = generate_doom_embed()

        emoji_map = {
            "q": "🔫",
            "w": "⬆️",
            "e": "🖐️",
            "a": "⬅️",
            "s": "⬇️",
            "d": "➡️",
        }

        view = discord.ui.View(timeout=None)
        for i, s in enumerate(["q", "w", "e", "a", "s", "d"]):
            row = 0 if i < 3 else 1
            view.add_item(StepButton(step=s, emoji=emoji_map.get(s), row=row))
        view.add_item(SaveButton())
        view.add_item(LoadButton())

        await interaction.response.send_message(embed=embed, view=view)


asyncio.run(bot.add_cog(MiniGamesCog(bot)))
