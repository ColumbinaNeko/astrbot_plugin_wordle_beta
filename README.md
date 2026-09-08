# Wordle 猜单词游戏 🎯

AstrBot 群聊多人 Wordle 插件，支持彩色图片棋盘反馈、每日挑战和词云统计。

![玩法示例](https://raw.githubusercontent.com/ColumbinaNeko/astrbot_plugin_wordle_beta/master/example.jpg)

## 玩法

两种模式都可用 `/guess` 提交猜测、`/hint` 获取提示，其余规则各自有别。

### 经典 Wordle 模式

每次猜测以图片反馈，颜色与经典 Wordle 一致（绿=位置正确 / 黄=字母存在 / 灰=不存在），每日模式改用青蓝/珊瑚配色。

- **自定义词典**：内置 CET4、CET6、TOEFL、IELTS 等词典，也支持外部自定义
  - 在 `wordle_data/custom_dict/` 放入 JSON 文件，文件名即词典名，内容为单词与释义的映射：
    ```json
    {"apple": {"中释": "苹果"}, "grape": {"中释": "葡萄"}}
    ```
  - 启动时自动扫描加载，之后用 `/wordle -d <文件名>` 调用
- **半程援助**：猜测到一定程度未定位到任何正确字母时，`/hint` 可随机亮出一个该位置的正确字母
- **每日挑战**：每天每用户以 `/dailyword` 限玩一次（默认 UTC+8 凌晨 4:00 刷新）

### Absurdle 对抗模式

不预设答案，每次猜测后保留对玩家最不利的候选子集，直到把候选集逼成 `{你的猜测}` 才算获胜。

- **难度**：`easy|normal|hard`（默认 `normal`）
- **候选词池**：合并全部内置与自定义词典中该长度的单词（小写去重）
- **滑动窗口**：棋盘固定显示 `长度+1` 行，超出后滚动展示最近行
- **公共字母提示**：`/hint` 亮出所有候选在相同位置上的唯一字母

## 指令列表

参数可组合使用，如 `/wordle -l 6 -d TOEFL`。


| 主指令            | 别名      | 子指令/参数    | 说明            | 例子                  |
|----------------|---------|-----------|---------------|---------------------|
| `/wordle`      | 猜词、wd   | （无）       | 快速来一局         | `/wordle`           |
|                |         | `-l <长度>` | 可选，默认 5       | `/wordle -l 6`      |
|                |         | `-d <词典>` | 可选，默认`CET4`   | `/wordle -d TOEFL`  |
| `/wordle help` | —       | —         | （独立）输出帮助      | `/wordle help`      |
| `/absurdle`    | wd_a    | （无）       | 对抗式无限猜词       | `/absurdle`         |
|                |         | `-l <长度>` | 可选，默认 5       | `/absurdle -l 6`    |
|                |         | `-s <难度>` | 可选，默认`normal` | `/absurdle -s hard` |
| `/dailyword`   | 今日词汇、dw | （无）       | 每日挑战，每人每天一次   | `/dailyword`        |
|                |         | `reset`   | （管理）重置今日进度    | `/dailyword reset`  |
| `/guess`       | g       | `<单词>`    | 提交猜测          | `/guess apple`      |
| `/hint`        | —       | —         | 获取棋盘提示        | `/hint`             |
| `/stop_game`   | —       | —         | （管理）强制结束      | `/stop_game`        |
| `/wordcloud`   | 词云、wc   | —         | 生成词云图         | `/wordcloud`        |

## 配置

插件通过 `_conf_schema.json` 声明配置项，可在 AstrBot 管理面板可视化调整：


| 配置项                   | 类型     | 默认值  | 说明              |
|-----------------------|--------|------|-----------------|
| `timeout`             | int    | 300  | 普通局无操作超时秒数      |
| `default_length`      | int    | 5    | 默认单词长度          |
| `default_dict`        | string | CET4 | 默认词典            |
| `max_length`          | int    | 8    | 单词最大长度（6~10）    |
| `daily_reset_hour`    | int    | 4    | 每日挑战重置时间（UTC+8） |
| `wordcloud_max_words` | int    | 50   | 词云最大单词数         |
| `hint_forced_ratio`   | float  | 0.5  | 半程援助触发阈值        |
| `color_scheme`        | object | 内置三套 | 三模式配色（正确/包含/错误） |

## 依赖

- `numpy >= 1.20` — 词云数组运算
- `Pillow >= 10.0.0` — 图片渲染
- `pydantic >= 2.0` — 数据模型校验
- `pyspellchecker >= 0.8.0` — 拼写校验
- `wordcloud >= 1.9` — 词云生成

## 技术说明

- 拼写校验基于 pyspellchecker 的 `en` 语料库（约 49K 词），词云以 Twitter Logo 为遮罩
- 词典数据存于 SQLite，支持热加载自定义词典
- 跨词典随机抽词按单词去重，保证抽中概率均等

## 更新日志

版本更新记录见 [CHANGELOG.md](CHANGELOG.md)。

## 致谢

词库与棋盘卡片风格参考 [nonebot-plugin-wordle](https://github.com/noneplugin/nonebot-plugin-wordle) 项目。

## 许可证

MIT
