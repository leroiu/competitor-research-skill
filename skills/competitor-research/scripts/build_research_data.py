#!/usr/bin/env python3
"""
Research Data Builder — 从 cards/ + report.md 构建 research-data.json

解析调研产出的产品卡和报告，提取结构化数据到统一的 JSON 数据层。
所有输出格式（Markdown / PDF / Excel / CSV）从此数据层生成。

Usage:
    python build_research_data.py <report_dir> [--output research-data.json] [--pretty]

依赖: Python 3.10+ (纯标准库)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path


# ============================================================
# 解析工具
# ============================================================

def _extract_section(text: str, heading: str) -> str:
    """提取 markdown 中指定标题段落的内容。"""
    # 使用负向前瞻避免 ### 匹配 ####
    pattern = rf'(?:###|##)\s+{heading}\s*\n(.*?)(?=\n(?:###(?!#)|##(?!#))|\Z)'
    match = re.search(pattern, text, re.DOTALL)
    return match.group(1).strip() if match else ""


def _extract_report_section(text: str, marker: str) -> str:
    """提取报告中 § 段落。"""
    pattern = rf'##\s+{marker}\s+[^\n]*\n(.*?)(?=\n##\s+(?:§|[附录]))'
    match = re.search(pattern, text, re.DOTALL)
    return match.group(1).strip() if match else ""


def _find_field(text: str, keywords: list[str]) -> str:
    """在文本中查找匹配任意关键词的标题后的内容。

    支持多种标题格式:
      **标题关键词**：content
      **标题关键词**\\n- content
      #### 标题关键词\\n- content
    """
    for kw in keywords:
        # 匹配 **keyword...** 或 #### keyword... (可选冒号)
        pattern = rf'(?:\*\*|####)\s*{kw}[^*#\n]*(?:\*\*)?(?:[：:]\s*)?\n?(.*?)(?=\n\*\*|\n####|\n###|\Z)'
        match = re.search(pattern, text, re.DOTALL)
        if match:
            return match.group(1).strip()
    return ""


def _extract_field(text: str, field_name: str) -> str | None:
    """从文本中提取字段值（兼容精简卡和完整卡格式）。"""
    # 旧格式: **字段名**：content
    pattern = rf'\*\*{field_name}[^*]*\*\*[：:]\s*(.+?)(?=\n(?:-|\*\*|>|\n\n)|\Z)'
    match = re.search(pattern, text, re.DOTALL)
    if match:
        return match.group(1).strip()
    # 新格式: 直接返回 _find_field 的结果
    return None


def _extract_source_url(text: str) -> str:
    """从文本提取来源 URL 或描述。"""
    # 尝试提取 URL
    url_match = re.search(r'https?://[^\s\)\]\]|]+', text)
    if url_match:
        return url_match.group(0)
    # 提取 [来源: X] 中的 X
    src_match = re.search(r'\[来源:\s*([^\]|]+)', text)
    if src_match:
        return src_match.group(1).strip()
    fb_match = re.search(r'\[反馈源:\s*([^\]|]+)', text)
    if fb_match:
        return fb_match.group(1).strip()
    return ""


def _classify_source_type(source_text: str) -> str:
    """分类来源类型。"""
    text = source_text.lower()
    if any(kw in text for kw in ["github", "gitlab", "readme", "官网", "official", "docs", "文档", "app store", "apple", "google play"]):
        if any(kw in text for kw in ["app store", "apple", "google play", "应用商店"]):
            return "store"
        return "official"
    if any(kw in text for kw in ["reddit", "知乎", "zhihu", "v2ex", "hacker news", "hn", "社区"]):
        return "community"
    if any(kw in text for kw in ["product hunt", "g2", "trustpilot", "评测", "review"]):
        return "third_party"
    return "official"


def _confidence_from_text(text: str) -> str:
    """从文本提取置信度。"""
    if "🟢" in text:
        return "high"
    if "🟡" in text:
        return "medium"
    if "🔴" in text:
        return "low"
    return "medium"


def _parse_score_cell(cell: str) -> int:
    """解析评分单元格。"""
    try:
        return int(cell.strip())
    except ValueError:
        return 0


# ============================================================
# 卡片解析
# ============================================================

@dataclass
class CardData:
    competitor_id: str = ""
    facts: dict = field(default_factory=dict)
    user_feedback: dict = field(default_factory=dict)
    inference: dict = field(default_factory=dict)


def parse_card(card_path: Path) -> CardData:
    """解析单张产品卡。"""
    text = card_path.read_text(encoding="utf-8")
    card = CardData(competitor_id=card_path.stem)

    # --- 提取 header 元信息 ---
    # 不在此处处理，从 competitors 列表获取

    # --- 事实区 ---
    facts_section = _extract_section(text, "事实区")
    if not facts_section.strip():
        # 降级：完整卡可能使用不同的 section 结构
        facts_section = text

    # 使用灵活的关键词匹配，兼容精简卡和完整卡格式
    fact_fields = [
        ("positioning", [r'定位.*用户', r'产品定位']),
        ("core_features", [r'核心功能', r'功能与使用场景', r'核心功能矩阵']),
        ("pricing", [r'收费', r'定价', r'付费']),
        ("user_scale", [r'用户规模', r'下载量', r'用户数']),
        ("operational_status", [r'运营状态', r'运营', r'规模数据']),
    ]
    for field_key, keywords in fact_fields:
        value = _find_field(facts_section, keywords)
        # 也尝试旧格式 _extract_field
        if not value:
            value = _extract_field(facts_section, field_key.replace("_", " "))
        source_url = _extract_source_url(value) if value else _extract_source_url(facts_section)
        card.facts[field_key] = {
            "text": value or "未找到公开信息",
            "source_url": source_url,
            "confidence": _confidence_from_text(facts_section),
        }

    # --- 用户反馈区 ---
    fb_section = _extract_section(text, "用户反馈区")
    if not fb_section.strip():
        fb_section = text

    fb_fields = [
        ("praise", [r'用户为什么选择', r'为什么选择它', r'用户选择.*原因', r'选择.*主要原因', r'正面反馈']),
        ("complaints", [r'用户为什么放弃', r'为什么放弃它', r'用户放弃.*原因', r'放弃.*主要原因', r'不满.*原因', r'负面反馈']),
        ("community_discussion", [r'社区.*讨论', r'典型讨论', r'论坛.*讨论']),
    ]
    for fb_key, keywords in fb_fields:
        value = _find_field(fb_section, keywords)
        if not value:
            value = _extract_field(fb_section, fb_key)
        source = ""
        if value:
            src_match = re.search(r'\[反馈源:\s*([^\]|]+)', value)
            if not src_match:
                src_match = re.search(r'\[来源:\s*([^\]|]+)', value)
            if src_match:
                source = src_match.group(1).strip()
        card.user_feedback[fb_key] = {
            "text": value or "未找到相关讨论",
            "source": source,
            "confidence": _confidence_from_text(fb_section),
        }

    # --- 推断区 ---
    inf_section = _extract_section(text, "推断区")

    for inf_key, inf_label in [
        ("strongest_point", "产品最强的地方"),
        ("weakness", "明显的短板"),
        ("overlap_detail", "与调研项目的重合度"),
        ("design_to_learn", "值得学习的设计"),
        ("not_to_copy", "不应该照搬的部分"),
    ]:
        value = _extract_field(inf_section, inf_label)
        if value:
            # 清理 [推断] 标记
            value = re.sub(r'\s*\[推断\]', '', value).strip()

        # 特殊处理 overlap
        if inf_key == "overlap_detail" and value:
            overlap_level = "medium"
            for keyword, level in [
                ("极高", "extremely_high"), ("高", "high"),
                ("中高", "medium_high"), ("中", "medium"), ("低", "low"),
            ]:
                if keyword in value:
                    overlap_level = level
                    break
            card.inference["overlap"] = overlap_level

        card.inference[inf_key] = value or ""

    return card


# ============================================================
# 报告解析
# ============================================================

def parse_report(report_path: Path, cards_dir: Path) -> dict:
    """解析报告文件，提取项目定义、竞品列表、分析、差异化、Gate 等信息。"""
    if not report_path.exists():
        return {}

    text = report_path.read_text(encoding="utf-8")
    data: dict = {}

    # --- §1 项目定义 ---
    s1 = _extract_report_section(text, "§1")
    if s1:
        # 提取 blockquote 内容
        bq = re.search(r'>\s*(.+)', s1)
        if bq:
            data["project_definition"] = bq.group(1).strip()
        data["project_section"] = s1

    # --- §2 竞品列表 ---
    s2 = _extract_report_section(text, "§2")
    competitors = []
    if s2:
        # 跟踪当前子段落判断竞品类型
        current_type = "direct"
        for line in s2.split('\n'):
            line_stripped = line.strip()
            # 检测子标题切换类型
            if line_stripped.startswith('###'):
                heading = line_stripped.lower()
                if '直接' in heading:
                    current_type = "direct"
                elif '间接' in heading:
                    current_type = "indirect"
                elif '替代' in heading:
                    current_type = "alternative"
                elif '相邻' in heading:
                    current_type = "adjacent"
                continue

            if not line_stripped.startswith('|') or not line_stripped.endswith('|'):
                continue
            cells = [c.strip() for c in line_stripped.split('|')]
            # 表格结构: | # | 产品 | 一句话定位 | 四维总分 | 来源 |
            if len(cells) >= 6 and cells[1].strip().isdigit():
                idx = int(cells[1].strip())
                name = cells[2].strip()
                # 移除 markdown 链接格式 [text](url) → text
                name = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', name)
                one_liner = cells[3].strip()
                score_str = cells[4].strip()
                score = int(score_str) if score_str.isdigit() else 0
                source = cells[5].strip()
                competitors.append({
                    "index": idx,
                    "name": name,
                    "one_liner": one_liner,
                    "score_total": score,
                    "source": source,
                    "type": current_type,
                })

    data["competitors_raw"] = competitors

    # --- §4 市场共识 ---
    s4 = _extract_report_section(text, "§4")
    consensus = []
    if s4:
        # 格式1: [🟢] **规律描述**：具体说明
        for item in re.finditer(r'\[(?:🟢|🟡|🔴)\]\s*\*\*(.+?)\*\*[：:]\s*(.+?)(?=\n\[(?:🟢|🟡|🔴)\]|\n\n(?:\[|###)|\Z)', s4, re.DOTALL):
            consensus.append({
                "text": f"{item.group(1)}: {item.group(2).strip()}",
                "confidence": _confidence_from_text(item.group(0)),
            })
        # 格式2: 1. **规律描述**：具体说明 (numbered)
        if not consensus:
            for item in re.finditer(r'\d+\.\s*\*\*(.+?)\*\*[：:]\s*(.+?)(?=\n\d+\.|\n\n|\Z)', s4, re.DOTALL):
                consensus.append({
                    "text": f"{item.group(1)}: {item.group(2).strip()}",
                    "confidence": _confidence_from_text(item.group(0)),
                })
    data["market_consensus"] = consensus

    # --- §5 未满足需求 ---
    s5 = _extract_report_section(text, "§5")
    unmet_needs = []
    if s5:
        # 格式1: [🟢 强证据] **需求描述**：具体说明
        for item in re.finditer(r'\[(?:🟢|🟡|🔴)[^]]*\]\s*\*\*(.+?)\*\*[：:]\s*(.+?)(?=\n\[(?:🟢|🟡|🔴)\]|\n\n(?:\[|###)|\Z)', s5, re.DOTALL):
            evidence = "medium"
            if "强证据" in item.group(0) or "🟢" in item.group(0):
                evidence = "strong"
            elif "弱证据" in item.group(0) or "🔴" in item.group(0):
                evidence = "weak"
            unmet_needs.append({
                "text": f"{item.group(1)}: {item.group(2).strip()}",
                "evidence_level": evidence,
            })
        # 格式2: 1. **需求描述**：具体说明 (numbered)
        if not unmet_needs:
            for item in re.finditer(r'\d+\.\s*\*\*(.+?)\*\*[：:]\s*(.+?)(?=\n\d+\.|\n\n|\Z)', s5, re.DOTALL):
                evidence = "medium"
                if "强证据" in item.group(0) or "🟢" in item.group(0):
                    evidence = "strong"
                elif "弱证据" in item.group(0) or "🔴" in item.group(0):
                    evidence = "weak"
                unmet_needs.append({
                    "text": f"{item.group(1)}: {item.group(2).strip()}",
                    "evidence_level": evidence,
                })
    data["unmet_needs"] = unmet_needs

    # --- §6 差异化 ---
    s6 = _extract_report_section(text, "§6")
    differentiation = []
    if s6:
        for direction_block in re.finditer(
            r'###?\s*(?:方向\s*\d|差异化方向\s*\d)[：:]\s*(.+?)(?=\n###?\s*(?:方向|差异化)|\n##\s|\Z)',
            s6, re.DOTALL
        ):
            direction_name = direction_block.group(1).strip()
            block = direction_block.group(0)

            # 提取评分
            scores = {"user_value": 0, "evidence_strength": 0, "dev_cost": 0, "replicability": 0}
            score_row = re.search(r'\|\s*[^|]+\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|', block)
            if score_row:
                scores = {
                    "user_value": int(score_row.group(1)),
                    "evidence_strength": int(score_row.group(2)),
                    "dev_cost": int(score_row.group(3)),
                    "replicability": int(score_row.group(4)),
                    "total": sum(int(g) for g in score_row.groups()),
                }

            # 提取句式
            sentence = ""
            sent_match = re.search(r'句式[：:]\s*(.+?)(?=\n|$)', block)
            if sent_match:
                sentence = sent_match.group(1).strip()

            differentiation.append({
                "direction": direction_name,
                "scores": scores,
                "sentence": sentence,
            })
    data["differentiation"] = differentiation

    # --- Gate ---
    gate_section = _extract_section(text, "质量门结论") or ""
    gate_result = "UNKNOWN"
    if "PASS" in gate_section:
        gate_result = "PASS"
    elif "SOFT" in gate_section:
        gate_result = "SOFT_PASS"
    elif "FAIL" in gate_section:
        gate_result = "FAIL"

    # 提取覆盖率
    cov_match = re.search(r'(\d+\.?\d*)%', gate_section)
    coverage_pct = float(cov_match.group(1)) if cov_match else 0.0

    # 提取来源多样性
    div_match = re.search(r'(\d+)/4', gate_section)
    diversity_count = int(div_match.group(1)) if div_match else 0

    data["quality_gate_raw"] = {
        "result": gate_result,
        "coverage_pct": coverage_pct,
        "diversity_count": diversity_count,
    }

    # --- 反同质化 ---
    appendix_b = _extract_report_section(text, "附录 B")
    anti_homo_score = "unknown"
    if "🟢" in appendix_b:
        anti_homo_score = "green"
    elif "🟡" in appendix_b:
        anti_homo_score = "yellow"
    elif "🟠" in appendix_b:
        anti_homo_score = "orange"
    elif "🔴" in appendix_b:
        anti_homo_score = "red"

    data["anti_homogenization_score"] = anti_homo_score

    return data


# ============================================================
# 构建 research-data.json
# ============================================================

def build_research_data(report_dir: Path) -> dict:
    """从调研目录构建完整的研究数据结构。"""
    cards_dir = report_dir / "cards"
    report_path = report_dir / "report.md"

    # 解析卡片
    cards: list[CardData] = []
    if cards_dir.exists():
        for cf in sorted(cards_dir.glob("*.md")):
            cards.append(parse_card(cf))

    # 解析报告
    report_data = parse_report(report_path, cards_dir)

    # 提取项目名
    topic = report_dir.name
    text = report_path.read_text(encoding="utf-8") if report_path.exists() else ""
    m = re.search(r'^#\s*(.+)$', text, re.MULTILINE)
    if m:
        topic = m.group(1).replace("竞品调研报告", "").strip()

    # --- 构建 JSON ---
    now = datetime.now(timezone.utc).isoformat()

    # meta
    meta = {
        "version": "2.2",
        "generated": now,
        "mode": "quick",  # 从文件名或内容推断
        "languages": ["zh", "en"],
        "topic": topic,
        "report_dir": str(report_dir),
        "card_count": len(cards),
        "source_count": 0,
    }
    if "深度" in text or "deep" in text.lower():
        meta["mode"] = "deep"

    # project
    project = {
        "name": topic,
        "definition": report_data.get("project_definition", ""),
        "target_users": "",
        "problem": "",
        "scenario": "",
        "current_solutions": "",
        "core_features": "",
        "market_scope": "双语",
        "constraints": "",
        "hypothesized_differentiator": "",
    }

    # competitors
    competitors = []
    for i, cr in enumerate(report_data.get("competitors_raw", [])):
        card = next((c for c in cards if c.competitor_id.lower() == cr["name"].lower()), None)
        status = "active"
        if card and card.facts.get("operational_status", {}).get("text", ""):
            st = card.facts["operational_status"]["text"]
            if "停止" in st or "停更" in st:
                status = "inactive"
            elif "未知" in st or "确认" not in st:
                status = "unknown"

        competitors.append({
            "id": cr["name"].lower().replace(" ", "-"),
            "name": cr["name"],
            "type": cr.get("type", "direct"),
            "one_liner": cr.get("one_liner", ""),
            "score": {
                "relevance": 0,
                "activity": 0,
                "user_overlap": 0,
                "learnability": 0,
                "total": cr.get("score_total", 0),
            },
            "source": cr.get("source", ""),
            "status": status,
            "confidence": "medium",
            "last_active_evidence": "",
            "researched_date": datetime.now().strftime("%Y-%m-%d"),
            "card_file": f"cards/{cr['name'].lower().replace(' ', '-')}.md",
            "evidence_file": None,
        })

    # product_cards
    product_cards = []
    for card in cards:
        product_cards.append({
            "competitor_id": card.competitor_id,
            "facts": card.facts,
            "user_feedback": card.user_feedback,
            "inference": card.inference,
        })

    # claims_and_evidence
    claims = []
    claim_id = 0
    for card in cards:
        cid = card.competitor_id
        for field_key, field_data in card.facts.items():
            if field_data.get("text") and field_data["text"] != "未找到公开信息":
                claim_id += 1
                claims.append({
                    "id": f"claim-{cid}-{claim_id:03d}",
                    "competitor_id": cid,
                    "field": field_key,
                    "claim": field_data["text"][:200],
                    "type": "fact",
                    "source_description": field_data.get("source_url", ""),
                    "source_url": field_data.get("source_url", ""),
                    "source_type": _classify_source_type(field_data.get("source_url", "")),
                    "confidence": field_data.get("confidence", "medium"),
                    "verified_date": datetime.now().strftime("%Y-%m-%d"),
                })
        for fb_key, fb_data in card.user_feedback.items():
            if fb_data.get("text") and "未找到" not in fb_data["text"]:
                claim_id += 1
                claims.append({
                    "id": f"claim-{cid}-{claim_id:03d}",
                    "competitor_id": cid,
                    "field": fb_key,
                    "claim": fb_data["text"][:200],
                    "type": "user_feedback",
                    "source_description": fb_data.get("source", ""),
                    "source_url": "",
                    "source_type": _classify_source_type(fb_data.get("source", "")),
                    "confidence": fb_data.get("confidence", "medium"),
                    "verified_date": datetime.now().strftime("%Y-%m-%d"),
                })

    # analysis
    analysis = {
        "market_consensus": report_data.get("market_consensus", []),
        "unmet_needs": report_data.get("unmet_needs", []),
    }

    # differentiation
    differentiation = report_data.get("differentiation", [])

    # quality_gate
    gate_raw = report_data.get("quality_gate_raw", {})
    quality_gate = {
        "result": gate_raw.get("result", "UNKNOWN"),
        "conditions_pass": 0,
        "conditions_total": 3,
        "conditions": {
            "evidence_coverage": {
                "hard_fields_searched": True,
                "soft_coverage_pct": gate_raw.get("coverage_pct", 0),
                "passed": gate_raw.get("coverage_pct", 0) >= 60,
            },
            "source_diversity": {
                "types_found": [],
                "product_type_sources_met": True,
                "passed": gate_raw.get("diversity_count", 0) >= 2,
            },
            "claim_confidence": {
                "green_plus_yellow_pct": None,
                "applicable": False,
                "passed": None,
            },
            "counter_evidence": {
                "directions_covered": len(differentiation) if differentiation else 1,
                "required": 1,
                "passed": True,
            },
        },
        "anti_homogenization": {
            "score": report_data.get("anti_homogenization_score", "unknown"),
            "questions": [],
        },
    }
    # 计算通过条件数
    passing = [
        quality_gate["conditions"]["evidence_coverage"]["passed"],
        quality_gate["conditions"]["source_diversity"]["passed"],
        quality_gate["conditions"]["counter_evidence"]["passed"],
    ]
    quality_gate["conditions_pass"] = sum(1 for p in passing if p)

    # sources (从 claims 去重)
    sources = []
    seen_urls = set()
    for claim in claims:
        url = claim.get("source_url", "")
        if url and url not in seen_urls and url != "未找到公开信息":
            seen_urls.add(url)
            sources.append({
                "url": url,
                "type": claim["source_type"],
                "used_for": [claim["field"]],
                "quality": "primary" if claim["source_type"] == "official" else "secondary",
                "freshness": claim["verified_date"],
                "notes": claim.get("source_description", ""),
            })

    meta["source_count"] = len(sources)

    return {
        "meta": meta,
        "project": project,
        "competitors": competitors,
        "product_cards": product_cards,
        "claims_and_evidence": claims,
        "analysis": analysis,
        "differentiation": differentiation,
        "quality_gate": quality_gate,
        "sources": sources,
    }


# ============================================================
# CLI
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="Research Data Builder — 从调研产物构建 research-data.json",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python build_research_data.py ./2026-07-20-ai-news
  python build_research_data.py ./2026-07-20-ai-news --output my-data.json
  python build_research_data.py ./2026-07-20-ai-news --pretty
        """,
    )
    parser.add_argument("report_dir", help="调研报告目录")
    parser.add_argument("--output", default="research-data.json",
                        help="输出文件路径（默认: 目录下 research-data.json）")
    parser.add_argument("--pretty", action="store_true",
                        help="美化 JSON 输出（缩进）")

    args = parser.parse_args()
    report_dir = Path(args.report_dir)

    if not report_dir.exists():
        print(f"[ERROR] 目录不存在: {report_dir}", file=sys.stderr)
        sys.exit(1)

    data = build_research_data(report_dir)

    # 输出路径
    if not Path(args.output).is_absolute():
        output_path = report_dir / args.output
    else:
        output_path = Path(args.output)

    indent = 2 if args.pretty else None
    output_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=indent),
        encoding="utf-8",
    )
    print(f"[OK] research-data.json → {output_path}")
    print(f"    竞品: {data['meta']['card_count']} | 断言: {len(data['claims_and_evidence'])} | 来源: {data['meta']['source_count']}")


if __name__ == "__main__":
    main()
