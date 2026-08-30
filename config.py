"""插件配置的值域与交叉约束：范围钳制 + 越界日志。"""

from pydantic import BaseModel, Field, field_validator, model_validator

from astrbot.api import logger

_RANGES: dict[str, tuple[float, float]] = {
    "timeout": (5, 1800),
    "max_length": (6, 10),
    "daily_reset_hour": (0, 23),
    "wordcloud_max_words": (10, 200),
    "hint_forced_ratio": (0.0, 1.0),
}


class PluginConfig(BaseModel):
    """插件配置的值域与交叉约束，一次解析替代多处手动钳制。

    webui 侧边滑条旁的输入框可能被手填成超范围值；若用硬性 ge/le 校验会在
    加载时抛 ValidationError 致使插件起不来、配置也改不动。故改为钳制：
    before 阶段逐字段夹回合理区间（越界记 warning），after 阶段处理
    default_length 与 max_length 的交叉依赖。
    范围越界的数值总能加载并被钳回；但类型错误（如非数字）仍会由 pydantic
    抛 ValidationError，可能导致插件加载失败。
    """

    timeout: int = Field(300)
    max_length: int = Field(8)
    default_length: int = Field(5)
    default_dict: str = "CET4"
    daily_reset_hour: int = Field(4)
    wordcloud_max_words: int = Field(50)
    hint_forced_ratio: float = Field(0.5)

    @field_validator(*_RANGES, mode="before")
    @classmethod
    def _clamp_field(cls, v, info):
        """单字段范围钳制：越界记 warning 并修正；非数值交回 pydantic 报错。

        注意用解析后的 num 判断越界，而非 clamped != v——原始值可能是 str，
        直接和 int 比较会误判（如 "300" 会被当成被改过）。
        """
        lo, hi = _RANGES[info.field_name]
        is_int = cls.model_fields[info.field_name].annotation is int
        try:
            num = float(v)
        except (TypeError, ValueError):
            return v  # 类型救不了，交由 pydantic 报错，不越权
        clamped = min(max(num, lo), hi)
        if is_int:
            clamped = int(clamped)
        if num < lo or num > hi:
            logger.warning(
                "Wordle 配置 %s=%s 超出合理范围 %s~%s，已修正为 %s",
                info.field_name,
                v,
                lo,
                hi,
                clamped,
            )
        return clamped

    @model_validator(mode="after")
    def _clamp_after(self):
        """真正的交叉约束：default_length 依赖 max_length（此时两者均已钳好）。"""
        if not (3 <= self.default_length <= self.max_length):
            old = self.default_length
            self.default_length = min(max(self.default_length, 3), self.max_length)
            logger.warning(
                "Wordle 配置 default_length=%s 与 max_length=%s 交叉冲突，已修正为 %s",
                old,
                self.max_length,
                self.default_length,
            )
        return self
