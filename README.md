# LongMemEval evaluation of open-long-term-memory

本仓库是对 [open-long-term-memory](https://github.com/kulebbb/open-long-term-memory) 的第三方、可复现评测：让 **pi** 作为 Agent 运行壳，用 **DeepSeek V4.1 Flash（Volcengine Ark，标准版，thinking=high）** 通过框架自带的 write / recall skills 维护 Markdown 长期记忆，在 **LongMemEval-S cleaned 全 500 题**上回答问题，并用 **GLM-5.4（Volcengine Ark）** 按 LongMemEval 官方 yes/no 提示词判分。

> 开源评测仓，不是原项目的 fork；原项目代码以 submodule 固定在 `third_party/open-long-term-memory`。
>
> **这不是官方榜单或 GPT-4o 裁判口径。**
> - 最新 **v1.2.1 全量 500 题对比报告**见 [`results/v1.2.1_full/report_v1.2.1_full.html`](results/v1.2.1_full/report_v1.2.1_full.html)；
> - 历史 **v1.0 基线报告**见 [`report.html`](report.html)。方法与限制写在报告中，必须与分数一起阅读。

## 最新结果：v1.2.1 全量 500 题同口径对比（2026-12-19）

在完全冻结模型、提示词、数据集与裁判口径的前提下，`open-long-term-memory v1.2.1`（`03157e7`，含 PR #8–#12：BM25 检索、`batch` 批量写入及 v1.2.1 校验降摩擦、启动恒定体积、PA 园丁体检、`.git/` 本地增量缓存、Top-1 自动展开、拆词检索与非空命中冷归档 `Tip`）全量 500 题取得 **455/500 = 91.0%，任务平均准确率 92.92%，弃答 25/30 = 83.33%**。较 v1.0 基线（436/500 = 87.2%，任务平均 89.07%）净增 **+19 题 / +3.80 个百分点**（35 题错→对 / 16 题对→错，McNemar 双侧精确检验 **p = 0.0110**，统计显著）。全量 500 题 100% 运行在空闲半价时段，实际总花费 **¥888.24**（预算上限 ¥1,000），**0 条真实越界/泄漏违规**。

| 题型 / 维度 | 题数 | v1.0 (`c6d6e4b`) | v1.2.1 (`03157e7`) | 差值 | 进 / 退 (净) | McNemar p |
|---|---:|---:|---:|---:|---:|---:|
| **总体 (Overall)** | 500 | 436 (87.20%) | **455 (91.00%)** | **+3.80pp** | +35 / -16 (+19) | **0.0110** |
| **任务平均 (Task-Avg)** | 6 类 | 89.07% | **92.92%** | **+3.84pp** | — | — |
| `single-session-assistant` | 56 | 43 (76.79%) | **52 (92.86%)** | **+16.07pp** | +11 / -2 (+9) | **0.0225** |
| `temporal-reasoning` | 133 | 117 (87.97%) | **123 (92.48%)** | +4.51pp | +10 / -4 (+6) | 0.1796 |
| `multi-session` | 133 | 105 (78.95%) | **110 (82.71%)** | +3.76pp | +10 / -5 (+5) | 0.3018 |
| `single-session-user` | 70 | 68 (97.14%) | 68 (97.14%) | 0.00pp | +0 / -0 (0) | 1.0000 |
| `single-session-preference` | 30 | 30 (100.0%) | 30 (100.0%) | 0.00pp | +0 / -0 (0) | 1.0000 |
| `knowledge-update` | 78 | 73 (93.59%) | 72 (92.31%) | -1.28pp | +4 / -5 (-1) | 1.0000 |
| 拒答子集 (`_abs`，横跨 6 类) | 30 | 26 (86.67%) | 25 (83.33%) | -3.33pp | +1 / -2 (-1) | 1.0000 |

- **提分因果归因**：全量净增 +19 题中有 **18 题（94.7%）** 集中来自作答阶段调用了 `memory-ctx.sh query` 的 200 题子集（v1.0 `163/200 = 81.5%` → v1.2.1 `181/200 = 90.5%`，**+9.00 pp**，McNemar **p = 0.00053**）；未调用 `query` 的 300 题基本持平（91.0% → 91.3%，p = 1.0）。显式传入 `--include-sessions` 的 75 题子集从 72.0% 提升至 **85.3%**（+13.33 pp，p = 0.0213）。
- **核心新机制实测**：
  - `memory-write.sh batch`：28,632 次调用，原始一次成功率 **89.61%**，扣除沙箱守卫拦截（817 次）后框架一次成功率 **92.24%**；
  - 冷归档与 L0 恒定体积：500/500 题全部沉淀 `sessions/` 冷归档（均值 39.0 份/题，共 19,493 份），主记忆均值精简至 119.0 份/题（v1.0 为 128.5 份）；`INDEX.md` 均值 5,033 B（最大 6,372 B / 57 行），`moc/radar.md` 恒定 11 行；
  - 检索与缓存：Top-1 自动展开 **237/319（74.3%）**；228 次未传 `--include-sessions` 的合格查询中，**210 次（92.1%，165 题）触发 v1.2.1 新增的非空命中冷归档 `Tip`**（零命中兜底仅 5 次），93/167 题（55.7%）随即跟进检索 `sessions/`；`.git/` 本地增量缓存评测期覆盖 **419/500（83.8%）**，30 仓冷热基准测得纯索引加载加速 **2.09×**（CLI 端到端 1.41×）；
  - 耗时与成本：单会话写入均速从 36.19s 降至 **34.45s（-4.8%）**，实际支付从 ¥1,047.58（有效 500 题）/ ¥1,129.27（总账本）降至 **¥888.24**；按全空闲等单价归一化，v1.0 为 ¥845.84（¥1.69/题），v1.2.1 为 ¥888.24（¥1.78/题，+5.0%）。
- **审计与偏差**：全量 24,367 份事件文件、195,768 次已执行工具调用经 `scripts/audit_leakage.py` 扫描，全程启用 `eval/pi_sandbox_guard.ts` 拦截 1,737 次越界尝试，**0 越界路径、0 `/tmp` 软警告、0 答卷期写操作**；脚本检出的 3 条 `network_command` 告警经逐条核验均为正则误报（2 条系 `batch` 正文里的 `netcat` 笔记，1 条系 `grep` 正则 `\|ssh `）。`001be529` 第 33 段非证据历史与 v1.0 同口径触发 `content_filter` 跳过，其余 2 题偶发空回复已断点续跑补齐，均登记在 [`results/v1.2.1_full/deviations.json`](results/v1.2.1_full/deviations.json)。

### v1.2.1 产物（隔离在 `results/v1.2.1_full/`）

- 独立 HTML 全量对比报告：[`results/v1.2.1_full/report_v1.2.1_full.html`](results/v1.2.1_full/report_v1.2.1_full.html)
- 500 题同题配对 A/B 与新机制遥测汇总：[`results/v1.2.1_full/ab_comparison_full.json`](results/v1.2.1_full/ab_comparison_full.json)（由 [`scripts/analyze_v121_full.py`](scripts/analyze_v121_full.py) 生成）
- 逐题记录与官方聚合：[`results/v1.2.1_full/records.jsonl`](results/v1.2.1_full/records.jsonl)、[`results/v1.2.1_full/summary.json`](results/v1.2.1_full/summary.json)
- 成本、版本、审计与偏差：[`results/v1.2.1_full/cost.json`](results/v1.2.1_full/cost.json)、[`results/v1.2.1_full/manifest.json`](results/v1.2.1_full/manifest.json)、[`results/v1.2.1_full/audit.json`](results/v1.2.1_full/audit.json)、[`results/v1.2.1_full/deviations.json`](results/v1.2.1_full/deviations.json)

---

## 历史基线结果：v1.0（2026-12-16）

**全量 500 题完成并判分：总准确率 436/500 = 87.2%，任务平均准确率 89.07%，弃答 26/30 = 86.67%。实际总花费 ¥1,129.27（增补预算后的总上限 ¥1,200）。**

| 题型 | 题数 | 答对 | 准确率 |
|---|---:|---:|---:|
| single-session-user | 70 | 68 | 97.14% |
| single-session-preference | 30 | 30 | 100% |
| single-session-assistant | 56 | 43 | 76.79% |
| multi-session | 133 | 105 | 78.95% |
| temporal-reasoning | 133 | 117 | 87.97% |
| knowledge-update | 78 | 73 | 93.59% |

- 总准确率按题数平均；任务平均准确率是六个题型各自准确率的等权平均；弃答按 `_abs` 题统计。
- 这是 **pi + open-long-term-memory@c6d6e4b + DeepSeek V4.1 Flash + 本评测自定义 system prompt/评测适配** 的组合成绩，不是框架单独的因果效应，也不能与官方榜或 GPT-4o 裁判的数字直接比较。
- **审计后的最终成绩是 87.2%**。首轮全量是 87.6%，但审计发现 17 道题在写入阶段有越界工具调用（16 道首轮 + 复核发现的 gpt4_f420262d）；这 17 题的旧记录已作废，清空沙箱后在工具级沙箱拦截下整题重跑，最终数字用重跑结果（旧的 87.6% 不能对外使用）。
- 已知疑似标签问题：`gpt4_fe651585`（temporal-reasoning）官方答案为 Alex，但证据（Rachel 的双胞胎 2023 年 3 月将满一岁、Alex 2023 年 1 月领养）更像 Rachel 先成为父母。保留官方判分、不改分，在 `results/analysis.json` 中标记。
- 一处数据/服务偏差：`001be529` 的第 33 段历史（1 段 / 全量 500 题 23,867 段，0.004%；本轮 480 题占 22,919 段）触发火山引擎内容审核，重试仍被拦；该段不是答案证据会话，已从该题记忆写入跳过并记录在 state，题目仍完成回答与判分。
- 第二裁判抽查：对 64 道 GLM 判错题 + 40 道固定随机种子选出的判对题，用 `modelsell/claude-sonnet-5-5` 同一官方提示词重判；104/104 完成，**102/104 = 98.08% 标签一致**，2 处分歧为 `6c49646a`（GLM 对 / Claude 错）与 `gpt4_70e84552_abs`（GLM 错 / Claude 对）。主成绩仍只用 GLM-5.4 标签。

### 产物

- 对外可发布报告：[`report.html`](report.html)
- 逐题记录（题面、标准答案、模型回答、GLM 判分原文、成本）：[`results/records.jsonl`](results/records.jsonl)
- 官方定义聚合：[`results/summary.json`](results/summary.json)；全面分析（指标、成本、错题、审计摘要）：[`results/analysis.json`](results/analysis.json)
- 成本账本汇总：[`results/cost.json`](results/cost.json)；版本/哈希：[`results/manifest.json`](results/manifest.json)
- 工具调用泄漏审计：[`results/audit.json`](results/audit.json)；被作废并重跑之前的记录：[`results/invalidated_before_rerun.json`](results/invalidated_before_rerun.json)
- 第二裁判抽查原文：[`results/judge_audit.json`](results/judge_audit.json)
- 500 题真实记忆仓库快照（每题一个 `.tar.gz`，共约 90 MB）：[`results/memories/index.json`](results/memories/index.json)；说明见 [`results/memories/README.md`](results/memories/README.md)
- 协议偏差与处理记录：[`results/deviations.json`](results/deviations.json)

## 成本（火山引擎官方人民币目录价）

所有费用按 **火山引擎官方人民币单价 × provider 返回的 token usage** 重新核算（不再把网关的 USD 字段当作结算单位）：

| 项目 | 人民币 |
|---|---:|
| 当前评测配置服务成本（DeepSeek 写入/回答 + GLM 判分，500 题，含重试） | ¥1,047.58 |
| 其中写入（ingest） | ¥1,038.29 |
| 其中回答（answer） | ¥7.75 |
| 其中最终 GLM 判分 | ¥1.54 |
| 旧 Claude 裁判（切换前 6 题，已沉没） | ¥4.39 |
| 第二裁判抽查（Claude Sonnet 5.5，104 题，仅稳健性验证） | ¥73.60 |
| 环境探针 / 调试（路由、价格、裁判参数验证） | ¥3.70 |
| **实际总花费** | **¥1,129.27** |
| 本轮预算上限 / 剩余 | ¥1,200 / ¥70.73 |

- 官方价（2026-12-16 查询）：DeepSeek-V4.1-Flash 空闲时段 输入 ¥1 / 缓存命中 ¥0.02 / 输出 ¥4 每百万 token；高峰时段（北京时间周一至周五 09–12、14–18）翻倍为 ¥2 / ¥0.04 / ¥8。GLM-5.4 输入 ¥8 / 缓存命中 ¥2 / 输出 ¥28。旧 modelsell Claude 使用 pi 的 USD 目录价 ×7.2 估算。
- 成本不是账单对账：未计缓存存储（¥0.017/M token/小时）、折扣、代金券；按目录价估算的近似性属于限制。
- 当前配置每题平均 ¥2.10（中位数 ¥1.75，范围 ¥1.29–¥6.60，含峰时与重试）；全量 480 道新题 + 最终重试在 24 并发下实际耗时约 **10.26 小时**（00:56–11:11 北京时间，期间跨过 09:00 后高峰价）。

## 固定版本

| 对象 | 版本 / 标识 |
|---|---|
| open-long-term-memory（v1.2.1 评测 & 当前 submodule pin） | `03157e7c8881a89f6ee919b01322dbdc00aa05ee`（Apache-2.0，含 PR #8–#12） |
| open-long-term-memory（v1.0 基线评测提交） | `c6d6e4bc24e26c3680483c1929cca6e6a0d2f7b5`（MIT；基线结果保留在 `results/` 根目录） |
| LongMemEval | `9e0b455f4ef0e2ab8f2e582289761153549043fc` |
| 数据 | `longmemeval_s_cleaned.json`，SHA-256 `d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442`（500 题） |
| pi | `1.10.0`（`@earendil-works/pi-coding-agent`） |
| 被测模型 | `volcengine/deepseek-v4-1-flash-261017`（pi provider `magpie`），thinking `high` |
| 裁判模型 | `volcengine/glm-5-4-261123`；`reasoning_effort=none`、`max_tokens=128`（官方默认 `max_tokens=10` 会被 reasoning token 吃光而返回空） |

原始大数据集不入库，运行 `sh scripts/fetch_data.sh` 下载校验。`results/records.jsonl` 为审计保留题面、标准答案、模型回答、裁判原文（仓库公开；数据来自 LongMemEval 的合成评测集，不是真实用户数据）。

## 评测口径

每一道题有独立记忆沙箱（`work/sandboxes/<question_id>/memory`），从固定版本上游复制后清空全部示例记忆、重建空索引并初始化本地 git。

1. **写入（ingest）**：按时间顺序逐条把 haystack 会话交给 pi，每个历史会话都在**全新 pi session**（`new_session`）中处理。会话输入只含日期、user/assistant 原文；不含 session id、`has_answer`、标准答案。写什么完全由模型按框架 `write-long-term-memory` skill 与 `SCHEMA.md` 决定；框架脚本生成索引并提交本地 git。
2. **回答（answer）**：写入结束杀掉 pi 进程，再起新 pi 进程 / 新 session，只给当前日期、问题和记忆仓库；要求按 `recall-long-term-memory` skill 渐进查找、不得修改记忆。上下文中没有历史消息、haystack 或标准答案。
3. **判分（judge）**：直接调用裁判模型；提示词由固定版本官方 `src/evaluation/evaluate_qa.py::get_anscheck_prompt` 经 AST 原样提取（六个题型 + abstention 分支）；`temperature=0`；标签规则为官方 `'yes' in response.lower()`；总准确率、分题型、任务平均、弃答按 `print_qa_metrics.py` 定义聚合。

**评测适配**：原 skill 会等人工确认、尝试远端同步/推送；评测 system prompt 只覆盖：合成数据预先授权写入、免确认、仅沙箱内、不联网/不推送。框架 schema、事实取舍规则、“一条事实一个文件”、索引器与提交脚本未改。pi 默认编码助手 system prompt 换成简短评测 prompt；工具 `read,bash,edit,write`，关闭 MCP/扩展/prompt 模板/项目上下文发现，只显式加载两个框架 skill；重跑阶段额外加载 `eval/pi_sandbox_guard.ts` 做工具级拦截。提示词在 `prompts/`。

**裁判切换记录**：最初按确认用 Claude Sonnet 5.5（modelsell）判了 smoke 6 题；运行中切换为 GLM-5.4（Volcengine）。6 道旧标签保存在各题 `judge_history`，用 GLM 重判（原 6/6 一致）；最终成绩全部使用 GLM 标签。旧 Claude 费用仍计入总账。

## 可信度审计与重跑（必须与结果一起读）

1. 首轮全量完成后，`scripts/audit_leakage.py` 扫描全部工具调用参数，发现 17 道题写入阶段有越界调用：16 道在首轮审计发现（最重的是 `gpt4_7a0daae1`：浏览项目/题状态/日志、试图自行重建记忆；`gpt4_468eb063`：读了别题的记忆文件；其余是列 `/Volumes`、通配符 `cd` 探查等），复核又发现 `gpt4_f420262d` 搜索 `/tmp`、`/var/folders`、`$HOME` 找自己的缺失记忆文件。
2. 这 17 道题旧记录全部作废（`results/invalidated_before_rerun.json`），清空沙箱后用 **`eval/pi_sandbox_guard.ts`** 工具级拦截整题重跑：`read`/`write`/`edit` 只允许 cwd 内路径；bash 拒绝外部绝对路径、`..`、HOME/root、外部评测路径 token、网络命令等。重跑阶段共挡下 **46** 次越界调用。最终成绩 87.2% 用重跑后的结果，不使用首轮 87.6%。
3. 最终审计（500 题、24,367 个事件文件、256,006 个有效（未被沙箱拦截）`tool_execution_start`、回答阶段 3,203 次调用）剩余告警 **106** 条：105 条为 `/tmp` 临时草稿路径（54 道未重跑题，含 1 条 write 路径告警与模型 `rm -rf /tmp/x` 清理），1 条为 `/Users/../dev/null` 空设备路径；**没有数据/标准答案/其他题记忆访问，回答阶段无 write/edit、无越界**。`/tmp` 草稿是仍存在的隔离缺口：没有发现读其他题/答案或撞名改写的证据，但这 54 题没有重跑；报告明确披露。
4. 审计是**启发式、基于事件日志与工具参数**的，不是 OS 沙箱或安全证明；guard 只重跑时启用，且不解析 heredoc 内 Python 代码的系统调用。`001be529` 的非证据 filler 会话因内容审核被跳过（1/23,867 段），已披露。
5. 第二裁判抽查 104 题、一致 98.08%（见上）；主口径仍为 GLM-5.4。

## 复现

环境：Python 3.12（标准库）、git、curl、Node.js 22+、pi 1.10.0、可用 `magpie` provider（`~/.pi/agent/models.json` 需有 `volcengine/deepseek-v4-1-flash-261017`、`volcengine/glm-5-4-261123` 及价格；复现 Claude 抽查另需 `modelsell/claude-sonnet-5-5`）。

```bash
git clone --recurse-submodules https://github.com/kulebbb/open-long-term-memory-eval.git
cd open-long-term-memory-eval
sh scripts/fetch_data.sh
python3 -m unittest discover -s tests -v
python3 run_eval.py init
python3 run_eval.py run --split full --workers 24 --keep-going
python3 scripts/analyze_results.py
python3 scripts/audit_leakage.py
python3 scripts/judge_audit.py
python3 scripts/export_memory_snapshots.py
python3 scripts/build_report.py
```

- 断点续跑：每题状态在 `work/questions/<qid>/state.json`；预算耗尽/中断后重跑同一命令会跳过 `complete`、续上写了一半的题。断点语义“至少一次”，在“账本已记/状态未保存”的窄窗口可能重跑会话或重复判分，花费以累计账本为准。
- `--workers` 共用进程内 `BudgetGate`（调用前预留 CNY、每次 assistant 结束后按 stop threshold 决定 abort）；`run` 持有 `work/run.lock` 非阻塞排他锁，禁止两个 run 进程并行。
- 预算上限在 `eval/config.py`：v1.2.1 全量配置为 `BUDGET_CNY=1000`（停止阈值 ¥980；v1.0 基线曾用 ¥1,200 / ¥1,180）；DeepSeek 峰谷价和 GLM 价在 `eval/pricing.py`。预算守卫是 usage 估算的保守护栏，不是计费系统硬上限；异常调用可能拿不到 usage。
- 裁判/提示词变更后运行 `python3 scripts/rejudge_with_current_judge.py` 把旧标签移入 `judge_history` 再正常 `run`。`scripts/analyze_results.py` 依赖 `work/logs/full_run_timing.json`（运行期记录）。
- pi 运行的 stdout 必须缓冲读（`bufsize=-1`）；此前 `bufsize=0` + 保留流式事件会把 Python CPU 打到 300% 以上。`eval/pi_rpc.py` 现在跳过 `message_update`/`tool_execution_update`、不每轮 `get_messages`、只保留工具开始/结束与 assistant 末条消息，事件日志从 ~1.3MB/会话 降到 ~35KB/会话。

## 目录

```
run_eval.py                  CLI: init / run / summarize
eval/                        配置、定价、pi RPC 客户端、沙箱、判分、指标、预算、选题、编排、pi_sandbox_guard.ts
prompts/                     ingest / answer system prompt
tests/                       离线 unittest
scripts/                     fetch_data, audit/analyze/analyze_v121_full/judge_audit/rejudge/export/build_report
results/                     v1.0 基线产物（根目录）与 v1.2.1 全量对比产物（results/v1.2.1_full/）
work/                        gitignored：逐题状态、沙箱、事件、账本、隔离 agent 配置（含本地凭据，永不提交）
third_party/                 固定 commit 的两个 submodule
report.html                  对外可发布中文报告（由 scripts/build_report.py 生成）
templates/report-html.html   报告版式模板（scripts/build_report.py 使用）
LICENSE, NOTICE              Apache-2.0 许可与第三方归属声明
```

## 已知限制

- 裁判是 GLM-5.4，不是官方 GPT-4o；系统提示词和 agent 流程是本评测自定义的；都是不能和官方榜并列的原因。第二裁判抽查也只覆盖 104 题且两裁判都可能有偏差。
- 单次运行、单一模型配置，没有多随机种子重复，没有 prompt/模型消融；重跑会波动。
- 隔离是流程级（全新进程/session、独立目录、提示词约束）+ 事后启发式审计 + 重跑阶段工具拦截，不是 OS 沙箱；54 道未重跑题有 `/tmp` 草稿路径使用；审计无法发现 heredoc 代码或工具内部的所有越界。
- 只有一段非证据 filler 会话被内容审核跳过；其余 23,866 段历史均进入对应题的记忆写入。`001be529` 仍完成回答和判分。
- 成本是官方目录价 ×(provider 返回 usage) 的估算，不是火山账单；不含缓存存储、折扣、代金券；旧 Claude 部分用 USD×7.2。费用上限与停止阈值只对单进程/带锁 run 有效。
- 只统计问答准确率与弃答，不统计检索召回率、延迟或长期漂移；每题记忆文件数（平均约 128 个）只是行为描述，不代表质量。
- 发现至少一道疑似标准答案问题（`gpt4_fe651585`），保留官方判分会低估系统；需 LongMemEval 维护方复核。

## License

本仓库原创代码与文档采用 [Apache License 2.0](LICENSE)。第三方组件与数据归属见 [NOTICE](NOTICE)：LongMemEval（代码与数据）保持 MIT 许可；v1.0 基线使用的 `open-long-term-memory@c6d6e4b` 及 `results/memories/` 快照为 MIT 许可，当前 submodule 指向的 v1.2.1（`03157e7`）为 Apache-2.0 许可。本仓库不是 LongMemEval 或 open-long-term-memory 的官方发布。
