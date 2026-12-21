# LogWeave · 多源日志对时

[English](README.md) · [样例数据](examples/) · [测试](tests/)

LogWeave 是一款无第三方运行时依赖的 Python 命令行工具与库，可把文本、JSONL、gzip 和标准输入中的服务日志整理成可复现的事件时间线。它能按你提供的时钟偏差校正时间，将结果归一化为 UTC，并保留原始记录，便于在终端、脚本和测试中复查。

## 快速开始

需要 Python 3.11 或更高版本。以下命令适用于 Windows PowerShell；项目运行时不需要安装第三方依赖。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install .

# 取一个时间窗口；--to 不包含终点。
logweave examples/worker.txt --from 2026-02-01T08:00:00Z --to 2026-02-01T08:05:00Z --level ERROR,WARN

# 把第 2 路日志向前校正 125 毫秒，再与第 1 路稳定归并。
logweave --merge examples/worker.txt examples/queue.jsonl --shift-ms 2=-125 --format timeline

# 从标准输入筛选记录，输出供其他工具消费的 JSONL。
Get-Content .\examples\worker.txt | logweave --format jsonl --grep 'A17'

# 输出可贴进工单或事故记录的 Markdown 表格。
logweave --merge examples/worker.txt examples/queue.jsonl --shift-ms 2=-125 --format markdown
```

仓库样例中，未校准的队列告警时间是 `08:00:00.305`，晚于请求失败的 `.220`；把第 2 路向前校正 125 毫秒后，告警时间变成 `.180`，早 40 毫秒。**这是在给定偏差假设下得到的先后顺序，不是因果证明。**

带 `.gz` 后缀的文件会按流解压；`-` 表示标准输入。没有时区偏移的时间按 UTC 解释，因此同一条命令在不同机器上会得到相同结果。

## 输入与筛选

- JSONL 每行一个对象；时间字段可用 `timestamp`、`time`、`ts` 或 `@timestamp`，级别字段可用 `level`、`severity` 或 `log_level`，消息字段可用 `message`、`msg` 或 `text`。
- 纯文本记录以 ISO 8601 时间开头，可带方括号及级别。没有新时间戳的行默认作为上一条记录的续行，以保留堆栈；`--no-multiline` 会改为每个物理行一条记录。
- `--from` 包含起点，`--to` 不包含终点。`--level` 接受逗号分隔的级别列表且可重复；`--grep` 对消息或原始记录匹配正则表达式。只使用可信、复杂度可控的正则模式。
- `--include-untimed` 在时间切片中保留无时间戳记录；`--drop-untimed` 则丢弃它们，二者不能同时指定。`--limit` 在筛选后最多输出指定条数。
- `--merge` 要求每个输入源自身已按时间排序，并按输入编号稳定处理同一时间戳。遇到逆序记录会报告文件与行号；由于输出是流式的，报错前可能已经输出部分结果。
- `--shift-ms N=MS` 按输入编号（从 1 开始）应用有符号毫秒偏移，可重复指定；偏移只改变归一化时间，不改写原文。

## 输出与资源行为

`--format` 支持 `text`、`jsonl`、`timeline` 和 `markdown`。Markdown 表格包含 UTC 时间、级别、来源/行号、校正毫秒数和转义后的消息；续行变成 `<br>`，竖线不会破坏表格。`--summary` 将统计写到标准错误。

- 输入按需读取；多源归并只为每个输入保留一条前瞻记录，不会把全部文件载入内存。
- `--max-chars` 默认每条记录最多 2,000,000 个字符；超长物理行或合并后的多行记录会被拒绝。内存消耗仍会随输入源数量和记录长度增加。
- 文件按 UTF-8 读取，无法解码的字节以替代字符显示；gzip 解压错误会转成简洁的命令行错误。
- JSONL 输出中的 `raw` 字段保留原始内容，**不会自动脱敏**；分享前请检查敏感信息。
- LogWeave 只读取本地文件或标准输入，不联网、不调用 shell，也不会执行日志内容或项目代码。使用 `logweave --help` 查看选项，`logweave --version` 查看版本。

## Python API

```python
import re
from logweave import events, merge, parse_time, select, shift

with open("api.log", encoding="utf-8") as api_file, open(
    "queue.log", encoding="utf-8"
) as queue_file:
    api = events(api_file, "api.log")
    queue = shift(events(queue_file, "queue.log"), -125)
    window = select(
        merge(api, queue, drop_untimed=True),
        start=parse_time("2026-02-01T08:00:00Z"),
        end=parse_time("2026-02-01T08:05:00Z"),
        levels=["ERROR", "WARN"],
        pattern=re.compile(r"request-42"),
    )
    for event in window:
        print(event.time, event.message)
```

公开接口包括 `Event`、`LogError`、`events`、`shift`、`merge`、`select` 和 `parse_time`。时钟校正不会改写 `Event.raw`；它只调整归一化后的 `time` 和 `shift_ms`。

## 开发与测试

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
python -m pip wheel --no-deps --no-build-isolation . --wheel-dir dist
```

运行时仅使用 Python 标准库。项目采用 MIT 许可证。
