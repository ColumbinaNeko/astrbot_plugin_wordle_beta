"""Wordle 棋盘渲染层。"""

from dataclasses import dataclass
from io import BytesIO

from astrbot.api import logger
from PIL import Image, ImageDraw, ImageFont

from .data_source import load_font, save_png
from .engine import Absurdle, Wordle, _pattern


@dataclass(frozen=True)
class BoardStyle:
    """棋盘渲染的尺寸/字体/配色等样式参数，可整块替换（配色必填，其余保留默认）。"""

    correct_color: tuple[int, int, int]
    exist_color: tuple[int, int, int]
    wrong_color: tuple[int, int, int]
    border_color: tuple[int, int, int]
    bg_color: tuple[int, int, int]
    font_color: tuple[int, int, int]
    block_size: tuple[int, int] = (40, 40)
    block_padding: tuple[int, int] = (10, 10)
    padding: tuple[int, int] = (20, 20)
    border_width: int = 2
    font_size: int = 20
    font_name: str = "KarnakPro-Bold.ttf"


# 三种模式的配色键（与 webui 配置 `color_scheme` 的嵌套键一致）
MODE_KEYS: tuple[str, ...] = ("normal", "daily", "absurdle")

# 各模式默认配色：一行三个十六进制颜色，空格分隔，顺序为「正确 包含 错误」
# 边框随错误色、背景/文字锁定默认白，见 build_style。
DEFAULT_COLOR_SCHEME: dict[str, str] = {
    # 经典 NYT 绿 / 黄 / 灰
    "normal": "#86A373 #C6B66D #7B7B7C",
    # 每日模式：青蓝 / 珊瑚 / 灰
    "daily": "#3DA5A0 #E8734A #7B7B7C",
    # Absurdle：紫罗兰 / 琥珀 / 深灰
    "absurdle": "#6D54BE #E8A34A #646464",
}


_HEX = "0123456789abcdefABCDEF"


def _hex_to_rgb(value: str, mode: str | None = None) -> tuple[int, int, int]:
    """解析 #RRGGBB 为 RGB 三元组；非法输入回退灰色并记 warning。"""
    s = str(value).lstrip("#")
    if len(s) != 6 or not all(c in _HEX for c in s):
        logger.warning(
            "Wordle 配色[%s] %r 非法：应为 #RRGGBB 六位十六进制颜色，已回退为灰色。",
            mode,
            value,
        )
        return 123, 123, 124
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def _extract_three(v, mode: str | None = None) -> list[str]:
    """归一化为三个颜色值：三个 hex（正确/包含/错误），兼容旧格式 dict，缺位用灰补齐。"""
    if isinstance(v, dict):
        return [
            str(v.get(k, "#7B7B7C"))
            for k in ("correct_color", "exist_color", "wrong_color")
        ]
    if isinstance(v, str):
        parts = str(v).split()
        if len(parts) != 3:
            logger.warning(
                "Wordle 配色[%s] %r 应包含 3 个颜色（正确/包含/错误），当前 %d 个，缺失用灰色补齐。",
                mode,
                v,
                len(parts),
            )
        return (parts + ["#7B7B7C"] * 3)[:3]
    logger.warning(
        "Wordle 配色[%s] %r 格式非法：应为 dict 或『颜色1 颜色2 颜色3』字符串，已回退默认灰色。",
        mode,
        type(v).__name__,
    )
    return ["#7B7B7C", "#7B7B7C", "#7B7B7C"]


def build_style(mode: str, scheme: dict | None = None) -> BoardStyle:
    """按模式+配色组装 BoardStyle；缺配置回退该模式默认色（边框随错误色，背景/文字锁定白）。"""
    raw = (scheme or {}).get(mode, DEFAULT_COLOR_SCHEME[mode])
    correct, exist, wrong = (_hex_to_rgb(c, mode) for c in _extract_three(raw, mode))
    return BoardStyle(
        correct_color=correct,
        exist_color=exist,
        wrong_color=wrong,
        border_color=wrong,
        bg_color=(255, 255, 255),
        font_color=(255, 255, 255),
    )


# 字体按 (font_name, font_size) 缓存，避免重复加载
_fonts: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def _get_font(style: BoardStyle) -> ImageFont.FreeTypeFont:
    """按 (font_name, font_size) 缓存字体。"""
    key = (style.font_name, style.font_size)
    if key not in _fonts:
        _fonts[key] = load_font(*key)
    return _fonts[key]


def _feedback_color(style: BoardStyle, code: int) -> tuple[int, int, int]:
    """按 pattern 码取反馈色：0=正确 1=存在 2=错误。"""
    return (style.correct_color, style.exist_color, style.wrong_color)[code]


def _draw_block(
    color: tuple[int, int, int],
    letter: str,
    font: ImageFont.FreeTypeFont,
    style: BoardStyle,
) -> Image.Image:
    block = Image.new("RGB", style.block_size, style.border_color)
    inner_w = style.block_size[0] - style.border_width * 2
    inner_h = style.block_size[1] - style.border_width * 2
    inner = Image.new("RGB", (inner_w, inner_h), color)
    block.paste(inner, (style.border_width, style.border_width))

    if letter:
        letter_upper = letter.upper()
        draw = ImageDraw.Draw(block)
        bbox = font.getbbox(letter_upper)
        x = (style.block_size[0] - bbox[2]) / 2
        y = (style.block_size[1] - bbox[3]) / 2
        draw.text((x, y), letter_upper, font=font, fill=style.font_color)
    return block


def _render_board(
    blocks_rows: list[list[Image.Image]],
    window: int | None,
    style: BoardStyle,
) -> BytesIO:
    """把方块行粘贴到棋盘。window 非空且行数超限时只取最后 window 行（滑动窗口）。"""
    rows = blocks_rows
    if not rows:
        return save_png(Image.new("RGB", (1, 1), style.bg_color))
    if window is not None and len(rows) > window:
        rows = rows[-window:]
    length = len(rows[0])
    board_w = (
        length * style.block_size[0]
        + (length - 1) * style.block_padding[0]
        + 2 * style.padding[0]
    )
    board_h = (
        len(rows) * style.block_size[1]
        + (len(rows) - 1) * style.block_padding[1]
        + 2 * style.padding[1]
    )
    board = Image.new("RGB", (board_w, board_h), style.bg_color)

    for row, blocks in enumerate(rows):
        for col, block in enumerate(blocks):
            x = style.padding[0] + (style.block_size[0] + style.block_padding[0]) * col
            y = style.padding[1] + (style.block_size[1] + style.block_padding[1]) * row
            board.paste(block, (x, y))

    return save_png(board)


def render_wordle_board(
    game: Wordle, style: BoardStyle, window: int | None = None
) -> BytesIO:
    """绘制完整猜词棋盘，window 非空时滑动窗口截断；已猜行按 _pattern 上色。"""
    font = _get_font(style)
    blocks_rows: list[list[Image.Image]] = []
    for row in range(game.rows):
        if row < len(game.guessed_words):
            guessed = game.guessed_words[row]
            pat = _pattern(guessed, game.word_lower)
            blocks = [
                _draw_block(
                    _feedback_color(style, pat[i]),
                    guessed[i],
                    font,
                    style,
                )
                for i in range(game.length)
            ]
        else:
            blocks = [
                _draw_block(style.bg_color, "", font, style) for _ in range(game.length)
            ]
        blocks_rows.append(blocks)

    return _render_board(blocks_rows, window, style)


def render_absurdle_board(
    game: Absurdle, style: BoardStyle, window: int | None = None
) -> BytesIO:
    """按已存 pattern 上色，随猜测数生长；默认窗口 length+1 行，超出滚动显示最近行。"""
    if window is None:
        window = game.length + 1
    font = _get_font(style)
    blocks_rows: list[list[Image.Image]] = []
    for row, guessed_word in enumerate(game.guessed_words):
        pat = game.patterns[row]
        blocks = [
            _draw_block(
                _feedback_color(style, pat[i]),
                guessed_word[i],
                font,
                style,
            )
            for i in range(game.length)
        ]
        blocks_rows.append(blocks)
    if not blocks_rows:
        # 开局空棋盘：渲染一行空白方块占位，避免 _render_board 索引越界
        blocks_rows = [
            [_draw_block(style.bg_color, "", font, style) for _ in range(game.length)]
        ]
    return _render_board(blocks_rows, window, style)


def render_hint(hint: str, style: BoardStyle) -> BytesIO:
    """绘制提示行：已揭晓字母用 correct_color 上色，'*' 用背景色。"""
    font = _get_font(style)
    length = len(hint)
    board_w = (
        length * style.block_size[0]
        + (length - 1) * style.block_padding[0]
        + 2 * style.padding[0]
    )
    board_h = style.block_size[1] + 2 * style.padding[1]
    board = Image.new("RGB", (board_w, board_h), style.bg_color)

    for i, ch in enumerate(hint):
        letter = "" if ch == "*" else ch
        color = style.correct_color if letter else style.bg_color
        x = style.padding[0] + (style.block_size[0] + style.block_padding[0]) * i
        y = style.padding[1]
        board.paste(_draw_block(color, letter, font, style), (x, y))
    return save_png(board)


def render_board_image(game: Wordle | Absurdle, style: BoardStyle) -> BytesIO:
    """按注入样式渲染完整棋盘（Wordle / Absurdle 共用）。"""
    if isinstance(game, Absurdle):
        return render_absurdle_board(game, style)
    return render_wordle_board(game, style)


def render_hint_image(hint: str, style: BoardStyle) -> BytesIO:
    """按注入样式渲染提示行。"""
    return render_hint(hint, style)
