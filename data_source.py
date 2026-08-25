import json
import sqlite3
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageFont
from pydantic import BaseModel, Field
from spellchecker import SpellChecker

from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

data_dir = Path(__file__).resolve().parent / "resources"
fonts_dir = data_dir / "fonts"
words_dir = data_dir / "words"
_DB_PATH = words_dir / "wordle.db"


def _get_data_dir() -> Path:
    return Path(get_astrbot_plugin_data_path()) / "wordle_data"


_CUSTOM_DIR = _get_data_dir() / "custom_dict"

_spell: SpellChecker | None = None


def _get_spell() -> SpellChecker:
    """Lazily load the spell checker dictionary on first legal check."""
    global _spell
    if _spell is None:
        _spell = SpellChecker()
    assert _spell is not None
    return _spell


def _init_db(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS words (dict_name TEXT NOT NULL, word TEXT NOT NULL, meaning TEXT, length INTEGER NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS custom_words (dict_name TEXT NOT NULL, word TEXT NOT NULL, meaning TEXT, length INTEGER NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_dict_len ON words (dict_name, length)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_custom_dict_len ON custom_words (dict_name, length)"
    )


class CustomDictEntry(BaseModel):
    """A single word entry in a custom dictionary JSON file."""

    meaning: str = Field(alias="中释", default="")


def _sync_custom_dicts(conn: sqlite3.Connection) -> None:
    existing = {
        r[0] for r in conn.execute("SELECT DISTINCT dict_name FROM custom_words")
    }
    on_disk = set()
    _CUSTOM_DIR.mkdir(parents=True, exist_ok=True)
    for f in _CUSTOM_DIR.glob("*.json"):
        dict_name = f.stem
        on_disk.add(dict_name)
        if dict_name in existing:
            continue
        data = json.loads(f.read_text(encoding="utf-8"))
        rows = []
        for word, entry in data.items():
            validated = (
                CustomDictEntry.model_validate(entry)
                if isinstance(entry, dict)
                else CustomDictEntry()
            )
            rows.append((dict_name, word, validated.meaning, len(word)))
        conn.executemany("INSERT INTO custom_words VALUES (?,?,?,?)", rows)
    for removed in existing - on_disk:
        conn.execute("DELETE FROM custom_words WHERE dict_name = ?", (removed,))


def _get_conn() -> sqlite3.Connection:
    """轻量连接：仅建库，不同步自定义词典。

    自定义词典的同步只在模块加载（_get_dic_list）时执行一次，
    避免每次开局都全量扫描磁盘目录、解析 JSON。
    """
    conn = sqlite3.connect(str(_DB_PATH))
    conn.row_factory = sqlite3.Row
    _init_db(conn)
    return conn


def _get_conn_with_sync() -> sqlite3.Connection:
    conn = _get_conn()
    _sync_custom_dicts(conn)
    return conn


def _get_dic_list() -> list[str]:
    with _get_conn_with_sync() as conn:
        rows = conn.execute(
            "SELECT DISTINCT dict_name FROM words "
            "UNION SELECT DISTINCT dict_name FROM custom_words ORDER BY dict_name"
        ).fetchall()
    return [r["dict_name"] for r in rows]


_dic_list: list[str] | None = None


def get_dic_list() -> list[str]:
    """惰性加载并缓存可用词典名，避免 import 期副作用。"""
    global _dic_list
    if _dic_list is None:
        _dic_list = _get_dic_list()
    assert _dic_list is not None
    return _dic_list


def legal_word(word: str) -> bool:
    return not _get_spell().unknown((word,))


def random_word(dic_name: str = "CET4", word_length: int = 5) -> tuple[str, str]:
    with _get_conn() as conn:
        for table in ("words", "custom_words"):
            row = conn.execute(
                f"SELECT word, meaning FROM {table} WHERE dict_name = ? AND length = ? ORDER BY RANDOM() LIMIT 1",
                (dic_name, word_length),
            ).fetchone()
            if row:
                return row["word"], row["meaning"]
    raise ValueError(f"词典 {dic_name} 中不存在长度为 {word_length} 的单词")


def save_png(img: Image.Image) -> BytesIO:
    img = img.convert("RGBA")
    output = BytesIO()
    img.save(output, format="png")
    output.seek(0)
    return output


def words_of_length(
    dic_name: str | None = None, word_length: int = 5
) -> list[str]:
    """Absurdle 候选词池：合并全部词典（或仅指定词典）中该长度的单词，按小写去重。"""
    with _get_conn() as conn:
        if dic_name is None:
            rows = conn.execute(
                "SELECT DISTINCT LOWER(word) FROM words WHERE length=? "
                "UNION SELECT DISTINCT LOWER(word) FROM custom_words WHERE length=?",
                (word_length, word_length),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT DISTINCT LOWER(word) FROM words WHERE dict_name=? AND length=? "
                "UNION SELECT DISTINCT LOWER(word) FROM custom_words WHERE dict_name=? AND length=?",
                (dic_name, word_length, dic_name, word_length),
            ).fetchall()
    return sorted(r[0] for r in rows)


def meaning_of(word: str) -> str:
    """跨表取第一个非空释义，供 Absurdle 获胜/结束揭晓。"""
    with _get_conn() as conn:
        for table in ("words", "custom_words"):
            row = conn.execute(
                f"SELECT meaning FROM {table} WHERE LOWER(word)=? "
                "AND meaning IS NOT NULL AND meaning!='' LIMIT 1",
                (word.lower(),),
            ).fetchone()
            if row:
                return row["meaning"]
    return ""


def random_word_all(min_len: int = 3, max_len: int = 8) -> tuple[str, str]:
    """从所有词典中随机选取一个长度在 [min_len, max_len] 区间的单词。

    跨词典按小写去重后再抽样，避免同一单词在多个词典中重复出现导致被抽中概率偏高。
    """
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT word, meaning FROM ("
            "SELECT word, meaning FROM words WHERE length BETWEEN ? AND ? "
            "UNION ALL "
            "SELECT word, meaning FROM custom_words WHERE length BETWEEN ? AND ?"
            ") GROUP BY LOWER(word) ORDER BY RANDOM() LIMIT 1",
            (min_len, max_len, min_len, max_len),
        ).fetchone()
    if row is None:
        raise ValueError(f"所有词典中不存在长度为 {min_len}-{max_len} 的单词")
    return row["word"], row["meaning"]


def load_font(name: str, size: int) -> ImageFont.FreeTypeFont:
    font_path = fonts_dir / name
    return ImageFont.truetype(str(font_path), size, encoding="utf-8")


