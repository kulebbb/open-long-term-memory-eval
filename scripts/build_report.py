#!/usr/bin/env python3
"""Render the external-facing report.html from results/analysis.json + audit files."""
from __future__ import annotations

import html
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "templates" / "report-html.html"

TYPE_ORDER = ["single-session-user", "single-session-preference", "single-session-assistant",
              "multi-session", "temporal-reasoning", "knowledge-update"]
TYPE_CN = {
    "single-session-user": "单会话 · 用户信息",
    "single-session-preference": "单会话 · 偏好",
    "single-session-assistant": "单会话 · 助手信息",
    "multi-session": "多会话推理",
    "temporal-reasoning": "时间推理",
    "knowledge-update": "知识更新",
}


def esc(x) -> str:
    return html.escape(str(x))


def pct(x) -> str:
    return f"{100 * x:.2f}%"


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (max(0.0, centre - half), min(1.0, centre + half))


def main() -> int:
    a = json.loads((ROOT / "results" / "analysis.json").read_text())
    manifest = json.loads((ROOT / "results" / "manifest.json").read_text())
    audit = json.loads((ROOT / "results" / "audit.json").read_text()) if (ROOT / "results" / "audit.json").exists() else None
    ja = json.loads((ROOT / "results" / "judge_audit.json").read_text()) if (ROOT / "results" / "judge_audit.json").exists() else None
    inv = json.loads((ROOT / "results" / "invalidated_before_rerun.json").read_text()) if (ROOT / "results" / "invalidated_before_rerun.json").exists() else {"items": []}
    rerun_n = len({x["question_id"] for x in inv.get("items", [])})
    m = a["metrics"] if "metrics" in a else {}
    # analysis has top-level fields; tolerate both for convenience
    n_judged = a.get("n_judged", m.get("n_judged"))
    correct = a.get("correct", m.get("correct"))
    overall = a.get("overall_accuracy", m.get("overall_accuracy"))
    task_avg = a.get("task_averaged_accuracy", m.get("task_averaged_accuracy"))
    by_type = a.get("by_type") or m.get("by_type") or {}
    abst = a.get("abstention") or m.get("abstention") or {"n": 0, "correct": 0, "accuracy": None}
    rows = a["rows"]
    wrong = [r for r in rows if r["label"] is False]
    cost = a["cost"]
    n_dataset = 500
    complete = n_judged == n_dataset
    tag_status = f'<span class="tag {"ok" if complete else "warn"}">{n_judged}/500 题判分</span>'
    lo, hi = wilson(correct, n_judged)
    tag_external = "GLM-5.4 替代裁判 · 非官方榜单口径"
    # ---------- tables ----------
    type_rows = []
    for t in TYPE_ORDER:
        b = by_type.get(t, {"n": 0, "correct": 0, "accuracy": None})
        acc = "—" if b.get("accuracy") is None else pct(b["accuracy"])
        lo_t, hi_t = wilson(b.get("correct", 0), b.get("n", 0))
        cis = "—" if not b.get("n") else f"{pct(lo_t)}–{pct(hi_t)}"
        type_rows.append(
            f"        <tr><td>{TYPE_CN[t]}<br><code>{t}</code></td><td class=\"num\">{b.get('n', 0)}</td>"
            f"<td class=\"num\">{b.get('correct', 0)}</td><td class=\"num\">{acc}</td><td class=\"num\">{cis}</td></tr>"
        )
    type_table = "\n".join(type_rows)
    abst_cis = "—"
    if abst.get("n"):
        al, ah = wilson(abst.get("correct", 0), abst["n"])
        abst_cis = f"{pct(al)}–{pct(ah)}"
    wrong_rows = []
    for r in sorted(wrong, key=lambda x: (TYPE_ORDER.index(x["question_type"]), x["question_id"]))[:12]:
        q = " ".join(str(r["question"]).split())
        hyp = " ".join(str(r["hypothesis"]).split())
        if len(hyp) > 170:
            hyp = hyp[:168] + "…"
        if len(q) > 90:
            q = q[:88] + "…"
        ans = " ".join(str(r["gold_answer"]).split())
        if len(ans) > 80:
            ans = ans[:78] + "…"
        wrong_rows.append(
            f"      <tr><td><code>{esc(r['question_id'])}</code></td><td>{esc(TYPE_CN.get(r['question_type'], r['question_type']))}</td>"
            f"<td>{esc(q)}</td><td>{esc(ans)}</td><td>{esc(hyp)}</td></tr>"
        )
    wrong_table = "\n".join(wrong_rows) if wrong_rows else '<tr><td colspan="5">无错误。</td></tr>'
    wrong_note = f"共 {len(wrong)} 道按官方标准答案判错；表中列出前 12 道，全部逐题结果见 <code>results/records.jsonl</code>。"

    # ---------- cost ----------
    by_model_rows = "\n".join(
        f"        <tr><td><code>{esc(k)}</code></td><td class=\"num\">¥{v:.2f}</td></tr>"
        for k, v in cost.get("by_model_cny", {}).items()
    )
    phases = cost.get("by_phase_cny", {})
    total_cny = cost["total_actual_cost_cny"]
    # Audit block
    if audit:
        ptc = audit.get("phase_tool_calls", {})
        ans_total = ptc.get("answer", {}).get("total", 0)
        ing_total = ptc.get("ingest", {}).get("total", 0)
        cats = audit.get("violation_categories", {})
        tmp_n = cats.get("tmp_scratch", 0)
        dev_n = cats.get("dev_null_path", 0)
        hard_n = cats.get("other", 0)
        tmp_qids = len({v.get("question_id") for v in audit.get("violations", [])
                        if "/tmp" in str(v.get("reason", "")) or "/tmp" in str(v.get("args_excerpt", ""))})
        audit_html = f"""
      <p><strong>审计发现问题并已重跑修复：</strong>审计共发现 {rerun_n} 道题在写入阶段有越界工具调用：首轮 16 道（最严重的两类是：一题浏览题状态/日志并试图自行重建记忆；一题读取了别题的记忆文件），复核又发现 <code>gpt4_f420262d</code> 搜索了 <code>/tmp</code>、<code>/var/folders</code> 与 <code>$HOME</code>。这 17 道题的旧记录全部作废（存于 <code>results/invalidated_before_rerun.json</code>），清空沙箱后，在<strong>工具级沙箱拦截扩展</strong>（<code>eval/pi_sandbox_guard.ts</code>）下整题重跑。拦截器在重跑阶段挡下 <strong>{audit.get('guard_blocked_calls', 0)}</strong> 次越界调用。最终成绩使用重跑后的记录。</p>
      <div class="tablebox">
        <table><thead><tr><th>最终审计项</th><th>结果</th></tr></thead><tbody>
          <tr><td>扫描事件文件</td><td class="num">{audit.get('event_files_scanned', 0)}</td></tr>
          <tr><td>有效工具调用（未被沙箱拦截的 tool_execution_start）</td><td class="num">{audit.get('tool_call_records', 0)}</td></tr>
          <tr><td>写入阶段工具调用</td><td class="num">{ing_total}</td></tr>
          <tr><td>回答阶段工具调用</td><td class="num">{ans_total}</td></tr>
          <tr><td>回答阶段 write / edit 调用</td><td class="num">{audit.get('phase_tool_names', {}).get('answer', {}).get('write', 0) + audit.get('phase_tool_names', {}).get('answer', {}).get('edit', 0)}</td></tr>
          <tr><td>重跑阶段被沙箱扩展拦下的调用</td><td class="num">{audit.get('guard_blocked_calls', 0)}</td></tr>
          <tr><td><span class="dot {'g' if hard_n == 0 else 'r'}"></span>剩余告警中：数据/答案/其他题访问</td><td class="num">{hard_n}</td></tr>
          <tr><td>剩余告警：<code>/tmp</code> 临时草稿</td><td class="num">{tmp_n}（{tmp_qids} 道题）</td></tr>
          <tr><td>剩余告警：<code>/Users/../dev/null</code> 空设备路径</td><td class="num">{dev_n}</td></tr>
        </tbody></table>
      </div>
      <p>审计对每个 <code>tool_execution_start</code> 的路径与 bash 命令做启发式检查：沙箱外绝对路径、父目录逃逸、数据集/答案/凭据词、外部网络命令、回答阶段的写命令；heredoc 里的记忆正文不当成命令。仍有 <strong>{tmp_qids} 道未重跑题曾把草稿写到系统 <code>/tmp</code></strong>（如 <code>/tmp/new_profile.md</code>）——这是真实的隔离缺口，虽然没发现读取其他题/答案的证据，也未观察到撞名改写，但我们没有 rerun 这些题。</p>
      <p><strong>另有一处数据/服务偏差：</strong><code>001be529</code> 的第 33 段历史（51 段中 1 段，占全量 500 题 23,867 段中的 1 段、即 0.004%（本轮 480 题 22,919 段的 1 段））包含触发火山引擎内容审核的内容，重试仍被拦；它<strong>不是这道题的答案证据会话</strong>，已从该题记忆写入中跳过并记录在 state，题目仍正常回答并判分。</p>
"""
    else:
        audit_html = "<p>未生成审计摘要。</p>"
    # judge audit block
    if ja and ja.get("completed"):
        disagree_items = ja.get("disagreements") or []
        dis_html = ""
        if disagree_items:
            lis = "".join(f"<li><code>{esc(d.get('question_id'))}</code>：GLM {esc(d.get('primary_label'))}，Claude {esc(d.get('audit_label'))}</li>" for d in disagree_items[:20])
            dis_html = f"<p>不一致题目：</p><ul class=\"clean\">{lis}</ul>"
        judge_audit_html = f"""
      <p><strong>第二裁判抽查：</strong>对所有被 GLM-5.4 判错（或弃答失败）的题，加上固定随机种子选出的 {ja.get('positive_sample', 0)} 道 GLM 判对题，用 <code>modelsell/claude-sonnet-5-5</code> 按同一官方提示词重判。完成 {ja.get('completed', 0)}/{ja.get('selected', 0)} 道，两者标签一致 <strong>{ja.get('agreement_count', 0)}/{ja.get('completed', 0)} = {pct(ja.get('agreement_rate') or 0)}</strong>。</p>
      {dis_html}
      <p>这是对标签稳定性的抽查，不替换主口径：主成绩始终只用 GLM-5.4 标签。</p>
"""
    else:
        judge_audit_html = "<p>未执行第二裁判抽查。</p>"
    # label ambiguity note (only if this known item is among wrongs)
    amb_note = ""
    if any(r["question_id"] == "gpt4_fe651585" and r["label"] is False for r in wrong):
        amb_note = ("<p><strong>标注疑点：</strong><code>gpt4_fe651585</code> 的官方答案为 Alex，但 haystack 证据"
                    "（Rachel 的双胞胎 2023 年 3 月将满一岁、Alex 2023 年 1 月领养）更像 Rachel 先成为父母。"
                    "我们保留官方判分不改分，并将它列为需要 LongMemEval 维护方复核的疑似标签问题。</p>")

    # ---------- body ----------
    body = f"""
<header class="masthead">
  <div class="eyebrow">Open Long-Term Memory · LongMemEval-S 第三方评测 · 2026-12-16</div>
  <h1>LongMemEval-S 全量 500 题：{pct(overall)} 答对</h1>
  <p class="lede">用 pi 1.10.0 + Volcengine DeepSeek V4.1 Flash（thinking high）驱动 open-long-term-memory@c6d6e4b，完成 LongMemEval-S cleaned 的 {n_judged}/500 题评测。判分使用 Volcengine GLM-5.4（替代官方 GPT-4o），本报告同时披露成本、隔离与工具调用审计、第二裁判抽查一致率，以及所有会限制结论的已知问题。</p>
  <div class="meta-row">
    {tag_status}
    <span class="tag">{tag_external}</span>
    <span class="tag">实际成本 ¥{total_cny:.2f}</span>
    <span class="tag">可复现 · 已做泄漏审计</span>
  </div>
</header>

<section>
  <h2>一、结果摘要</h2>
  <div class="stats">
    <div class="stat"><b>{pct(overall)}</b><span>总准确率（按题）</span></div>
    <div class="stat"><b>{pct(task_avg)}</b><span>任务平均准确率</span></div>
    <div class="stat"><b>{correct}/{n_judged}</b><span>判对题数</span></div>
    <div class="stat"><b>{pct(abst['accuracy']) if abst.get('accuracy') is not None else '—'}</b><span>弃答正确（n={abst.get('n', 0)}）</span></div>
    <div class="stat"><b>¥{total_cny:.2f}</b><span>实际总花费</span></div>
  </div>
  <p>总准确率是全部判对题数 ÷ 判分题数；任务平均准确率先计算六种题型各自的正确率，再让每种题型等权平均。总体准确率的 95% Wilson 区间为 <strong>{pct(lo)}–{pct(hi)}</strong>；弃答题仅 {abst.get('n', 0)} 道，区间 {abst_cis}。</p>
  <div class="tablebox">
    <table>
      <thead><tr><th>题型</th><th>题数</th><th>答对</th><th>准确率</th><th>95% Wilson 区间</th></tr></thead>
      <tbody>
{type_table}
      </tbody>
    </table>
  </div>
  <div class="plain">
    <div class="plain-label">任务平均准确率 · 为什么和总准确率不是同一个数</div>
    <p>各题型题数不相等。总准确率把每道题看得一样重；任务平均则先算每个题型自己的正确率，再让六个题型各占六分之一。两个数一起报告是 LongMemEval 的官方习惯，能避免题多的题型把整体平均带偏。</p>
  </div>
  <p><strong>这不是官方榜成绩。</strong>裁判是 GLM-5.4，而不是 LongMemEval 官方脚本默认的 GPT-4o；被测系统也不是官方实现。请把本报告当作“基于 LongMemEval-S 数据、采用公开协议的第三方评测”，不能直接与官方榜或 GPT-4o 裁判的论文数字并列。</p>
</section>

<section>
  <h2>二、评测协议与固定版本</h2>
  <p>每道题从干净的记忆仓库开始，写入和回答是两个独立的 pi 进程：回答时没有历史会话，只有记忆库、当前日期和问题。</p>
  <figure>
    <div class="figbox">
      <svg viewBox="0 0 860 245" width="100%" role="img" aria-label="评测流程：题目进入独立记忆沙箱，pi 逐会话写入后重启，只凭记忆回答问题，再由 GLM-5.4 对照标准答案判分。">
        <defs><marker id="ext-ar" markerWidth="9" markerHeight="9" refX="7" refY="3.2" orient="auto"><path d="M0,0 L7,3.2 L0,6.4 z" fill="currentColor"/></marker></defs>
        <g style="color:var(--ink-faint)">
          <rect x="12" y="32" width="185" height="66" rx="4" fill="var(--surface)" stroke="var(--line)"/>
          <text x="104" y="59" text-anchor="middle" font-size="12.5" font-weight="600" fill="var(--ink)">LongMemEval-S 题目</text>
          <text x="104" y="78" text-anchor="middle" font-size="10.5" fill="var(--ink-faint)">当前日期 + 约 48 段历史</text>
          <line x1="198" y1="65" x2="227" y2="65" stroke="currentColor" stroke-width="1.4" marker-end="url(#ext-ar)"/>
          <rect x="230" y="32" width="185" height="66" rx="4" fill="var(--surface)" stroke="var(--line)"/>
          <text x="322" y="59" text-anchor="middle" font-size="12.5" font-weight="600" fill="var(--ink)">独立记忆沙箱</text>
          <text x="322" y="78" text-anchor="middle" font-size="10.5" fill="var(--ink-faint)">清空示例记忆 · 本地 git</text>
          <line x1="416" y1="65" x2="445" y2="65" stroke="currentColor" stroke-width="1.4" marker-end="url(#ext-ar)"/>
          <rect x="448" y="32" width="190" height="66" rx="4" fill="var(--surface)" stroke="var(--line)"/>
          <text x="543" y="59" text-anchor="middle" font-size="12.5" font-weight="600" fill="var(--ink)">pi 逐会话写入记忆</text>
          <text x="543" y="78" text-anchor="middle" font-size="10.5" fill="var(--ink-faint)">每个历史会话都是新 session</text>
          <line x1="639" y1="65" x2="668" y2="65" stroke="currentColor" stroke-width="1.4" marker-end="url(#ext-ar)"/>
          <rect x="672" y="32" width="176" height="66" rx="4" fill="var(--surface)" stroke="var(--line)"/>
          <text x="760" y="59" text-anchor="middle" font-size="12.5" font-weight="600" fill="var(--ink)">重启 pi 再回答</text>
          <text x="760" y="78" text-anchor="middle" font-size="10.5" fill="var(--ink-faint)">只给当前日期 + 问题</text>
          <line x1="760" y1="99" x2="760" y2="142" stroke="currentColor" stroke-width="1.4" marker-end="url(#ext-ar)"/>
          <rect x="555" y="146" width="292" height="66" rx="4" fill="var(--blue-wash)" stroke="var(--blue)"/>
          <text x="701" y="173" text-anchor="middle" font-size="12.5" font-weight="600" fill="var(--ink)">GLM-5.4 裁判 · 官方 yes/no 提示词</text>
          <text x="701" y="192" text-anchor="middle" font-size="10.5" fill="var(--ink-faint)">对照标准答案，输出对 / 错</text>
          <text x="20" y="159" font-size="11" fill="var(--ink-soft)">写入输入：会话日期 + user / assistant 原文（不含 has_answer、session id、标准答案）</text>
          <text x="20" y="179" font-size="11" fill="var(--ink-soft)">回答上下文：记忆文件 + 当前日期 + 问题；没有历史消息</text>
          <text x="20" y="199" font-size="11" fill="var(--ink-soft)">记忆载体：每题独立的 Markdown 仓库（INDEX.md、moc、profile 等）</text>
        </g>
      </svg>
    </div>
    <figcaption>写入与回答是两个独立 pi 进程；回答时上下文只有记忆库、当前日期和问题。</figcaption>
  </figure>

  <div class="tablebox">
    <table>
      <thead><tr><th>固定项</th><th>本次取值</th></tr></thead>
      <tbody>
        <tr><td>被测框架</td><td><code>kulebbb/open-long-term-memory</code> @ <code>c6d6e4b</code>；每题清空示例记忆后使用</td></tr>
        <tr><td>运行壳与模型</td><td>pi 1.10.0；<code>volcengine/deepseek-v4-1-flash-261017</code>，标准版，thinking <code>high</code></td></tr>
        <tr><td>基准数据</td><td>LongMemEval-S cleaned，全 500 题；SHA-256 <code>d6f21ea9…c3a442</code>；LongMemEval 代码 <code>9e0b455</code></td></tr>
        <tr><td>裁判</td><td><code>volcengine/glm-5-4-261123</code>；官方 <code>get_anscheck_prompt</code> 逐字复用；<code>temperature=0</code>、<code>reasoning_effort=none</code>、<code>max_tokens=128</code></td></tr>
        <tr><td>聚合</td><td>标签规则 <code>'yes' in response.lower()</code>；总/分题型/任务平均/弃答按 <code>print_qa_metrics.py</code> 定义</td></tr>
      </tbody>
    </table>
  </div>

  <h3>与官方参考实现的差异（必须一并阅读）</h3>
  <div class="tablebox">
    <table>
      <thead><tr><th>项目</th><th>本评测</th><th>官方参考 / 影响</th></tr></thead>
      <tbody>
        <tr><td>裁判模型</td><td>Volcengine GLM-5.4</td><td>官方脚本默认 GPT-4o；<strong>分数不可与官方榜直接比较</strong></td></tr>
        <tr><td>裁判参数</td><td><code>reasoning_effort=none</code>、<code>max_tokens=128</code></td><td>官方 <code>max_tokens=10</code>；GLM 即使关思考也消耗几个 reasoning token，10 会返回空 content</td></tr>
        <tr><td>被测系统</td><td>pi 1.10.0 + open-long-term-memory @ c6d6e4b + DeepSeek V4.1 Flash + 自定义 system prompt</td><td>不是官方内置记忆系统；pi 默认编码助手 prompt 被替换为简短评测 prompt</td></tr>
        <tr><td>写入</td><td>每个历史会话一个全新 pi session；框架 write skill；本地 git 提交</td><td>评测适配：免人工确认、仅本地、不推送；事实取舍规则未改</td></tr>
        <tr><td>回答</td><td>全新 pi 进程 / session；只给当前日期与问题；recall skill 渐进读取</td><td>输入不含 haystack、证据标签或标准答案</td></tr>
        <tr><td>每题隔离</td><td>一题一个从空仓库复制的沙箱</td><td>题与题之间不共享记忆</td></tr>
      </tbody>
    </table>
  </div>
</section>

<section>
  <h2>三、可信度检查与限制</h2>
  <p><strong>工具调用泄漏审计：</strong>回答阶段的模型有 <code>read</code>/<code>bash</code>/<code>edit</code>/<code>write</code> 工具；我们事后扫描全部记录中的工具参数，检查是否访问了沙箱外的路径、读取了数据集/标准答案/凭据、访问网络，或在回答阶段改动了记忆。</p>
  {audit_html}
  {judge_audit_html}
  {amb_note}
  <h3>这份结果不能说明什么</h3>
  <ul class="clean">
    <li><strong>不是官方旗舰成绩。</strong>裁判不是 GPT-4o，系统提示词与 agent 流程是本评测自定义的；不能与官方榜或论文的 GPT-4o 数字并列。</li>
    <li><strong>单次运行、单一模型配置。</strong>没有多随机种子重复，也没有 prompt 或模型消融；同一配置重跑会有波动。</li>
    <li><strong>隔离是流程级 + 事后审计 + 部分重跑拦截，不是 OS 沙箱。</strong>重跑的题有工具调用拦截，其余题仍是全新会话、独立目录、提示词约束加事后审计；审计是启发式检查，不能证明不存在任何未记录或经 heredoc 代码发生的泄漏。另有 {tmp_qids} 道题曾用 /tmp 草稿，未重跑。</li>
    <li><strong>裁判可信度有限。</strong>GLM-5.4 不是官方裁判；上面的第二裁判抽查只覆盖部分题，且两个裁判都可能有系统偏差。逐题裁判原文保留供复核。</li>
    <li><strong>答案可能受标签问题影响。</strong>LongMemEval 中存在至少一道标准答案与证据不一致的疑似问题（见“错误案例”）；官方判分不改分会让系统被低估。</li>
    <li><strong>成本不是账单对账。</strong>按火山引擎官方人民币目录价 × provider 返回 token 用量计算，DeepSeek 按北京时间峰/谷价、GLM 按固定价；旧 Claude 探针/旧裁判按 pi 美元目录 ×7.2。未计缓存存储、折扣或代金券。</li>
    <li><strong>只测问答准确率。</strong>没有单独测检索召回率、延迟或长期 drift；“记忆文件个数”只作为行为描述，不代表质量。</li>
  </ul>
</section>

<section>
  <h2>四、成本、耗时与记忆规模</h2>
  <div class="stats">
    <div class="stat"><b>¥{total_cny:.2f}</b><span>实际总花费（人民币估算）</span></div>
    <div class="stat"><b>¥{cost.get('serving_cost_per_question_cny', {}).get('mean', 0):.2f}</b><span>当前配置每题均值</span></div>
    <div class="stat"><b>¥{cost.get('budget_cny', 0):.0f}</b><span>本轮预算上限</span></div>
    <div class="stat"><b>{a.get('memory', {}).get('total_files', 0):,}</b><span>全量记忆 Markdown 文件</span></div>
  </div>
  <div class="tablebox">
    <table>
      <thead><tr><th>花费项（官方人民币目录价估算）</th><th>金额</th></tr></thead>
      <tbody>
        <tr><td>当前配置：DeepSeek V4.1 Flash 写入与回答 + GLM-5.4 最终判分（含多次重试）</td><td class="num">¥{cost.get('current_config_service_cost_cny', 0):.2f}</td></tr>
        <tr><td>其中写入（ingest）</td><td class="num">¥{phases.get('ingest', 0):.2f}</td></tr>
        <tr><td>其中回答（answer）</td><td class="num">¥{phases.get('answer', 0):.2f}</td></tr>
        <tr><td>其中最终 GLM-5.4 判分</td><td class="num">¥{phases.get('final_glm_judge', 0):.2f}</td></tr>
        <tr><td>旧的 modelsell Claude 裁判（切换前；已沉没；最终标签现已用 GLM 重判）</td><td class="num">¥{cost.get('legacy_claude_judge_cost_cny', 0):.2f}</td></tr>
        <tr><td>第二裁判抽查（Claude Sonnet 5.5，104 题，仅用于稳健性验证）</td><td class="num">¥{cost.get('judge_audit_claude_cost_cny', 0):.2f}</td></tr>
        <tr><td>环境探针 / 调试（早期路由、价格与裁判参数验证）</td><td class="num">¥{cost.get('probe_cost_cny', 0):.2f}</td></tr>
        <tr><td><strong>实际总花费</strong></td><td class="num"><strong>¥{total_cny:.2f}</strong></td></tr>
        <tr><td>预算剩余（上限 − 已花）</td><td class="num">¥{cost.get('remaining_under_limit_cny', 0):.2f}</td></tr>
      </tbody>
    </table>
  </div>
  <div class="tablebox">
    <table>
      <thead><tr><th>按模型汇总</th><th>金额</th></tr></thead>
      <tbody>
{by_model_rows}
      </tbody>
    </table>
  </div>
  <p>当前配置的每题平均成本为 <strong>¥{cost.get('serving_cost_per_question_cny', {}).get('mean', 0):.4f}</strong>（中位数 ¥{cost.get('serving_cost_per_question_cny', {}).get('median', 0):.4f}，范围 ¥{cost.get('serving_cost_per_question_cny', {}).get('min', 0):.4f}–¥{cost.get('serving_cost_per_question_cny', {}).get('max', 0):.4f}）。全量 500 题共读取约 {a.get('memory', {}).get('total_sessions', 0):,} 个历史会话、生成 {a.get('memory', {}).get('total_files', 0):,} 个记忆文件（平均每道题 {a.get('memory', {}).get('avg_files', 0):.1f} 个）。时长统计：{json.dumps(a.get('time', {}), ensure_ascii=False)[:600]}</p>
  <div class="plain">
    <div class="plain-label">钱主要花在哪 · 为什么不是裁判贵</div>
    <p>写入占绝大多数：模型要逐段读历史、判断哪些事实值得长期记、写文件、重建索引并提交。裁判按官方提示词只回答 yes/no，GLM-5.4 单次约几厘钱，整轮 500 题裁判费不到十元。真正的成本是“把历史变成可查的记忆”这一步。</p>
  </div>
</section>

<section>
  <h2>五、错误案例</h2>
  <p>{wrong_note}</p>
  <div class="tablebox">
    <table>
      <thead><tr><th>题目 ID</th><th>题型</th><th>问题（截断）</th><th>标准答案</th><th>模型回答（截断）</th></tr></thead>
      <tbody>
{wrong_table}
      </tbody>
    </table>
  </div>
  <p>详细回答与裁判原文见逐题记录 <code>results/records.jsonl</code>。错误原因并未逐题人工标注；除上述疑似标签问题外，不应仅凭这里的前 12 条推断系统性失败模式。</p>
</section>

<section>
  <h2>六、复现与资料</h2>
  <p>代码、固定版本、逐题答案与裁判原文、官方人民币账本、每题记忆库快照、审计 JSON 都在公开 GitHub 仓 <code>kulebbb/open-long-term-memory-eval</code>；本轮最终提交及其文件哈希见 <code>results/manifest.json</code>。数据源为 Hugging Face 的 <code>xiaowu0162/longmemeval-cleaned</code>，本地 <code>longmemeval_s_cleaned.json</code> 经 SHA-256 固定。复现命令：<code>sh scripts/fetch_data.sh &amp;&amp; python3 -m unittest discover -s tests -v &amp;&amp; python3 run_eval.py init</code>，然后 <code>python3 run_eval.py run --split full --workers 24 --keep-going</code>。</p>
  <p>核心产物：<code>results/summary.json</code>（官方定义聚合）、<code>results/records.jsonl</code>（500 题逐题回答/标签）、<code>results/analysis.json</code>（含成本与错误列表）、<code>results/memories/</code>（记忆快照）、<code>results/audit.json</code>（工具调用审计）、<code>prompts/</code>（system prompts）。</p>
  <p><strong>评审结论边界：</strong>本报告是第三方、非官方裁判口径的可复现评测，展示的是“pi + open-long-term-memory + DeepSeek V4.1 Flash（标准版、thinking high）+ 上述评测适配”的结果，不是对框架单独效果的因果归因，也不是 LongMemEval 官方榜单的正式成绩。</p>
</section>

<footer>第三方评测 · Data: LongMemEval-S cleaned (500) · judge: GLM-5.4 (not official GPT-4o) · 2026-12-16</footer>
"""
    template = TEMPLATE.read_text()
    start = template.index('<title>')
    # Wrap the template fragment into a standalone UTF-8 HTML document.
    wrapped = template.replace(
        '<title>【2-6 字的名词短语页名】</title>',
        '<!DOCTYPE html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>open-long-term-memory · LongMemEval-S 全量评测报告</title>',
        1,
    ).replace('</style>', '</style>\n</head>\n<body>', 1)
    hstart = wrapped.index('<header class="masthead">')
    hend = wrapped.index('</footer>') + len('</footer>')
    out = wrapped[:hstart] + body + wrapped[hend:]
    if not out.rstrip().endswith('</html>'):
        out = out.rstrip() + '\n</body>\n</html>\n'
    (ROOT / 'report.html').write_text(out)
    print("wrote report.html", len(out.encode()), "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
