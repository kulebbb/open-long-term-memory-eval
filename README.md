# LongMemEval Evaluation of `open-long-term-memory`

[![v1.2.1 Overall](https://img.shields.io/static/v1?label=v1.2.1%20Overall&message=91.0%25%20%28455%2F500%29&color=059669&style=flat-square)](#最新评测结果v121-全量-500-题2026-12-19)
[![vs v1.0](https://img.shields.io/static/v1?label=vs%20v1.0&message=%2B3.80pp%20%28p%3D0.011%29&color=0d9488&style=flat-square)](#最新评测结果v121-全量-500-题2026-12-19)
[![Task-Avg](https://img.shields.io/static/v1?label=Task-Avg&message=92.92%25&color=0f766e&style=flat-square)](#最新评测结果v121-全量-500-题2026-12-19)
[![Dataset](https://img.shields.io/static/v1?label=LongMemEval-S&message=500%20Questions&color=334155&style=flat-square)](#固定版本)
[![Cost](https://img.shields.io/static/v1?label=Full%20500%20Cost&message=%C2%A5888.24&color=475569&style=flat-square)](#成本对比火山引擎官方人民币目录价)
[![Audit](https://img.shields.io/static/v1?label=Leakage%20Audit&message=0%20Violations&color=16a34a&style=flat-square)](#可信度审计与偏差记录)
[![License](https://img.shields.io/static/v1?label=License&message=Apache-2.0&color=2563eb&style=flat-square)](#license)

本仓库是对 [open-long-term-memory](https://github.com/kulebbb/open-long-term-memory) 的**第三方、可复现全量评测**（原项目代码以 submodule 固定在 `third_party/open-long-term-memory`，非 fork）：使用 **pi** 作为 Agent 运行壳、**DeepSeek V4.1 Flash（Volcengine Ark，标准版，thinking=high）** 通过框架自带的 `write` / `recall` skills 维护 Markdown 长期记忆，在 **LongMemEval-S cleaned 全 500 题**上作答，并由 **GLM-5.4（Volcengine Ark）** 按 LongMemEval 官方 yes/no 提示词判分。

> [!IMPORTANT]
> **口径声明**：这不是 LongMemEval 官方榜单或 GPT-4o 裁判口径，测得的是「`pi` + `open-long-term-memory` + `DeepSeek V4.1 Flash` + 本仓评测适配」的组合表现，**请务必与[评测口径](#评测口径)和[已知限制](#已知限制)一起阅读**。

---

## 最新评测结果：v1.2.1 全量 500 题（2026-12-19）

在完全冻结模型、提示词、数据集与裁判口径的前提下，`open-long-term-memory v1.2.1`（`03157e7`，含 PR #8–#12：BM25 检索、`batch` 批量写入及校验降摩擦、启动恒定体积、PA 园丁体检、`.git/` 本地增量缓存、Top-1 自动展开、拆词检索与非空命中冷归档 `Tip`）取得 **91.00%（455/500）**，较 v1.0 基线净增 **+19 题（+3.80 pp，McNemar 双侧精确检验 p = 0.0110，统计显著）**。

| 总准确率 (Overall) | 任务平均 (Task-Avg) | 拒答准确率 (`_abs`) | 全量 500 题花费 | 沙箱泄漏审计 |
| :---: | :---: | :---: | :---: | :---: |
| **91.00%** (455/500)<br><sub>较 v1.0 **+3.80 pp** · p = 0.0110</sub> | **92.92%** (6 类等权)<br><sub>较 v1.0 **+3.84 pp**</sub> | **83.33%** (25/30)<br><sub>较 v1.0 -3.33 pp · p = 1.0</sub> | **¥888.24** (¥1.78/题)<br><sub>100% 空闲半价 · 预算 ¥1,000</sub> | **0 真实违规**<br><sub>全程工具级拦截 1,737 次</sub> |

![LongMemEval-S 500-question benchmark comparison: v1.0 vs v1.2.1](https://raw.githubusercontent.com/kulebbb/open-long-term-memory-eval/main/docs/v1.2.1-benchmark.svg)

### 分题型同口径配对对比（v1.0 vs v1.2.1）

| 题型 / 维度 | 题数 | v1.0 (`c6d6e4b`) | v1.2.1 (`03157e7`) | 差值 | 进 / 退 (净) | McNemar p |
|---|---:|---:|---:|---:|---:|---:|
| **总体 (Overall)** | 500 | 436 (87.20%) | **455 (91.00%)** | **+3.80pp** | +35 / -16 (+19) | **0.0110** |
| **任务平均 (Task-Avg)** | 6 类 | 89.07% | **92.92%** | **+3.84pp** | — | — |
| `single-session-assistant` | 56 | 43 (76.79%) | **52 (92.86%)** | **+16.07pp** | +11 / -2 (+9) | **0.0225** |
| `temporal-reasoning` | 133 | 117 (87.97%) | **123 (92.48%)** | +4.51pp | +10 / -4 (+6) | 0.1796 |
| `multi-session` | 133 | 105 (78.95%) | **110 (82.71%)** | +3.76pp | +10 / -5 (+5) | 0.3018 |
| `single-session-user` | 70 | 68 (97.14%) | 68 (97.14%) | 0.00pp | +0 / -0 (0) | 1.0000 |
| `single-session-preference` | 30 | 30 (100.00%) | 30 (100.00%) | 0.00pp | +0 / -0 (0) | 1.0000 |
| `knowledge-update` | 78 | 73 (93.59%) | 72 (92.31%) | -1.28pp | +4 / -5 (-1) | 1.0000 |
| 拒答子集 (`_abs`，横跨 6 类) | 30 | 26 (86.67%) | 25 (83.33%) | -3.33pp | +1 / -2 (-1) | 1.0000 |

> [!TIP]
> **完整可视化对比报告**：[`results/v1.2.1_full/report_v1.2.1_full.html`](results/v1.2.1_full/report_v1.2.1_full.html)（注：在 GitHub 页面直接点击会显示 HTML 源码，建议 clone 或下载后用本地浏览器打开查看交互图表与逐题案例）。

### 为什么涨分：因果归因与核心机制实测

| 维度 | 核心实测数据 | 意义 |
|---|---|---|
| **提分因果定位** | 净增 +19 题中有 **18 题（94.7%）** 来自作答期调用 `memory-ctx.sh query` 的 200 题子集：`81.5% → 90.5%`（**+9.00 pp**，McNemar **p = 0.00053**）；未调用 `query` 的 300 题持平（`91.0% → 91.3%`，p = 1.0）。显式传入 `--include-sessions` 的 75 题从 `72.0%` 升至 **`85.3%`**（+13.33 pp，p = 0.0213）。 | 涨分几乎全部由新检索与冷归档召回机制直接驱动，而非随机波动。 |
| **批量写入 (`batch`)** | `memory-write.sh batch` 调用 28,632 次，原始一次成功率 **89.61%**；扣除沙箱守卫拦截（817 次）后框架一次成功率 **92.24%**；单会话写入均速从 36.19s 降至 **34.45s（-4.8%）**。 | 写入摩擦显著下降、吞吐加快。 |
| **冷归档与启动体积** | **500/500 题**全部沉淀 `sessions/` 冷归档（均值 39.0 份/题，共 19,493 份），主记忆精简至 **119.0 份/题**（v1.0 为 128.5 份）；`INDEX.md` 均值 5,033 B（最大 6,372 B / 57 行），`moc/radar.md` 恒定 11 行。 | 既保住了长尾细节，又锁死了启动上下文体积。 |
| **检索展开与增量缓存** | Top-1 自动展开 **237/319（74.3%）**；228 次未传 `--include-sessions` 的合格查询中 **210 次（92.1%，165 题）** 触发非空命中冷归档 `Tip`（零命中兜底仅 5 次），93/167 题（55.7%）随即跟进查 `sessions/`；`.git/` 增量缓存覆盖 **419/500（83.8%）**，30 仓基准测得纯索引加载提速 **2.09×**（CLI 端到端 1.41×）。 | 减少模型漏查冷记忆的盲区，并显著加速本地检索。 |

### v1.2.1 产物索引（隔离在 `results/v1.2.1_full/`）

- 独立 HTML 全量对比报告：[`results/v1.2.1_full/report_v1.2.1_full.html`](results/v1.2.1_full/report_v1.2.1_full.html)
- 500 题配对 A/B 与遥测汇总：[`results/v1.2.1_full/ab_comparison_full.json`](results/v1.2.1_full/ab_comparison_full.json)（由 [`scripts/analyze_v121_full.py`](scripts/analyze_v121_full.py) 生成）
- 逐题记录与官方聚合：[`results/v1.2.1_full/records.jsonl`](results/v1.2.1_full/records.jsonl)、[`results/v1.2.1_full/summary.json`](results/v1.2.1_full/summary.json)
- 成本、版本、审计与偏差：[`results/v1.2.1_full/cost.json`](results/v1.2.1_full/cost.json)、[`results/v1.2.1_full/manifest.json`](results/v1.2.1_full/manifest.json)、[`results/v1.2.1_full/audit.json`](results/v1.2.1_full/audit.json)、[`results/v1.2.1_full/deviations.json`](results/v1.2.1_full/deviations.json)

---

## 成本对比（火山引擎官方人民币目录价）

所有费用按 **火山引擎官方人民币单价 × provider 返回的 token usage** 核算（未计缓存存储 ¥0.017/M token/小时、折扣或代金券，非账单对账）。

| 成本分项 | v1.2.1 全量 500 题（最新） | v1.0 基线 500 题（历史） | 说明 |
|---|---:|---:|---|
| 写入（ingest） | **¥880.20** | ¥1,038.29 | v1.2.1 全程 100% 空闲半价；v1.0 跨过 09:00 高峰双倍价 |
| 回答（answer） | **¥6.58** | ¥7.75 | 500 题独立作答 |
| 最终 GLM 判分（judge） | **¥1.45** | ¥1.54 | 500 题官方提示词判分 |
| **有效 500 题配置成本** | **¥888.24**（¥1.78/题） | ¥1,047.58（¥2.10/题） | 含重试 |
| 等单价归一化（全空闲口径） | **¥888.24**（¥1.78/题） | ¥845.84（¥1.69/题） | 同单价下 v1.2.1 多 +5.0%（因多沉淀冷归档） |
| 历史沉没 / 附加验证项 | ¥0.00 | ¥81.69 | v1.0 含旧 Claude 裁判 ¥4.39 + 104 题第二裁判抽查 ¥73.60 + 探针 ¥3.70 |
| **账本实际总花费** | **¥888.24**（上限 ¥1,000） | ¥1,129.27（上限 ¥1,200） | — |

- 官方目录价（2026-12-16 查询）：DeepSeek-V4.1-Flash 空闲时段 输入 ¥1 / 缓存命中 ¥0.02 / 输出 ¥4（每百万 token），高峰时段（北京时间周一至周五 09–12、14–18）翻倍为 ¥2 / ¥0.04 / ¥8；GLM-5.4 固定 ¥8 / ¥2 / ¥28；v1.0 中旧 `modelsell` Claude 裁判与抽查部分按 pi 的 USD 目录价 × 7.2 估算。

---

## 历史基线归档：v1.0（2026-12-16）

<details>
<summary>展开查看 v1.0 基线完整分题型结果（87.2% / 436/500）、17 题审计重跑、第二裁判抽查与产物清单</summary>

**全量 500 题完成并判分：总准确率 436/500 = 87.20%，任务平均准确率 89.07%，拒答 26/30 = 86.67%。实际总花费 ¥1,129.27（预算上限 ¥1,200）；24 并发下主跑耗时约 10.26 小时（00:56–11:11 北京时间）。**

| 题型 | 题数 | 答对 | 准确率 |
|---|---:|---:|---:|
| `single-session-user` | 70 | 68 | 97.14% |
| `single-session-preference` | 30 | 30 | 100.00% |
| `single-session-assistant` | 56 | 43 | 76.79% |
| `multi-session` | 133 | 105 | 78.95% |
| `temporal-reasoning` | 133 | 117 | 87.97% |
| `knowledge-update` | 78 | 73 | 93.59% |

- **审计与重跑**：首轮全量是 87.6%，但 `scripts/audit_leakage.py` 发现 17 题在写入阶段有越界调用（16 道首轮 + 复核发现的 `gpt4_f420262d`；最重为 `gpt4_7a0daae1` 浏览项目状态/日志、`gpt4_468eb063` 读了别题记忆）。这 17 题旧记录全部作废（[`results/invalidated_before_rerun.json`](results/invalidated_before_rerun.json)），清空沙箱后在 `eval/pi_sandbox_guard.ts` 拦截下整题重跑（挡下 46 次越界调用），最终使用重跑结果 **87.2%**（旧 87.6% 不可对外使用）。重跑后 54 道未重跑题仍残留 105 条 `/tmp` 临时草稿告警与 1 条空设备路径告警（无他题或答案访问）。
- **第二裁判稳健性抽查**：对 v1.0 的 64 道 GLM 判错题 + 40 道固定随机种子判对题，用 `modelsell/claude-sonnet-5-5` 同一官方提示词重判，104/104 完成，**102/104 = 98.08% 标签一致**（2 处分歧：`6c49646a` GLM 对 / Claude 错，`gpt4_70e84552_abs` GLM 错 / Claude 对）。主成绩仍只用 GLM-5.4 标签。
- **裁判切换记录**：smoke 阶段前 6 题曾用 Claude Sonnet 5.5 判分，运行中切换为 GLM-5.4 并重判（原 6/6 一致），旧标签保留在各题 `judge_history`。
- **v1.0 产物（位于根目录与 `results/` 顶层）**：
  - 历史 HTML 报告：[`report.html`](report.html)（下载后本地浏览器打开）
  - 逐题记录与汇总：[`results/records.jsonl`](results/records.jsonl)、[`results/summary.json`](results/summary.json)、[`results/analysis.json`](results/analysis.json)
  - 成本、版本与偏差：[`results/cost.json`](results/cost.json)、[`results/manifest.json`](results/manifest.json)、[`results/deviations.json`](results/deviations.json)
  - 审计与第二裁判：[`results/audit.json`](results/audit.json)、[`results/invalidated_before_rerun.json`](results/invalidated_before_rerun.json)、[`results/judge_audit.json`](results/judge_audit.json)
  - 500 题真实记忆仓库快照（每题 `.tar.gz`，共约 90 MB）：[`results/memories/index.json`](results/memories/index.json)（说明见 [`results/memories/README.md`](results/memories/README.md)）

</details>

---

## 固定版本

| 对象 | 版本 / 标识 |
|---|---|
| `open-long-term-memory`（v1.2.1 评测 & 当前 submodule pin） | `03157e7c8881a89f6ee919b01322dbdc00aa05ee`（Apache-2.0，含 PR #8–#12） |
| `open-long-term-memory`（v1.0 基线评测提交） | `c6d6e4bc24e26c3680483c1929cca6e6a0d2f7b5`（MIT；基线产物保留在 `results/` 顶层） |
| LongMemEval | `9e0b455f4ef0e2ab8f2e582289761153549043fc` |
| 数据集 | `longmemeval_s_cleaned.json`，SHA-256 `d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442`（500 题） |
| pi | `1.10.0`（`@earendil-works/pi-coding-agent`） |
| 被测模型 | `volcengine/deepseek-v4-1-flash-261017`（pi provider `magpie`），`thinking=high` |
| 裁判模型 | `volcengine/glm-5-4-261123`；`reasoning_effort=none`、`max_tokens=128`（官方默认 `max_tokens=10` 会被 reasoning token 耗尽返回空） |

原始大数据集不入库，运行 `sh scripts/fetch_data.sh` 下载并校验。`records.jsonl` 为可审计性保留题面、标准答案、模型回答与裁判原文（均来自 LongMemEval 公开合成数据集，非真实用户数据）。

---

## 评测口径

每一道题拥有独立记忆沙箱（`work/sandboxes/<question_id>/memory`），从固定版本上游复制后清空示例记忆、重建空索引并初始化本地 git：

1. **写入（ingest）**：按时间顺序逐条把 haystack 会话交给 pi，每个历史会话都在**全新 pi session**（`new_session`）中处理。输入只含日期与 user/assistant 原文，不含 session id、`has_answer` 或标准答案；写什么完全由模型按框架 `write-long-term-memory` skill 与 `SCHEMA.md` 决定。
2. **回答（answer）**：写入结束杀掉 pi 进程，再起全新 pi 进程 / session，只给当前日期、问题与记忆仓库，要求按 `recall-long-term-memory` skill 渐进查找、不得修改记忆。上下文中不含任何历史消息、haystack 或标准答案。
3. **判分（judge）**：直接调用裁判模型；提示词由固定版本官方 `src/evaluation/evaluate_qa.py::get_anscheck_prompt` 经 AST 原样提取（6 个题型 + abstention 分支）；`temperature=0`；标签规则为官方 `'yes' in response.lower()`；总准确率、分题型、任务平均与拒答按 `print_qa_metrics.py` 定义聚合。

**评测适配**：原 skill 会等待人工确认或尝试远端推送；本评测 system prompt（见 `prompts/`）仅覆盖「合成数据预先授权写入、免确认、仅限沙箱内、不联网/不推送」，框架 schema、事实取舍规则、“一条事实一个文件”、索引器与提交脚本均未修改。pi 关闭 MCP/扩展/模板/项目上下文发现，只显式加载两个框架 skill 与 `eval/pi_sandbox_guard.ts`（tools 限于 `read,bash,edit,write`）。

---

## 可信度审计与偏差记录

1. **v1.2.1 全程工具级沙箱拦截（0 真实违规）**：全量 500 题自始至终开启 `eval/pi_sandbox_guard.ts`（`read`/`write`/`edit` 仅允许 cwd 内路径，bash 拒绝外部绝对路径、`..`、HOME/root、评测内部路径 token、网络命令等），共拦截 **1,737** 次越界尝试。事后经 `scripts/audit_leakage.py` 扫描全部 **24,367** 份事件文件、**195,768** 次已执行工具调用：**0 越界路径、0 `/tmp` 软警告、0 答卷期写操作**。脚本检出的 3 条 `network_command` 告警经逐条人工核验均为正则误报（2 条系 `batch` 正文讨论 `netcat` 的笔记内容，1 条系 `grep` 正则 `\|ssh `），详见 [`results/v1.2.1_full/audit.json`](results/v1.2.1_full/audit.json)。
2. **已知协议偏差（已完整披露）**：
   - `001be529` 第 33 段历史（1 / 23,867 段，0.004%，非答案证据会话）在 v1.0 与 v1.2.1 均触发火山引擎 `content_filter` 跳过，其余会话正常写入并完成作答判分（label=True）。
   - v1.2.1 中有 2 题（`58470ed2`、`6222b6eb`）在写入期偶发火山引擎空回复，已从断点干净续跑补齐，无重复写入，详见 [`results/v1.2.1_full/deviations.json`](results/v1.2.1_full/deviations.json)。
   - 已知疑似官方标签问题：`gpt4_fe651585`（`temporal-reasoning`）官方答案为 Alex，但证据（Rachel 的双胞胎 2023 年 3 月将满一岁、Alex 2023 年 1 月领养）更指向 Rachel 先成为父母；本评测保留官方判分不改分。
3. **v1.0 历史审计与第二裁判抽查**：v1.0 的 17 题越界重跑与 104 题 Claude 第二裁判抽查（98.08% 一致）见上方「[历史基线归档：v1.0](#历史基线归档v102026-12-16)」。

---

## 复现

环境要求：Python 3.12（仅标准库）、git、curl、Node.js 22+、pi 1.10.0、可用 `magpie` provider（`~/.pi/agent/models.json` 需配置 `volcengine/deepseek-v4-1-flash-261017`、`volcengine/glm-5-4-261123` 及单价；复现 Claude 抽查另需 `modelsell/claude-sonnet-5-5`）。

```bash
git clone --recurse-submodules https://github.com/kulebbb/open-long-term-memory-eval.git
cd open-long-term-memory-eval
sh scripts/fetch_data.sh
python3 -m unittest discover -s tests -v
python3 run_eval.py init
python3 run_eval.py run --split full --workers 24 --keep-going
python3 scripts/analyze_results.py
python3 scripts/audit_leakage.py
python3 scripts/build_report.py
```

<details>
<summary>展开查看断点续跑、预算守卫、重判与性能实现细节</summary>

- **断点续跑**：每题状态保存在 `work/questions/<qid>/state.json`；预算耗尽或中断后重跑同一命令会跳过 `complete` 并续上未完成题目。断点语义为“至少一次”，花费以累计账本为准。
- **并发与预算护栏**：`--workers` 共用进程内 `BudgetGate`（调用前预留 CNY、每次 assistant 结束后按停止阈值决定 abort）；`run` 持有 `work/run.lock` 非阻塞排他锁，禁止双进程并行。预算上限在 `eval/config.py`（v1.2.1 为 `BUDGET_CNY=1000`、停止阈值 ¥980；v1.0 为 ¥1,200 / ¥1,180），峰谷价表在 `eval/pricing.py`。预算守卫是基于 usage 估算的保守护栏，并非计费系统硬上限；异常调用可能拿不到 usage。
- **重判与附加脚本**：更换裁判/提示词后可运行 `python3 scripts/rejudge_with_current_judge.py`；可选执行 `python3 scripts/judge_audit.py`（第二裁判抽查）、`python3 scripts/export_memory_snapshots.py`（导出记忆快照）及 `python3 scripts/analyze_v121_full.py`（生成 v1.0 vs v1.2.1 配对分析）。`scripts/analyze_results.py` 依赖 `work/logs/full_run_timing.json`。
- **RPC 性能注记**：pi 的 stdout 需缓冲读（`bufsize=-1`），`eval/pi_rpc.py` 跳过流式 `message_update`/`tool_execution_update` 事件，将单会话事件日志从 ~1.3MB 降至 ~35KB，避免高并发下 CPU 飙升。

</details>

---

## 目录结构

```text
run_eval.py                  CLI 入口：init / run / summarize
eval/                        配置、定价、pi RPC 客户端、沙箱、判分、指标、预算、编排、pi_sandbox_guard.ts
prompts/                     ingest / answer system prompt
tests/                       离线 unittest
scripts/                     fetch_data, audit / analyze / analyze_v121_full / judge_audit / rejudge / export / build_report
docs/                        README 展示图表（v1.2.1-benchmark.svg）
results/                     v1.0 基线产物（顶层）与 v1.2.1 全量对比产物（results/v1.2.1_full/）
work/                        gitignored：逐题状态、沙箱、事件、账本、隔离 agent 配置（永不提交）
third_party/                 固定 commit 的两个 submodule
report.html                  v1.0 历史基线 HTML 报告（由 scripts/build_report.py 生成）
templates/report-html.html   报告版式模板
LICENSE, NOTICE              Apache-2.0 许可与第三方归属声明
```

---

## 已知限制

- **非官方裁判与定制壳**：裁判为 GLM-5.4（非官方 GPT-4o），系统提示词与 agent 流程为本评测自定义，不能直接与 LongMemEval 官方榜单横向对比；第二裁判抽查仅覆盖 v1.0 的 104 题，且两裁判均可能存在系统偏差。
- **单次运行无多随机种子**：v1.0 与 v1.2.1 均为单一模型配置的单次全量跑分，未做 prompt/模型消融，重跑存在随机波动。
- **进程/工具级隔离而非 OS 沙箱**：隔离依赖独立进程/目录 + 提示词约束 + `pi_sandbox_guard.ts` 拦截 + 事后启发式审计，不构成 OS 级安全证明（guard 也不解析 heredoc 内脚本的系统调用）；v1.0 基线有 54 道未重跑题残留 `/tmp` 草稿警告（v1.2.1 全程启用 guard 后已降为 0）。
- **单段非证据历史审核跳过**：`001be529` 有 1 / 23,867 段非证据 filler 历史触发内容审核跳过，题目仍完成作答与判分。
- **成本为目录价估算**：基于火山引擎目录价 × usage 估算（v1.0 旧 Claude 部分按 USD × 7.2 估算），非真实账单，不含缓存存储费、折扣与代金券；预算守卫仅对单进程带锁 run 有效。
- **指标覆盖范围**：主指标仅衡量问答准确率与拒答，未单独标注标准检索召回率或长期漂移；记忆文件数量（v1.2.1 主记忆均值 119.0 份 + 冷归档 39.0 份，v1.0 均值 128.5 份）仅作行为刻画。
- **上游数据集疑似错标**：至少发现一道疑似标准答案问题（`gpt4_fe651585`），本评测保留官方判分不改分，需 LongMemEval 维护方复核。

---

## License

本仓库原创代码与文档采用 [Apache License 2.0](LICENSE)。第三方组件与数据归属见 [NOTICE](NOTICE)：LongMemEval（代码与数据）保持 MIT 许可；v1.0 基线使用的 `open-long-term-memory@c6d6e4b` 及 `results/memories/` 快照为 MIT 许可，当前 submodule 指向的 v1.2.1（`03157e7`）为 Apache-2.0 许可。本仓库不是 LongMemEval 或 `open-long-term-memory` 的官方发布。
