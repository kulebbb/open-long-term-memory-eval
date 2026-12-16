# 记忆快照

每题一个 `<question_id>.tar.gz`，解压后是 `memory/` 目录（open-long-term-memory 框架仓库，无 `.git`），内含 `COMMITS.txt`（提交历史）与 `SNAPSHOT_META.json`（题号、回答标签、记忆文件统计）。这是 LongMemEval-S 合成对话的评测产物，不含评测凭据或 pi 原始事件日志。

解压示例：`tar -xzf <question_id>.tar.gz -C /tmp/memory_view/<question_id>`。
`index.json` 记录每题归档的 SHA-256 与记忆文件数。
