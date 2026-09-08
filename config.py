"""插件配置的值域与交叉约束。"""

import copy

from pydantic import BaseModel, Field, field_validator, model_validator

from astrbot.api import logger

from .render import DEFAULT_COLOR_SCHEME

_RANGES: dict[str, tuple[float, float]] = {
    "timeout": (5, 1800),
    "max_length": (6, 10),
    "daily_reset_hour": (0, 23),
    "wordcloud_max_words": (10, 200),
    "hint_forced_ratio": (0.0, 1.0),
}


class PluginConfig(BaseModel):
    """插件配置的值域与交叉约束（钳制而非校验，避免越界值致插件加载失败）。"""

    timeout: int = Field(300)
    max_length: int = Field(8)
    default_length: int = Field(5)
    default_dict: str = "CET4"
    daily_reset_hour: int = Field(4)
    wordcloud_max_words: int = Field(50)
    hint_forced_ratio: float = Field(0.5)
    color_scheme: dict = Field(default_factory=lambda: copy.deepcopy(DEFAULT_COLOR_SCHEME))

    @field_validator("color_scheme", mode="before")
    @classmethod
    def _color_scheme_default(cls, v):
        """非 dict（webui 误存字符串等）则回退默认，缺键合并交给 render.build_style。"""
        if not isinstance(v, dict):
            return copy.deepcopy(DEFAULT_COLOR_SCHEME)
        return v

    @field_validator(*_RANGES, mode="before")
    @classmethod
    def _clamp_field(cls, v, info):
        """单字段范围钳制：越界记 warning 并修正；非数值交回 pydantic 报错。"""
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
