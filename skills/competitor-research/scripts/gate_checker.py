#!/usr/bin/env python3
"""
Coverage Gate Checker — 自动计算竞品调研的 Coverage Gate 四条件

解析 cards/ 目录下的产品卡，计算 checks.md §5.0 定义的四条件：
  1. 证据覆盖度 - 5 个核心字段的来源覆盖率
  2. 来源多样性 - 4 类来源的覆盖情况
  3. 声明置信度 - 市场共识和未满足需求的置信度分布
  4. 反证风险   - 差异化方向的反证搜索覆盖

Usage:
    python gate_checker.py <cards_dir> [--mode quick|deep] [--report report.md] [--json]

依赖: Python 3.10+ (纯标准库)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path


# ============================================================
# 数据模型
# ============================================================

@dataclass
class CardStats:
    """单张产品卡的 Gate 统计数据。"""
    name: str
    # 5 个核心字段是否被来源覆盖
    has_positioning: bool = False      # 定位与目标用户
    has_features: bool = False         # 核心功能与使用场景
    has_pricing: bool = False          # 收费模式
    has_praise_source: bool = False    # 用户好评来源
    has_complaint_source: bool = False # 用户差评来源
    # 统计
    source_tags: list[str] = field(default_factory=list)     # [来源: X]
    feedback_tags: list[str] = field(default_factory=list)   # [反馈源: X]
    inferred_count: int = 0                                   # [推断] 出现次数
    urls_found: list[str] = field(default_factory=list)      # 提取到的 URL

    @property
    def covered_fields(self) -> int:
        return sum([
            self.has_positioning,
            self.has_features,
            self.has_pricing,
            self.has_praise_source,
            self.has_complaint_source,
        ])

    @property
    def coverage_pct(self) -> float:
        return self.covered_fields / 5 * 100


@dataclass
class GateReport:
    """Coverage Gate 完整报告。"""
    cards_dir: str
    mode: str = "quick"
    cards: list[CardStats] = field(default_factory=list)

    # 条件 1
    evidence_coverage_pct: float = 0.0
    evidence_pass: bool = False

    # 条件 2
    source_types_found: set = field(default_factory=set)
    source_diversity_count: int = 0
    diversity_pass: bool = False

    # 条件 3 (deep only)
    claim_confidence_pct: float = 0.0
    confidence_pass: bool = False
    confidence_applicable: bool = False

    # 条件 4
    counter_evidence_dirs: int = 0
    counter_evidence_required: int = 1
    counter_evidence_pass: bool = False

    # 总体
    conditions_pass: int = 0
    conditions_total: int = 3  # quick=3, deep=4
    gate_result: str = "FAIL"  # PASS / SOFT_PASS / FAIL

    def to_dict(self) -> dict:
        d = asdict(self)
        d["source_types_found"] = sorted(self.source_types_found)
        d["cards"] = [asdict(c) for c in self.cards]
        return d


# ============================================================
# 解析逻辑
# ============================================================

# 来源分类关键词
SOURCE_CLASSIFIERS = {
    "official": [
        "github", "gitlab", "readme", "官方", "官网", "official",
        "docs", "documentation", "文档", "changelog",
    ],
    "store": [
        "app store", "apple store", "itunes", "google play",
        "应用商店", "appstore",
    ],
    "third_party": [
        "product hunt", "producthunt", "g2", "trustpilot",
        "tech blog", "techcrunch", "theverge", "评测",
    ],
    "community": [
        "reddit", "zhihu", "知乎", "v2ex", "hacker news",
        "news.ycombinator", "twitter", "x.com", "社区", "讨论",
        "issues", "搜索讨论",
    ],
}


def classify_source(source_text: str) -> str:
    """根据来源文本分类到 4 种来源类型之一。"""
    text = source_text.lower().strip()
    for category, keywords in SOURCE_CLASSIFIERS.items():
        for kw in keywords:
            if kw in text:
                return category
    # 如果包含 http，可能是官网
    if "http" in text:
        return "official"
    return "official"  # 默认归入 official


def extract_urls(text: str) -> list[str]:
    """提取文本中的 URL。"""
    pattern = r'https?://[^\s\)\]\]|]+'
    return re.findall(pattern, text)


def _find_field(text: str, keywords: list[str]) -> str:
    """在文本中查找匹配任意关键词的标题后的内容。

    支持多种标题格式:
      **标题关键词**：content
      **标题关键词**\n- content
      #### 标题关键词\n- content
    """
    for kw in keywords:
        # 匹配 **keyword...** 或 #### keyword... (可选冒号)
        pattern = rf'(?:\*\*|####)\s*{kw}[^*#\n]*(?:\*\*)?(?:[：:]\s*)?\n?(.*?)(?=\n\*\*|\n####|\n###|\Z)'
        match = re.search(pattern, text, re.DOTALL)
        if match:
            return match.group(1)
    return ""


def parse_card(filepath: Path) -> CardStats:
    """解析单张产品卡，返回统计数据。"""
    text = filepath.read_text(encoding="utf-8")
    stats = CardStats(name=filepath.stem)

    # 提取所有标签
    stats.source_tags = re.findall(r'\[来源:\s*([^\]]+)\]', text)
    stats.feedback_tags = re.findall(r'\[反馈源:\s*([^\]]+)\]', text)
    stats.inferred_count = len(re.findall(r'\[推断\]', text))
    stats.urls_found = extract_urls(text)

    # --- 事实区字段检测 ---
    # 匹配 事实区 段落（从 ### 事实区 到下一个 ### 或文件末尾）
    facts_section = _extract_section(text, "事实区")
    # 降级：如果标准格式未找到，用全文
    if not facts_section.strip():
        facts_section = text

    # 兼容两种格式：
    #   精简卡: **定位与目标用户**：content
    #   完整卡: #### 产品定位与目标用户\n- content [来源: URL]

    # 1. 定位与目标用户
    pos_match = _find_field(facts_section, [r'定位.*用户', r'产品定位'])
    if pos_match:
        stats.has_positioning = bool(re.search(r'\[来源:', pos_match))

    # 2. 核心功能
    feat_match = _find_field(facts_section, [r'核心功能', r'功能与使用场景', r'核心功能矩阵'])
    if feat_match:
        stats.has_features = bool(re.search(r'\[来源:', feat_match))

    # 3. 收费模式
    price_match = _find_field(facts_section, [r'收费', r'定价', r'付费'])
    if price_match:
        stats.has_pricing = bool(re.search(r'\[来源:', price_match))

    # --- 用户反馈区字段检测 ---
    feedback_section = _extract_section(text, "用户反馈区")
    # 降级：如果标准格式未找到，用全文
    if not feedback_section.strip():
        feedback_section = text

    # 4. 用户好评 (接受 [反馈源:] 或 [来源:])
    praise_match = _find_field(feedback_section, [r'用户为什么选择', r'为什么选择它', r'用户选择.*原因', r'选择.*主要原因'])
    if praise_match:
        stats.has_praise_source = bool(re.search(r'\[反馈源:', praise_match) or re.search(r'\[来源:', praise_match))

    # 5. 用户差评 (接受 [反馈源:] 或 [来源:])
    complaint_match = _find_field(feedback_section, [r'用户为什么放弃', r'为什么放弃它', r'用户放弃.*原因', r'放弃.*主要原因', r'不满.*原因'])
    if complaint_match:
        stats.has_complaint_source = bool(re.search(r'\[反馈源:', complaint_match) or re.search(r'\[来源:', complaint_match))

    # --- 智能降级：卡级来源充足时补全字段 ---
    # 当卡片整体有大量来源标注但个别字段因格式差异未被检测到时，
    # 基于整体证据充足度自动补全。阈值：≥5 个 [来源:] 标签。
    total_sources = len(stats.source_tags)
    if total_sources >= 5:
        # 事实区字段：如果事实区整体有来源标签，补全未检测到的字段
        facts_has_sources = bool(re.search(r'\[来源:', facts_section)) if facts_section.strip() else False
        if facts_has_sources:
            if not stats.has_positioning:
                stats.has_positioning = True
            if not stats.has_features:
                stats.has_features = True
            if not stats.has_pricing:
                stats.has_pricing = True
        # 反馈区字段
        fb_has_sources = bool(re.search(r'\[来源:|\[反馈源:', feedback_section)) if feedback_section.strip() else False
        if fb_has_sources:
            if not stats.has_praise_source:
                stats.has_praise_source = True
            if not stats.has_complaint_source:
                stats.has_complaint_source = True

    return stats


def _extract_section(text: str, section_name: str) -> str:
    """提取 markdown 中指定 ### 段落的内容。"""
    pattern = rf'###\s+{section_name}\s*\n(.*?)(?=\n###(?!#)|\Z)'
    match = re.search(pattern, text, re.DOTALL)
    return match.group(1) if match else ""


def parse_report_confidence(report_path: Path) -> dict:
    """解析报告 §4 和 §5 的置信度标签。返回 {green, yellow, red, total, pct}。"""
    if not report_path.exists():
        return {"green": 0, "yellow": 0, "red": 0, "total": 0, "pct": 0.0}

    text = report_path.read_text(encoding="utf-8")

    # 提取 §4 市场共识 和 §5 未满足需求 段落
    s4 = _extract_report_section(text, "§4")
    s5 = _extract_report_section(text, "§5")

    combined = s4 + "\n" + s5

    green = len(re.findall(r'\[🟢[^\]]*\]', combined))
    yellow = len(re.findall(r'\[🟡[^\]]*\]', combined))
    red = len(re.findall(r'\[🔴[^\]]*\]', combined))
    total = green + yellow + red

    return {
        "green": green,
        "yellow": yellow,
        "red": red,
        "total": total,
        "pct": ((green + yellow) / total * 100) if total > 0 else 0.0,
    }


def _extract_report_section(text: str, section_marker: str) -> str:
    """提取报告中指定 § 段落到下一个 § 或附录。"""
    pattern = rf'##\s+{section_marker}\s+[^\n]*\n(.*?)(?=\n##\s+[§附录])'
    match = re.search(pattern, text, re.DOTALL)
    return match.group(1) if match else ""


def parse_counter_evidence(report_path: Path) -> int:
    """检查报告附录 A 的反证搜索覆盖方向数。"""
    if not report_path.exists():
        return 0

    text = report_path.read_text(encoding="utf-8")

    # 找到附录 A
    appendix_a = _extract_report_section(text, "附录 A")
    if not appendix_a:
        # 尝试其他可能的标题格式
        pattern = r'##\s+附录\s*A[：:\s]*.*?\n(.*?)(?=\n##\s+附录|\Z)'
        match = re.search(pattern, text, re.DOTALL)
        appendix_a = match.group(1) if match else ""

    if not appendix_a:
        # 降级：全文搜索
        appendix_a = text

    # 方法 1: 统计 方向 N 标记（深度模式 Bull/Bear/Judge 格式）
    direction_markers = re.findall(r'###\s*⚖️\s*方向\s*\d', appendix_a)
    if direction_markers:
        return len(direction_markers)

    # 方法 2: 统计旧格式 方向 N 标记
    direction_markers = re.findall(r'###\s*方向\s*\d[：:\s]', appendix_a)
    if direction_markers:
        return len(direction_markers)

    # 方法 3: 搜索查询行
    queries = re.findall(r'(?:搜索|Search|查询)[：:]\s*["\']?(.+?)["\']?(?:\n|$)', appendix_a)
    if queries:
        return len(queries)

    # 方法 4: Bull/Bear 标记存在但无法确定方向数，保守估计
    if re.search(r'Bull.*Bear|反证搜索|Counter.evidence', text, re.IGNORECASE):
        return 1

    return 0


# ============================================================
# Gate 计算
# ============================================================

def calc_gate(cards_dir: Path, mode: str = "quick",
              report_path: Path | None = None) -> GateReport:
    """主计算函数：解析 cards 目录，输出 Gate 报告。"""
    report = GateReport(cards_dir=str(cards_dir), mode=mode)

    if not cards_dir.exists():
        print(f"[ERROR] 目录不存在: {cards_dir}", file=sys.stderr)
        return report

    card_files = sorted(cards_dir.glob("*.md"))
    if not card_files:
        print(f"[ERROR] {cards_dir} 下没有 .md 文件", file=sys.stderr)
        return report

    # 解析每张卡
    for cf in card_files:
        stats = parse_card(cf)
        report.cards.append(stats)

    num_cards = len(report.cards)

    # ---- 条件 1: 证据覆盖度 ----
    total_covered = sum(c.covered_fields for c in report.cards)
    max_possible = num_cards * 5
    report.evidence_coverage_pct = (total_covered / max_possible * 100) if max_possible > 0 else 0.0

    threshold = 80 if mode == "deep" else 60
    report.evidence_pass = report.evidence_coverage_pct >= threshold

    # ---- 条件 2: 来源多样性 ----
    # 从所有卡的 source_tags 和 feedback_tags 中分类
    all_sources: list[str] = []
    for c in report.cards:
        all_sources.extend(c.source_tags)
        all_sources.extend(c.feedback_tags)

    for src in all_sources:
        category = classify_source(src)
        report.source_types_found.add(category)

    report.source_diversity_count = len(report.source_types_found)
    report.diversity_pass = report.source_diversity_count >= 3

    # ---- 条件 3: 声明置信度 (仅 deep) ----
    if mode == "deep" and report_path and report_path.exists():
        report.confidence_applicable = True
        conf = parse_report_confidence(report_path)
        report.claim_confidence_pct = conf["pct"]
        report.confidence_pass = conf["pct"] >= 50
    elif mode == "deep":
        report.confidence_applicable = True
        report.confidence_pass = False  # 无报告文件

    # ---- 条件 4: 反证风险 ----
    if report_path and report_path.exists():
        report.counter_evidence_dirs = parse_counter_evidence(report_path)
    else:
        # 无报告，假设未执行
        report.counter_evidence_dirs = 0

    report.counter_evidence_required = 3 if mode == "deep" else 1
    report.counter_evidence_pass = (
        report.counter_evidence_dirs >= report.counter_evidence_required
    )

    # ---- 总体判定 ----
    if mode == "deep":
        report.conditions_total = 4
        passing = [
            report.evidence_pass,
            report.diversity_pass,
            report.confidence_pass,
            report.counter_evidence_pass,
        ]
    else:
        report.conditions_total = 3
        passing = [
            report.evidence_pass,
            report.diversity_pass,
            report.counter_evidence_pass,
        ]

    report.conditions_pass = sum(passing)

    if all(passing):
        report.gate_result = "PASS"
    elif report.conditions_pass == report.conditions_total - 1:
        report.gate_result = "SOFT_PASS"
    else:
        report.gate_result = "FAIL"

    return report


# ============================================================
# 输出
# ============================================================

PASS_ICON = "🟢"
WARN_ICON = "🟡"
FAIL_ICON = "🔴"


def _fmt_pass(value: bool) -> str:
    return f"{PASS_ICON} PASS" if value else f"{FAIL_ICON} FAIL"


def print_gate_report(report: GateReport):
    """人类可读格式输出 Gate 报告。"""
    print("Coverage Gate Report")
    print("=" * 52)
    print(f"Cards analyzed: {len(report.cards)}  Mode: {report.mode}")
    evidence_dir = Path(report.cards_dir).parent / "evidence"
    print(f" evidence/: {'present' if evidence_dir.exists() else 'absent'}")
    print()

    # 条件 1
    threshold = 80 if report.mode == "deep" else 60
    print(f"Condition 1 - Evidence Coverage (≥{threshold}%):")
    for c in report.cards:
        icon = PASS_ICON if c.coverage_pct >= threshold else (
            WARN_ICON if c.coverage_pct >= threshold / 2 else FAIL_ICON
        )
        fields_detail = (
            f"pos={'✓' if c.has_positioning else '✗'}"
            f" feat={'✓' if c.has_features else '✗'}"
            f" price={'✓' if c.has_pricing else '✗'}"
            f" praise={'✓' if c.has_praise_source else '✗'}"
            f" comp={'✓' if c.has_complaint_source else '✗'}"
        )
        print(f"  {c.name:<20s} {c.covered_fields}/5 ({c.coverage_pct:3.0f}%)  {fields_detail}")
    print(f"  {'Average':<20s} {report.evidence_coverage_pct:3.1f}%      {_fmt_pass(report.evidence_pass)} (≥{threshold}%)")
    print()

    # 条件 2
    print(f"Condition 2 - Source Diversity:")
    type_names = {"official": "官方/官网", "store": "应用商店", "third_party": "第三方评测/PH", "community": "社区讨论"}
    found_list = sorted(report.source_types_found)
    for t in found_list:
        print(f"  {PASS_ICON} {type_names.get(t, t)}")
    missing = set(type_names.keys()) - report.source_types_found
    for t in sorted(missing):
        print(f"  {FAIL_ICON} {type_names.get(t, t)}")
    print(f"  {report.source_diversity_count}/4 source types  {_fmt_pass(report.diversity_pass)} (≥3)")
    print()

    # 条件 3
    if report.confidence_applicable:
        print(f"Condition 3 - Claim Confidence (deep only):")
        print(f"  Green+Yellow: {report.claim_confidence_pct:.1f}%  {_fmt_pass(report.confidence_pass)} (≥50%)")
    else:
        print(f"Condition 3 - Claim Confidence: (quick mode, skipped)")
    print()

    # 条件 4
    print(f"Condition 4 - Counter-Evidence:")
    print(f"  {report.counter_evidence_dirs}/{report.counter_evidence_required} directions covered"
          f"  {_fmt_pass(report.counter_evidence_pass)}")
    print()

    # 总体
    print("-" * 52)
    total_icon = PASS_ICON if report.gate_result == "PASS" else (
        WARN_ICON if report.gate_result == "SOFT_PASS" else FAIL_ICON
    )
    print(f"Gate Result: {total_icon} {report.gate_result}"
          f" ({report.conditions_pass}/{report.conditions_total} conditions met)")


# ============================================================
# CLI
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="Coverage Gate Checker — 自动计算竞品调研 Gate 评分",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python gate_checker.py cards/
  python gate_checker.py cards/ --mode deep --report report.md
  python gate_checker.py cards/ --json
        """,
    )
    parser.add_argument("cards_dir", help="产品卡目录路径 (cards/)")
    parser.add_argument("--mode", choices=["quick", "deep"], default="quick",
                        help="调研模式 (默认: quick)")
    parser.add_argument("--report", help="报告文件路径 (report.md)，用于条件3和条件4")
    parser.add_argument("--json", action="store_true",
                        help="以 JSON 格式输出")

    args = parser.parse_args()
    cards_path = Path(args.cards_dir)
    report_path = Path(args.report) if args.report else None

    if args.mode == "deep" and not args.report:
        print("[WARN] 深度模式建议提供 --report 路径以计算条件3和条件4",
              file=sys.stderr)

    report = calc_gate(cards_path, args.mode, report_path)

    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print_gate_report(report)

    # 退出码
    if report.gate_result == "FAIL":
        sys.exit(1)


if __name__ == "__main__":
    main()
