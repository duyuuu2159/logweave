# LogWeave · 多源日志对时

两个服务相差 125 毫秒，队列满是在请求失败之前还是之后？LogWeave 接受你提供的时钟偏差，归一化到 UTC，把不同格式的服务日志按时间归并。只在本地读文件或标准输入。

## 跑一次仓库里的样例

需要 Python 3.11 或更高版本，无第三方运行时依赖。在仓库根目录运行：

~~~powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install .
.\.venv\Scripts\logweave.exe --merge examples/worker.txt examples/queue.jsonl --shift-ms 2=-125 --format timeline
~~~

未校准时，第二路的队列告警时间是 `08:00:00.305`，看起来晚于请求失败的 `.220`。输入 `2=-125` 后，告警时间变成 `.180`，比失败早 40 毫秒。这个顺序只在给出的偏差假设下成立，不代表已证明因果。原始文本及续行仍会保留。

## 常见任务

- 同时支持纯文本、JSONL、gzip（后缀 `.gz`）和标准输入 `-`。无时区的日期时间按 UTC 解释。
- `--from` 包含起点，`--to` 不含终点。`--level ERROR,WARN` 可与 `--grep A17` 一起使用。正则表达式请使用自己信任的模式。
- `--merge` 假定每一路已排序，按输入编号稳定打破相同时间的平局。遇到逆序会报错；输出是流式的，错误前可能已有部分输出。
- 默认把没有新时间戳的后续行视为堆栈续行；`--no-multiline` 改成每物理行一个事件。`--drop-untimed` 可以丢弃没有时间的记录。
- 默认情况下 `--format jsonl` 保留 `raw` 文件原文，**不脱敏**；启用 `--redact` 时只处理输出副本，源文件不变。分享前请检查内容。`--summary` 把统计写到标准错误。
- 可重复使用 `--redact REGEX=REPLACEMENT` 在输出时脱敏；若正则本身含 `=`，使用
  `REGEX=>REPLACEMENT`，例如 `--redact 'secret=[^ ]+=>[REDACTED]'` 可替换整个键值片段。
  只修改输出的正文/raw 文本，不改源文件或时间、来源、行号等元数据。
- `--max-chars` 默认每条最多 2,000,000 字符。内存消耗还取决于并发输入数和每条记录的长度。

## 开发

~~~powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
~~~

详见 [Python API 与格式说明](README.md)。MIT 许可证。
