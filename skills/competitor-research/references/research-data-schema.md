# Research Data Schema — 统一研究数据结构

> 所有输出格式（Markdown / PDF / Excel / JSON / CSV）的唯一数据源。
> 研究完成后由 `scripts/build_research_data.py` 从 cards/ + report.md 提取生成。

## 顶层结构

```json
{
  "meta": {},
  "project": {},
  "competitors": [],
  "product_cards": [],
  "claims_and_evidence": [],
  "analysis": {},
  "differentiation": [],
  "quality_gate": {},
  "sources": []
}
```

---

## meta — 元信息

| 字段 | 类型 | 说明 |
|------|------|------|
| `version` | string | Schema 版本，当前 "2.2" |
| `generated` | string | ISO 8601 时间戳 |
| `mode` | string | "quick" 或 "deep" |
| `languages` | string[] | 搜索语言，如 ["zh", "en"] |
| `topic` | string | 调研主题 |
| `report_dir` | string | 报告目录路径 |
| `card_count` | int | 产品卡数量 |
| `source_count` | int | 来源总数 |

---

## project — 项目定义

阶段 0 输出，写入报告 §1。

| 字段 | 类型 | 说明 |
|------|------|------|
| `name` | string | 项目/产品名称 |
| `definition` | string | 一段话摘要 |
| `target_users` | string | 目标用户 |
| `problem` | string | 解决的问题 |
| `scenario` | string | 使用场景 |
| `current_solutions` | string | 用户当前的替代方案 |
| `core_features` | string | 设想的核心功能 |
| `market_scope` | string | 仅中文 / 仅英文 / 双语 |
| `constraints` | string | 个人开发/时间/技术/预算 |
| `hypothesized_differentiator` | string | 当前认为的差异点 |

---

## competitors[] — 竞品列表

阶段 1-2 产出，写入报告 §2。

```json
{
  "id": "horizon",
  "name": "Horizon",
  "type": "direct",
  "one_liner": "面向开发者的 AI 新闻雷达...",
  "score": {
    "relevance": 5,
    "activity": 5,
    "user_overlap": 5,
    "learnability": 4,
    "total": 19
  },
  "source": "GitHub Topics",
  "status": "active",
  "confidence": "high",
  "last_active_evidence": "2026-07-15",
  "researched_date": "2026-07-20",
  "card_file": "cards/horizon.md",
  "evidence_file": null
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | string | 唯一标识（文件名 stem） |
| `name` | string | 产品名称 |
| `type` | enum | direct / indirect / substitute / adjacent |
| `one_liner` | string | 一句话定位 |
| `score.*` | int(1-5) | 四维评分 |
| `source` | string | 发现渠道 |
| `status` | enum | active / inactive / unknown |
| `confidence` | enum | high / medium / low — 卡片级汇总 |
| `last_active_evidence` | string | 最后活跃证据日期 |
| `researched_date` | string | 调研日期 |
| `card_file` | string | 产品卡文件路径 |
| `evidence_file` | string\|null | 证据归档路径（深度模式） |

---

## product_cards[] — 产品卡详情

阶段 3 产出，写入报告 §3。

```json
{
  "competitor_id": "horizon",
  "facts": {
    "positioning":          { "text": "...", "source_url": "...", "confidence": "high" },
    "core_features":        { "text": "...", "source_url": "...", "confidence": "high" },
    "pricing":              { "text": "...", "source_url": "...", "confidence": "high" },
    "user_scale":           { "text": "...", "source_url": "...", "confidence": "medium" },
    "operational_status":   { "text": "...", "source_url": "...", "confidence": "high" }
  },
  "user_feedback": {
    "praise":               { "text": "...", "source": "...", "confidence": "medium" },
    "complaints":           { "text": "...", "source": "...", "confidence": "medium" },
    "community_discussion": { "text": "...", "source": "...", "confidence": "low" }
  },
  "inference": {
    "strongest_point": "...",
    "weakness": "...",
    "overlap": "extremely_high",
    "overlap_detail": "...",
    "design_to_learn": "...",
    "not_to_copy": "..."
  }
}
```

### 置信度约定

| 值 | 事实区含义 | 反馈区含义 |
|----|----------|----------|
| `high` | 官方一手来源 | 多源验证（≥3 渠道或 100+ 评论） |
| `medium` | 二手来源/单一评测 | 单一来源或 <50 评论 |
| `low` | 推断补全 | 偶发提及/推断/无法验证 |

### overlap 约定

`extremely_high` / `high` / `medium_high` / `medium` / `low`

---

## claims_and_evidence[] — 断言与证据

从产品卡提取所有带来源的断言，一行一条。写入 Excel 的 Claims & Evidence Sheet。

```json
{
  "id": "claim-horizon-001",
  "competitor_id": "horizon",
  "field": "pricing",
  "claim": "完全开源免费（MIT License）",
  "type": "fact",
  "source_description": "GitHub",
  "source_url": "https://github.com/Thysrael/Horizon",
  "source_type": "official",
  "confidence": "high",
  "verified_date": "2026-07-20"
}
```

| 字段 | 说明 |
|------|------|
| `type` | fact / user_feedback / inference |
| `source_type` | official / store / community / third_party |
| `confidence` | high / medium / low |

---

## analysis — 市场分析

阶段 4 产出，写入报告 §4-5。

```json
{
  "market_consensus": [
    {
      "text": "开发者愿意为多模型支持和多通道推送付费",
      "confidence": "high",
      "validating_competitors": ["horizon", "bestblogs", "feedly"],
      "sources": ["GitHub Discussions", "Product Hunt comments"]
    }
  ],
  "unmet_needs": [
    {
      "text": "Pipeline 静默失败检测——用户在推送中断后才发现问题",
      "evidence_level": "strong",
      "validating_competitors": ["horizon", "bestblogs", "toad-wire"],
      "sources": ["GitHub Issues", "HN 讨论"]
    }
  ]
}
```

---

## differentiation[] — 差异化方向

阶段 4+5 产出，写入报告 §6。

```json
{
  "direction": "零静默失败 Pipeline Health",
  "rank": 1,
  "scores": {
    "user_value": 5,
    "evidence_strength": 4,
    "dev_cost": 3,
    "replicability": 4,
    "total": 16
  },
  "sentence": "针对自部署 AI News 的开发者，在每日推送场景下，通过主动健康检测机制...",
  "rationale": "...",
  "next_validation": "用 5 个真实 RSS 源跑一周，记录静默失败频率",
  "bull_bear_judge": {
    "bull_argument": "...",
    "bull_evidence": "high",
    "bear_argument": "...",
    "bear_evidence": "medium",
    "judge_scores": {
      "evidence_quality": 4,
      "counter_evidence_resilience": 4,
      "user_value": 5,
      "execution_feasibility": 3
    },
    "weighted_total": 4.05,
    "verdict": "proceed",
    "confidence": "high",
    "rationale": "...",
    "de_risk_experiments": "..."
  }
}
```

---

## quality_gate — 质量门结果

阶段 5 产出，写入报告 §4.7 和附录 B。

```json
{
  "result": "PASS",
  "conditions_pass": 3,
  "conditions_total": 3,
  "conditions": {
    "evidence_coverage": {
      "hard_fields_searched": true,
      "soft_coverage_pct": 86.7,
      "passed": true,
      "detail": { "horizon": {"hard_ok": true, "soft": 1.0}, "..." : {} }
    },
    "source_diversity": {
      "types_found": ["official", "community", "third_party"],
      "product_type_sources_met": true,
      "passed": true
    },
    "claim_confidence": {
      "green_plus_yellow_pct": null,
      "applicable": false,
      "passed": null
    },
    "counter_evidence": {
      "directions_covered": 3,
      "required": 1,
      "passed": true
    }
  },
  "anti_homogenization": {
    "score": "yellow",
    "questions": [
      {"q": "现有产品 + AI？", "answer": "no", "reason": "...", "passed": true}
    ]
  }
}
```

---

## sources[] — 来源清单

所有引用的来源的去重汇总。

```json
{
  "url": "https://github.com/Thysrael/Horizon",
  "type": "official",
  "used_for": ["positioning", "core_features", "pricing", "operational_status"],
  "quality": "primary",
  "freshness": "2026-07-15",
  "notes": "GitHub README，持续更新中"
}
```

| 字段 | 说明 |
|------|------|
| `type` | official / store / community / third_party |
| `quality` | primary（一手） / secondary（二手） |
| `used_for` | 该来源支撑了哪些字段 |

---

## 生成流程

```
cards/*.md + report.md
        ↓
build_research_data.py  ← 解析 + 提取 + 结构化
        ↓
research-data.json  ← 唯一数据源
        ↓
   ┌────┼────┬────────┐
   ↓    ↓    ↓        ↓
  .md  .pdf .xlsx   .csv
```

- `report.md` — 研究阶段直接生成（AI 撰写）
- `research-data.json` — 报告完成后由脚本从 cards/ + report.md 提取
- `report.pdf` — `convert_pdf.py` 从 report.md 生成
- `competitor-analysis.xlsx` — `export_excel.py` 从 research-data.json 生成
- `research-data.csv` — `export_excel.py --csv` 从 research-data.json 生成
