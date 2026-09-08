"""AstrBot Wordle 猜词插件。"""

import asyncio
import random
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import BytesIO

import astrbot.api.message_components as Comp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star

from .config import _RANGES, PluginConfig
from .data_source import (
    get_dic_list,
    legal_word,
    meaning_of,
    random_word,
    random_word_all,
    words_of_length,
)
from .engine import Absurdle, GuessResult, Wordle, apply_hint_forced
from .render import (
    MODE_KEYS,
    BoardStyle,
    build_style,
    render_board_image,
    render_hint_image,
)
from .wordcloud import generate_wordcloud, record_word

HELP_TEXT = (
    "🎯 Wordle 指令帮助\n"
    "/wordle [-l 长度] [-d 词典]：开局\n"
    "/absurdle [-l 长度] [-s easy|normal|hard]：对抗式无限猜词\n"
    "/guess <单词>：提交猜测\n"
    "/hint：获取棋盘提示\n"
    "/dailyword：今日挑战（每人每日一次）\n"
    "/dailyword reset：管理员重置今日进度\n"
    "/stop_game：管理员强制结束\n"
    "/wordcloud：生成词云"
)

# 已有对局提示（普通局与每日共用）
GAME_IN_PROGRESS = "已有进行中的战局，请结束后再开局。"


@dataclass
class GameSession:
    """单个会话的对局状态；普通局与每日挑战共用同一状态机。"""

    game: Wordle | Absurdle
    is_daily: bool = False
    date_key: str = ""
    start_ts: float = 0.0
    timer_task: asyncio.Task | None = None
    umo: str = ""


def _get_daily_date_key(reset_hour: int) -> str:
    """当日日期键：北京时间(UTC+8)，未到 reset_hour 归入前一天，实现跨午夜分组。"""
    tz = timezone(timedelta(hours=8))
    now = datetime.now(tz)
    if now.hour < reset_hour:
        now = now - timedelta(days=1)
    return now.strftime("%Y%m%d")


def _log_proactive_result(task: asyncio.Task) -> None:
    """主动发送任务收尾：成功打 info，失败打 error 保留堆栈。"""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is None:
        logger.info("Wordle 超时主动发送完成")
    else:
        logger.error(
            "Wordle 超时主动发送失败",
            exc_info=(type(exc), exc, exc.__traceback__),
        )


def _create_image_component(img_data: bytes | BytesIO) -> Comp.Image:
    """包装字节数据为 AstrBot Image 组件。"""
    if isinstance(img_data, BytesIO):
        return Comp.Image.fromIO(img_data)
    return Comp.Image.fromBytes(img_data)


def _image_reply(event: AstrMessageEvent, img: bytes | BytesIO, text: str = ""):
    """图片回复：组装 Image 组件 + 可选 Plain 文本，返回待 yield 的结果对象。"""
    comps: list[Comp.Image | Comp.Plain] = [_create_image_component(img)]
    if text:
        comps.append(Comp.Plain(text))
    return event.chain_result(comps)


async def _render_reply(event, renderer, *args, text: str = ""):
    """后台线程渲染并组装图片回复，供命令 yield。"""
    img = await asyncio.to_thread(renderer, *args)
    return _image_reply(event, img, text)


def _parse_length(text: str, max_len: int) -> tuple[int | None, str | None]:
    """解析 -l 长度参数：返回 (长度, 错误消息)；无 -l 时长度为 None。"""
    m = re.search(r"-l\s+(\d+)", text, re.I)
    if not m:
        return None, None
    length = int(m.group(1))
    if not (3 <= length <= max_len):
        return None, f"单词长度需在 3~{max_len} 之间。"
    return length, None


def _mode_key(is_daily: bool, is_absurdle: bool) -> str:
    """按对局属性解析配色模式键：每日优先，其次 Absurdle，否则常规。"""
    return "daily" if is_daily else "absurdle" if is_absurdle else "normal"


def _auto_fix_config(config: AstrBotConfig, cfg: PluginConfig) -> None:
    """把因钳制被改过的字段写回配置文件，仅实际修正时才落盘并记 info。"""
    fixed: dict[str, int | float] = {}
    for key in _RANGES:
        raw = config.get(key)
        if raw is not None and getattr(cfg, key) != raw:
            fixed[key] = getattr(cfg, key)
    raw_default = config.get("default_length")
    if raw_default is not None and cfg.default_length != raw_default:
        fixed["default_length"] = cfg.default_length
    if not fixed:
        return
    config.save_config(replace_config=fixed)
    logger.info(
        "Wordle 插件配置自动修正并写回：%s（原值越界或交叉冲突）",
        fixed,
    )


class WordlePlugin(Star):
    """按会话保存对局、管理每日进度与后台超时/主动发送任务。"""

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        cfg = PluginConfig.model_validate(dict(config))
        _auto_fix_config(config, cfg)
        self._timeout = cfg.timeout
        self._max_length = cfg.max_length
        self._default_length = cfg.default_length
        self._default_dict = cfg.default_dict
        self._daily_reset_hour = cfg.daily_reset_hour
        self._wordcloud_max_words = cfg.wordcloud_max_words
        self._hint_forced_ratio = cfg.hint_forced_ratio
        # 三种模式各自的配色样式，由配置 color_scheme 构建
        self._styles: dict[str, BoardStyle] = {
            m: build_style(m, cfg.color_scheme) for m in MODE_KEYS
        }
        self._games: dict[str, GameSession] = {}
        self._daily_used: dict[tuple[str, str], str] = {}
        logger.info(f"Wordle 插件加载成功，当前挂载词典: {', '.join(get_dic_list())}")

    # ==================== 核心指令集 ====================

    @filter.command("wordle", alias={"猜词", "wd"})
    async def cmd_wordle(self, event: AstrMessageEvent):
        """开始游戏，支持使用 -l 参数定义长度(3~8)，使用 -d 配置词典"""
        session_id = event.get_session_id()
        text = event.message_str.strip()
        if re.search(r"\bhelp\b", text, re.I):
            yield event.plain_result(HELP_TEXT)
            return

        dictionary = self._default_dict
        parsed_len, len_err = _parse_length(text, self._max_length)
        if len_err:
            yield event.plain_result(len_err)
            return
        length = parsed_len or self._default_length

        if match_d := re.search(r"-d\s+([A-Za-z0-9]+)", text, re.I):
            dictionary = match_d.group(1)
            if dictionary not in get_dic_list():
                yield event.plain_result(
                    f"词典「{dictionary}」不可用，当前可用：{', '.join(get_dic_list())}"
                )
                return

        try:
            word, meaning = await asyncio.to_thread(random_word, dictionary, length)
        except ValueError as e:
            yield event.plain_result(str(e))
            return
        await asyncio.to_thread(record_word, word, session_id)
        game = Wordle(
            word,
            meaning,
            hint_ratio=self._hint_forced_ratio,
            is_valid=legal_word,
        )
        yield await self._open_game(
            event, session_id, game, style_key="normal", text="🎯 战局已开！\n/g <单词> 开猜"
        )

    @filter.command("dailyword", alias={"今日词汇", "dw"})
    async def cmd_dailyword(self, event: AstrMessageEvent):
        """今日词汇每日挑战（每用户每天一次，北京时间 daily_reset_hour 时刻重置）"""
        text = event.message_str.strip()

        # /dailyword reset：管理员重置每日进度
        if re.match(r"\S+\s+reset", text, re.I):
            if not event.is_admin():
                yield event.plain_result("仅管理员可重置每日进度。")
                return
            user_id = event.get_sender_id()
            date_key = _get_daily_date_key(self._daily_reset_hour)
            if (user_id, date_key) in self._daily_used:
                del self._daily_used[(user_id, date_key)]
                yield event.plain_result("已重置你的每日词汇进度，可以重新挑战。")
            else:
                yield event.plain_result("你今天还没有完成每日词汇挑战，无需重置。")
            return

        user_id = event.get_sender_id()
        session_id = event.get_session_id()
        date_key = _get_daily_date_key(self._daily_reset_hour)

        if (user_id, date_key) in self._daily_used:
            yesterday_word = self._daily_used[(user_id, date_key)]
            yield event.plain_result(
                f"你今天的每日词汇挑战已结束，明日 {self._daily_reset_hour}:00 刷新～\n今日单词：{yesterday_word}"
            )
            return

        try:
            word, meaning = await asyncio.to_thread(
                random_word_all, 3, self._max_length
            )
        except ValueError as e:
            yield event.plain_result(str(e))
            return
        await asyncio.to_thread(record_word, word, session_id)
        game = Wordle(
            word,
            meaning,
            hint_ratio=self._hint_forced_ratio,
            is_valid=legal_word,
        )
        yield await self._open_game(
            event,
            session_id,
            game,
            is_daily=True,
            date_key=date_key,
            style_key="daily",
            text="📅 今日挑战开始！\n/g <单词> 猜词",
        )

    @filter.command("absurdle", alias={"wd_a"})
    async def cmd_absurdle(self, event: AstrMessageEvent):
        """对抗式无限猜词：不预设答案，每猜一次保留最不利的候选子集"""
        session_id = event.get_session_id()
        text = event.message_str.strip()

        difficulty = "normal"
        parsed_len, len_err = _parse_length(text, self._max_length)
        if len_err:
            yield event.plain_result(len_err)
            return
        length = parsed_len or self._default_length

        if match_s := re.search(r"-s\s+([A-Za-z]+)", text, re.I):
            difficulty = match_s.group(1).lower()
            if difficulty not in ("easy", "normal", "hard"):
                yield event.plain_result("难度参数仅支持 easy / normal / hard。")
                return

        candidates = await asyncio.to_thread(words_of_length, None, length)
        if len(candidates) < 2:
            yield event.plain_result(f"词池中长度为 {length} 的单词不足，无法开局。")
            return

        game = Absurdle(
            candidates,
            length,
            difficulty=difficulty,
            is_valid=legal_word,
            meaning_of=meaning_of,
        )
        yield await self._open_game(
            event,
            session_id,
            game,
            style_key="absurdle",
            text=f"♾️ Absurdle 对抗式开局！\n单词候选数：{len(candidates)} \n/g <单词> 开猜",
        )

    @filter.command("guess", alias={"g"})
    async def cmd_guess(self, event: AstrMessageEvent):
        """提交你的猜测结果，成功提交将无缝刷新全局计时器"""
        session_id = event.get_session_id()
        game_info = self._games.get(session_id)
        if game_info is None:
            yield event.plain_result("还没有进行中的战局～")
            return

        is_daily = game_info.is_daily
        game = game_info.game
        is_absurdle = isinstance(game, Absurdle)

        timed_out_game = self._check_timeout(session_id, game_info)
        if timed_out_game is not None:
            yield event.plain_result(self._build_result_msg(timed_out_game, timed_out=True))
            return

        parts = event.message_str.strip().split(maxsplit=1)
        if len(parts) < 2:
            yield event.plain_result("请发送 /g <单词>，例如 /g apple")
            return

        word = parts[1].strip().lower()
        if len(word) != game.length:
            yield event.plain_result(f"单词长度应为 {game.length} 位，请再猜。")
            return

        guess_result = game.guess(word)
        if guess_result == GuessResult.DUPLICATE:
            yield event.plain_result("该词已被同伴或你自己测试过了，换个方向吧～")
            return
        elif guess_result == GuessResult.ILLEGAL:
            yield event.plain_result(f"「{word}」不是合法的英文单词，请换个词。")
            return

        if not is_daily:
            self._reset_timer(session_id)
        img = await asyncio.to_thread(
            render_board_image, game, self._styles[_mode_key(is_daily, is_absurdle)]
        )

        yield await self._resolve_guess(
            event, session_id, game_info, guess_result, img
        )

    @filter.command("hint")
    async def cmd_hint(self, event: AstrMessageEvent):
        """提取基于当前棋盘的进度提示线索"""
        session_id = event.get_session_id()
        game_info = self._games.get(session_id)
        if game_info is None:
            yield event.plain_result("还没有进行中的战局。")
            return

        timed_out_game = self._check_timeout(session_id, game_info)
        if timed_out_game is not None:
            yield event.plain_result(self._build_result_msg(timed_out_game, timed_out=True))
            return

        game = game_info.game
        is_absurdle = isinstance(game, Absurdle)
        hint = game.get_hint()
        hint_forced = False
        if isinstance(game, Wordle):
            hint, hint_forced = apply_hint_forced(game, hint)
        if not hint.replace("*", "").strip():
            if is_absurdle:
                yield event.plain_result(
                    "所有剩余候选在这些位置上都没有公共字母，继续猜吧～"
                )
            else:
                yield event.plain_result(
                    "还没有猜中任何有效字母，暂时无法生成提示，继续猜吧～"
                )
            return

        img = await asyncio.to_thread(
            render_hint_image, hint, self._styles[_mode_key(game_info.is_daily, is_absurdle)]
        )
        if is_absurdle:
            yield _image_reply(event, img, "🔎 公共字母提示")
        elif hint_forced:
            yield _image_reply(event, img, "🤝 半程援助，加油！")
        else:
            yield _image_reply(event, img)

    @filter.command("stop_game")
    async def cmd_stop(self, event: AstrMessageEvent):
        """强制注销并解密当前游戏面板（仅管理员可用）"""
        if not event.is_admin():
            yield event.plain_result("仅管理员可强制结束游戏。")
            return

        session_id = event.get_session_id()
        game_info = self._games.get(session_id)
        if game_info is None:
            yield event.plain_result("当前没有进行中的战局。")
            return

        if game_info.is_daily:
            game = self._games.pop(session_id).game
            yield event.plain_result(f"今日词汇挑战已被管理员强制结束。\n{game.result}")
            return

        game = self._stop_game(session_id)
        yield event.plain_result(
            f"游戏已被管理员结束。\n{self._build_result_msg(game)}"
        )

    @filter.command("wordcloud", alias={"词云", "wc"})
    async def cmd_wordcloud(self, event: AstrMessageEvent):
        """生成当前会话已猜测单词的词云。"""
        yield await _render_reply(
            event,
            generate_wordcloud,
            self._wordcloud_max_words,
            event.get_session_id(),
            text="☁️ Wordle 词云",
        )

    # ==================== 内部辅助方法 ====================

    def _check_timeout(self, session_id: str, game_info: GameSession) -> Wordle | Absurdle | None:
        """非每日且已超时则结束并返回 game；未超时或每日挑战返回 None。"""
        if game_info.is_daily:
            return None
        if time.time() - game_info.start_ts > self._timeout:
            return self._stop_game(session_id)
        return None

    async def _open_game(
        self,
        event: AstrMessageEvent,
        session_id: str,
        game: Wordle | Absurdle,
        *,
        text: str,
        style_key: str,
        is_daily: bool = False,
        date_key: str = "",
    ):
        """冲突检查→注册对局会话→渲染开局棋盘；已有在局时返回冲突提示。"""
        if session_id in self._games:
            return event.plain_result(GAME_IN_PROGRESS)
        session = GameSession(
            game=game, is_daily=is_daily, date_key=date_key
        )
        if not is_daily:
            session.start_ts = time.time()
            session.umo = event.unified_msg_origin
            session.timer_task = asyncio.create_task(self._timeout_monitor(session_id))
        self._games[session_id] = session
        return await _render_reply(
            event, render_board_image, game, self._styles[style_key], text=text
        )

    async def _resolve_guess(
        self, event, session_id, game_info: GameSession, guess_result, img
    ):
        """按猜词结果收尾（登记每日/记录词云/结束对局）并返回结算回复。"""
        game = game_info.game
        is_daily = game_info.is_daily
        is_absurdle = isinstance(game, Absurdle)
        if guess_result == GuessResult.WIN:
            if is_daily:
                self._end_daily_game(session_id, event.get_sender_id())
            elif is_absurdle:
                await asyncio.to_thread(record_word, game.guessed_words[-1], session_id)
                self._stop_game(session_id)
            else:
                self._stop_game(session_id)
            text = "🎉 卧槽！不愧是你~" if not is_absurdle else "🎉 你逼出了答案！"
            return _image_reply(event, img, f"{text}\n{game.result}")
        if guess_result == GuessResult.LOSS:
            if is_daily:
                self._end_daily_game(session_id, event.get_sender_id())
            else:
                self._stop_game(session_id)
            return _image_reply(event, img, f"❌ 很遗憾，这就是结局.\n{game.result}")
        if isinstance(game, Absurdle):
            return _image_reply(
                event, img, f"✅ 已猜 {len(game.guessed_words)} 次\n候选数： {len(game.candidates)}"
            )
        remaining = game.rows - len(game.guessed_words)
        return _image_reply(event, img, f"✅ 还剩 {remaining} 次机会")

    def _end_daily_game(self, session_id: str, user_id: str) -> Wordle:
        """结束每日挑战：登记该用户今日已挑战，并顺带清理过期记录。"""
        info = self._games.pop(session_id)
        game = info.game
        assert isinstance(game, Wordle)  # 每日局 game 恒为 Wordle（内部不变量）
        self._daily_used[(user_id, info.date_key)] = game.word
        today = _get_daily_date_key(self._daily_reset_hour)
        stale = [k for k in self._daily_used if k[1] != today]
        for k in stale:
            del self._daily_used[k]
        return game

    def _reset_timer(self, session_id: str) -> None:
        """每猜一次刷新超时：取消旧守候任务并重建，避免旧任务误触发。"""
        session = self._games[session_id]
        old_task = session.timer_task
        if old_task is not None and not old_task.done():
            old_task.cancel()
        session.timer_task = asyncio.create_task(self._timeout_monitor(session_id))
        session.start_ts = time.time()

    def _stop_game(self, session_id: str) -> Wordle | Absurdle | None:
        """安全终止指定会话的游戏，并同步注销其关联的计时任务。"""
        if session_id not in self._games:
            return None

        game_info = self._games.pop(session_id)
        game = game_info.game
        timer_task = game_info.timer_task

        if timer_task is not None:
            timer_task.cancel()

        return game

    def _build_result_msg(
        self, game: Wordle | Absurdle | None, timed_out: bool = False
    ) -> str:
        """结算文案：超时/强停时按游戏类型附加已猜信息或谜底。"""
        if game is None:
            return ""
        msg = (
            f"⏳ 猜单词超时（{self._timeout} 秒无操作），游戏结束。"
            if timed_out
            else "游戏已结束。"
        )
        if isinstance(game, Absurdle):
            if game.guessed_words:
                msg += f"\n已猜 {len(game.guessed_words)} 次 · 剩余可能答案 {len(game.candidates)}"
                if game.candidates:
                    example = random.choice(list(game.candidates))
                    msg += f"\n（其中一个可能答案：{example} · {meaning_of(example) or '(?)'}）"
        elif game.guessed_words:
            msg += f"\n{game.result}"
        return msg

    def _send_proactive(self, umo: str, msg: str) -> None:
        """后台独立任务主动发送，回调收尾，不阻塞监控协程。"""
        task = asyncio.create_task(
            self.context.send_message(umo, MessageChain([Comp.Plain(msg)]))
        )
        task.add_done_callback(_log_proactive_result)

    async def _timeout_monitor(self, session_id: str):
        """后台异步守候任务：无操作达到超时时间即自动收尾对局。"""
        try:
            await asyncio.sleep(self._timeout)
            if session_id not in self._games:
                return

            game_info = self._games[session_id]
            umo = game_info.umo

            game = self._stop_game(session_id)
            if game is not None:
                self._send_proactive(umo, self._build_result_msg(game, timed_out=True))

        except asyncio.CancelledError:
            pass
        except Exception as e:  # noqa: BLE001 - 后台守候任务的边界，任何异常都需记录而非崩溃
            logger.error(
                "Wordle 异步计时触发器异常", exc_info=(type(e), e, e.__traceback__)
            )

    async def terminate(self):
        """插件热卸载前的静默清理：取消所有未完成的计时任务。"""
        for game_info in self._games.values():
            task = game_info.timer_task
            if task is not None and not task.done():
                task.cancel()
        self._games.clear()
