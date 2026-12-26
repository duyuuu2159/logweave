> **维护地址已变更。** [查看新版源码和文档](https://github.com/duyuuu2159/opensource-lab/blob/main/kits/logweave/README.zh-CN.md) · 本仓库保留原有版本与提交记录。

# LogWeave · 多源日志对时

[English](README.md) · [样例数据](examples/) · [测试](tests/)

LogWeave 是一款无第三方运行时依赖的 Python 命令行工具与库，可把文本、JSONL、gzip 和标准输入中的服务日志整理成可复现的事件时间线。它能按你提供的时钟偏差校正时间，将结果归一化为 UTC，并保留原始记录，便于在终端、脚本和测试中复查。

## 快速开始

需要 Python 3.11 或更高版本，无第三方运行时依赖。

### 免安装试用：确认哪条日志先出现

在仓库根目录打开 PowerShell，运行：

```powershell
$env:PYTHONPATH = "src"
$env:PYTHONUTF8 = "1"
python -m logweave --lang zh-CN --help
python -m logweave --lang zh-CN --merge examples/worker.txt examples/queue.jsonl --shift-ms 2=-125 --level WARN,ERROR --format markdown --summary
```

| 时间（UTC） | 级别 | 来源与行号 | 校正（毫秒） | 消息 |
| --- | --- | --- | ---: | --- |
| 2026-02-01T08:00:00.180000Z | WARN | examples/queue.jsonl:2 | -125 | A17 queue full |
| 2026-02-01T08:00:00.220000Z | ERROR | examples/worker.txt:2-3 | 0 | ERROR request A17 failed<br>  retry exhausted at Worker.send() |

表格写入标准输出；终端还会在标准错误显示 `摘要：共 2 条，有时间戳 2 条，无时间戳 0 条`。校正前，队列告警时间是 `08:00:00.305`，晚于请求失败的 `.220`；把第 2 路向前校正 125 毫秒后，告警时间变成 `.180`，早 40 毫秒。**这是在给定偏差假设下得到的先后顺序，不是因果证明。**

`--lang zh-CN` 切换帮助、Markdown 表头和统计摘要。常见参数或读取错误会给出中文提示，保留原始诊断，方便检索。省略该选项或指定 `--lang en` 使用英文。日志原文、级别、JSONL 字段、时间线内容及退出码不随语言改变。

### 安装后使用短命令

如需长期使用，可在新开的 PowerShell 中执行以下命令。安装后可用 `logweave` 替代 `python -m logweave`。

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
- 普通文件和 gzip 解压后的内容均按 UTF-8 读取，支持文件头 BOM。无法解码的字节会报错，不会悄悄替换；请先核对文件编码并另存为 UTF-8。
- 默认保留 JSONL 的 `raw` 原文，**不会自动脱敏**。需要时可重复使用 `--redact REGEX=REPLACEMENT`。
  若正则本身含 `=`，用 `=>` 分隔，例如 `logweave service.log --redact 'secret=[^ ]+=>[已隐藏]' --format markdown`。
  四种格式都会在筛选后、格式化前对输出的正文和原文脱敏，不改源文件。时间、来源路径和行号仍然可见，请在分享前检查。
- LogWeave 只读取本地文件或标准输入，不联网、不调用 shell，也不会执行日志内容或项目代码。使用 `logweave --help` 查看选项，`logweave --version` 查看版本。

## 排查结果

| 现象 | 检查方法 |
| --- | --- |
| 终端提示找不到 `logweave` | 确认已激活虚拟环境；也可以按上方免安装方法运行。 |
| 时间线为空 | 暂时去掉 `--level` 和 `--grep`，加上 `--summary`，再检查时间窗口与时区。 |
| 合并时报 `missing timestamp` | 按文件名和行号核对记录；确定可以忽略这些事件时才使用 `--drop-untimed`。`--include-untimed` 不适用于合并。 |
| 合并时报 `out of order` | 先检查该来源内部的时间顺序。整路平移不能修复同一来源中的逆序。 |

退出码 `0` 代表运行成功（可能没有匹配项），`1` 表示输出管道断开，`2` 表示参数、读取或数据错误。遇到错误时不要把已输出的部分记录当成完整结果。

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
