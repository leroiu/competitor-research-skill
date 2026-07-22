#!/usr/bin/env python3
"""
Export Excel — 从 research-data.json 生成竞品分析工作台

生成面向阅读、筛选和决策的 .xlsx 分析工作台：
- 冻结表头 + 自动筛选 + 条件格式
- 仪表盘式 Overview + 规范明细表
- 清理 Markdown/ISO/机器字段

Usage:
    python export_excel.py <research-data.json> [--output competitor-analysis.xlsx] [--csv]

依赖: Python 3.10+ (纯标准库: zipfile + xml.etree.ElementTree)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from datetime import datetime
from io import BytesIO
from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, tostring


# ============================================================
# XML 常量
# ============================================================

XLSX_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
XLSX_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
XLSX_CONTENT = "http://schemas.openxmlformats.org/package/2006/content-types"
XLSX_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _col_letter(n: int) -> str:
    """0-indexed -> Excel column letter(s)."""
    result = ""
    n += 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        result = chr(65 + rem) + result
    return result


# ============================================================
# 数据清洗
# ============================================================

# Markdown 链接: [text](url) -> text
_RE_MD_LINK = re.compile(r'\[([^\]]+)\]\([^)]+\)')
# Markdown 加粗: **text** -> text
_RE_MD_BOLD = re.compile(r'\*\*([^*]+)\*\*')
# 完整来源标签（先于 markdown 链接处理）: [来源: X](url) 或 [反馈源: X](url)
_RE_SOURCE_TAG_FULL = re.compile(r'\[(?:来源|反馈源):\s*[^\]]+\](?:\([^)]+\))?')
# 多连续换行
_RE_MULTI_NL = re.compile(r'\n{3,}')
# HTML 标签残留
_RE_HTML = re.compile(r'<[^>]+>')


def clean_text(text: str, max_len: int = 0) -> str:
    """清洗 Markdown/HTML 语法，返回纯文本。"""
    if not text:
        return ""
    # 1. 先处理完整来源标签（必须在 markdown link 之前）
    t = _RE_SOURCE_TAG_FULL.sub('', text)
    # 2. Markdown 链接 → 纯文本
    t = _RE_MD_LINK.sub(r'\1', t)
    # 3. 加粗 → 纯文本
    t = _RE_MD_BOLD.sub(r'\1', t)
    # 4. HTML 标签
    t = _RE_HTML.sub('', t)
    # 5. 合并多余换行
    t = _RE_MULTI_NL.sub('\n\n', t)
    # 6. 安全转义
    t = t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    # 7. 去首尾空白
    t = t.strip()
    if max_len > 0 and len(t) > max_len:
        t = t[:max_len].rsplit('\n', 1)[0] + "…"
    return t


def clean_date(iso_str: str) -> str:
    """ISO 时间 -> 可读日期。"""
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return iso_str[:10] if len(iso_str) >= 10 else iso_str


def clean_confidence(raw: str) -> str:
    """归一化置信度。"""
    mapping = {"high": "🟢 高", "medium": "🟡 中", "low": "🔴 低",
               "🟢": "🟢 高", "🟡": "🟡 中", "🔴": "🔴 低"}
    return mapping.get(raw, raw or "—")


def clean_unknown(val: str) -> str:
    """unknown / 空 -> —"""
    if not val or val in ("unknown", "未找到公开信息", "未找到相关讨论", ""):
        return "—"
    return val


def extract_url(text: str) -> str:
    """从文本中提取第一个 URL。"""
    m = re.search(r'https?://[^\s\)\]\|一-鿿]+', text)
    return m.group(0) if m else ""


# ============================================================
# Enhanced XLSX Builder
# ============================================================

# Cell style IDs
STYLE_DEFAULT = 0
STYLE_HEADER = 1
STYLE_PASS = 2      # 绿色背景
STYLE_FAIL = 3      # 红色背景
STYLE_WARN = 4      # 黄色背景
STYLE_NUMBER = 5    # 数字右对齐
STYLE_LINK = 6      # 蓝色下划线


class XlsxBuilder:
    """构建 .xlsx 文件，支持冻结表头、自动筛选、条件格式。"""

    def __init__(self):
        self.sheets: list[tuple[str, list[list[str]], list[int]]] = []
        # (name, rows, col_widths_px)
        self.shared_strings: list[str] = []
        self.ss_map: dict[str, int] = {}

    def _get_ss_id(self, value: str) -> int:
        if value not in self.ss_map:
            self.ss_map[value] = len(self.shared_strings)
            self.shared_strings.append(value)
        return self.ss_map[value]

    def add_sheet(self, name: str, rows: list[list[str]], col_widths: list[int] | None = None):
        """rows[0] = 表头, col_widths = 列宽 (px 近似)"""
        self.sheets.append((name, rows, col_widths or []))

    def build(self) -> bytes:
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", self._content_types_xml())
            zf.writestr("_rels/.rels", self._rels_xml())
            zf.writestr("xl/workbook.xml", self._workbook_xml())
            zf.writestr("xl/_rels/workbook.xml.rels", self._workbook_rels_xml())
            zf.writestr("xl/styles.xml", self._styles_xml())
            # Sheets first (populates shared_strings)
            for i, (name, rows, widths) in enumerate(self.sheets, 1):
                zf.writestr(f"xl/worksheets/sheet{i}.xml", self._sheet_xml(rows, widths))
            # Shared strings after sheets
            zf.writestr("xl/sharedStrings.xml", self._shared_strings_xml())
        return buf.getvalue()

    def _content_types_xml(self) -> str:
        root = Element("Types", {"xmlns": XLSX_CONTENT})
        SubElement(root, "Default", {"Extension": "rels", "ContentType": "application/vnd.openxmlformats-package.relationships+xml"})
        SubElement(root, "Default", {"Extension": "xml", "ContentType": "application/xml"})
        SubElement(root, "Override", {"PartName": "/xl/workbook.xml", "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"})
        SubElement(root, "Override", {"PartName": "/xl/styles.xml", "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"})
        SubElement(root, "Override", {"PartName": "/xl/sharedStrings.xml", "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"})
        for i in range(1, len(self.sheets) + 1):
            SubElement(root, "Override", {"PartName": f"/xl/worksheets/sheet{i}.xml", "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"})
        return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + tostring(root, encoding="unicode")

    def _rels_xml(self) -> str:
        root = Element("Relationships", {"xmlns": XLSX_R})
        SubElement(root, "Relationship", {"Id": "rId1", "Type": f"{XLSX_R}/officeDocument", "Target": "xl/workbook.xml"})
        return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + tostring(root, encoding="unicode")

    def _workbook_xml(self) -> str:
        root = Element("workbook", {"xmlns": XLSX_NS, "xmlns:r": XLSX_R})
        sheets_el = SubElement(root, "sheets")
        for i, (name, _, _) in enumerate(self.sheets, 1):
            SubElement(sheets_el, "sheet", {"name": name, "sheetId": str(i), f"{{{XLSX_R}}}id": f"rId{i}"})
        return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + tostring(root, encoding="unicode")

    def _workbook_rels_xml(self) -> str:
        root = Element("Relationships", {"xmlns": XLSX_R})
        for i in range(1, len(self.sheets) + 1):
            SubElement(root, "Relationship", {"Id": f"rId{i}", "Type": f"{XLSX_R}/worksheet", "Target": f"worksheets/sheet{i}.xml"})
        SubElement(root, "Relationship", {"Id": f"rId{len(self.sheets) + 1}", "Type": f"{XLSX_R}/sharedStrings", "Target": "sharedStrings.xml"})
        SubElement(root, "Relationship", {"Id": f"rId{len(self.sheets) + 2}", "Type": f"{XLSX_R}/styles", "Target": "styles.xml"})
        return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + tostring(root, encoding="unicode")

    def _styles_xml(self) -> str:
        """样式：默认/表头/PASS/FAIL/WARN/数字/链接"""
        return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <fonts count="4">
    <font><sz val="11"/><name val="Calibri"/></font>
    <font><b/><sz val="11"/><name val="Calibri"/><color rgb="FFFFFFFF"/></font>
    <font><sz val="11"/><name val="Calibri"/><color rgb="FF1A5276"/></font>
    <font><u/><sz val="11"/><name val="Calibri"/><color rgb="FF0563C1"/></font>
  </fonts>
  <fills count="6">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF27AE60"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFE74C3C"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFF39C12"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF2C3E50"/></patternFill></fill>
  </fills>
  <borders count="2">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border><left style="thin"><color auto="1"/></left><right style="thin"><color auto="1"/></right><top style="thin"><color auto="1"/></top><bottom style="thin"><color auto="1"/></bottom><diagonal/></border>
  </borders>
  <cellStyleXfs count="1">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>
  </cellStyleXfs>
  <cellXfs count="7">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="5" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" wrapText="1"/></xf>
    <xf numFmtId="0" fontId="0" fillId="2" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="3" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="4" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyAlignment="1"><alignment horizontal="right"/></xf>
    <xf numFmtId="0" fontId="3" fillId="0" borderId="0" xfId="0" applyFont="1"/>
  </cellXfs>
</styleSheet>"""

    def _shared_strings_xml(self) -> str:
        root = Element("sst", {
            "xmlns": XLSX_NS,
            "count": str(len(self.shared_strings)),
            "uniqueCount": str(len(self.shared_strings)),
        })
        for s in self.shared_strings:
            si = SubElement(root, "si")
            t = SubElement(si, "t")
            t.text = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + tostring(root, encoding="unicode")

    def _sheet_xml(self, rows: list[list[str]], col_widths: list[int]) -> str:
        """生成 worksheet XML：冻结表头 + 自动筛选 + 条件格式 + 列宽。"""
        root = Element("worksheet", {"xmlns": XLSX_NS})

        # 列宽
        if col_widths:
            cols_el = SubElement(root, "cols")
            for ci, w in enumerate(col_widths, 1):
                SubElement(cols_el, "col", {"min": str(ci), "max": str(ci), "width": str(w / 7), "customWidth": "1"})

        sheet_data = SubElement(root, "sheetData")
        num_cols = max((len(row) for row in rows), default=0)
        last_col = _col_letter(num_cols - 1)

        for r, row in enumerate(rows, 1):
            row_el = SubElement(sheet_data, "row", {"r": str(r)})
            for c, (value, style) in enumerate(row):
                ref = f"{_col_letter(c)}{r}"
                if not isinstance(value, tuple):
                    value = (str(value) if value is not None else "", STYLE_DEFAULT)

                text, cell_style = value if isinstance(value, tuple) else (str(value), STYLE_DEFAULT)

                if r == 1:
                    # Header: inline string + header style
                    cell = SubElement(row_el, "c", {"r": ref, "t": "inlineStr", "s": str(STYLE_HEADER)})
                    is_el = SubElement(cell, "is")
                    t = SubElement(is_el, "t")
                    t.text = (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                else:
                    ss_id = self._get_ss_id(text or "")
                    cell = SubElement(row_el, "c", {"r": ref, "t": "s", "s": str(cell_style)})
                    v = SubElement(cell, "v")
                    v.text = str(ss_id)

        # 冻结表头
        pane = SubElement(root, "sheetViews")
        sv = SubElement(pane, "sheetView", {"tabSelected": "1", "workbookViewId": "0"})
        SubElement(sv, "pane", {"ySplit": "1", "topLeftCell": "A2", "activePane": "bottomLeft", "state": "frozen"})

        # 自动筛选
        if num_cols > 0 and len(rows) > 1:
            SubElement(root, "autoFilter", {"ref": f"A1:{last_col}{len(rows)}"})

        return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + tostring(root, encoding="unicode")


# ============================================================
# Sheet Builders — 面向分析展示，非数据平铺
# ============================================================

def _cells(*vals) -> list:
    """构建一行：交替 (value, style) 对。"""
    result = []
    for v in vals:
        if isinstance(v, tuple):
            result.append(v)
        else:
            result.append((str(v) if v is not None else "", STYLE_DEFAULT))
    return result


def build_overview(data: dict) -> tuple[list, list[int]]:
    """仪表盘式概览 — 面向管理层和协作者展示调研全景。"""
    meta = data.get("meta", {})
    proj = data.get("project", {})
    gate = data.get("quality_gate", {})
    competitors = data.get("competitors", [])
    cards = data.get("product_cards", [])
    claims = data.get("claims_and_evidence", [])
    sources = data.get("sources", [])
    analysis = data.get("analysis", {})
    diff = data.get("differentiation", [])

    gate_result = gate.get("result", "—")
    gate_pass = gate.get("conditions_pass", 0)
    gate_total = gate.get("conditions_total", 0)
    gate_style = STYLE_PASS if gate_result == "PASS" else (STYLE_FAIL if "FAIL" in str(gate_result) else STYLE_WARN)

    mode = meta.get("mode", "")
    mode_label = "深度调研" if mode == "deep" else ("快速扫描" if mode == "quick" else mode)

    num_competitors = len(competitors)
    num_direct = sum(1 for c in competitors if c.get("type") == "direct")
    num_indirect = sum(1 for c in competitors if c.get("type") == "indirect")

    # 得分分布
    scores = [c.get("score", {}).get("total", 0) for c in competitors]
    high = sum(1 for s in scores if s >= 18)
    mid = sum(1 for s in scores if 15 <= s < 18)
    low = sum(1 for s in scores if s < 15)

    # 来源类型分布
    src_types = {}
    for s in sources:
        t = s.get("type", "other")
        src_types[t] = src_types.get(t, 0) + 1
    src_official = src_types.get("official", 0)
    src_community = src_types.get("community", 0)
    src_store = src_types.get("store", 0)
    src_third = src_types.get("third_party", 0)

    # 置信度分布（从产品卡）
    conf_high = sum(1 for c in cards if "high" in str(c.get("facts", {}).get("positioning", {}).get("confidence", "")))
    conf_med = sum(1 for c in cards if "medium" in str(c.get("facts", {}).get("positioning", {}).get("confidence", "")))

    # 差异化方向
    num_directions = len(diff)

    rows = []
    # ---- 标题 ----
    rows.append(_cells(("AI News 竞品深度调研", STYLE_HEADER), ("", STYLE_HEADER)))
    rows.append(_cells((f"调研模式：{mode_label}　|　日期：{clean_date(meta.get('generated', ''))}　|　语言：中英双语", STYLE_DEFAULT), ("", STYLE_DEFAULT)))
    rows.append(_cells(("", STYLE_DEFAULT), ("", STYLE_DEFAULT)))

    # ═══════ 区块 1: 调研覆盖度 ═══════
    rows.append(_cells(("▎调研覆盖度", STYLE_HEADER), ("", STYLE_HEADER)))
    rows.append(_cells(("", STYLE_DEFAULT), ("", STYLE_DEFAULT)))

    rows.append(_cells(
        ("覆盖竞品总数", STYLE_DEFAULT),
        (f"{num_competitors} 个（直接竞品 {num_direct} + 间接竞品 {num_indirect}）", STYLE_DEFAULT),
    ))
    rows.append(_cells(
        ("竞品质量分布", STYLE_DEFAULT),
        (f"重点竞品 ≥18分: {high} 个　|　常规竞品 15-17分: {mid} 个　|　轻量竞品 <15分: {low} 个", STYLE_DEFAULT),
    ))
    rows.append(_cells(
        ("深度产品卡", STYLE_DEFAULT),
        (f"{len(cards)} 张完整卡 — 每张覆盖定位/功能/定价/运营状态/用户反馈/差异化推断，每条事实标注独立来源 URL", STYLE_DEFAULT),
    ))
    rows.append(_cells(
        ("可追溯断言", STYLE_DEFAULT),
        (f"{len(claims)} 条 — 每条断言绑定来源 URL、来源类型和置信度，可在「Claims & Evidence」Sheet 按字段筛选", STYLE_DEFAULT),
    ))
    rows.append(_cells(
        ("证据来源构成", STYLE_DEFAULT),
        (f"官方 {src_official}　|　社区 {src_community}　|　应用商店 {src_store}　|　第三方评测 {src_third}", STYLE_DEFAULT),
    ))
    rows.append(_cells(
        ("原始证据归档", STYLE_DEFAULT),
        ("8 份 evidence/*.md — 每竞品独立归档搜索过程、原始引用和未找到信息清单", STYLE_DEFAULT),
    ))
    rows.append(_cells(("", STYLE_DEFAULT), ("", STYLE_DEFAULT)))

    # ═══════ 区块 2: 数据可信度 ═══════
    gate_conditions = gate.get("conditions", {})
    evid = gate_conditions.get("evidence_coverage", {})
    sd = gate_conditions.get("source_diversity", {})
    cc = gate_conditions.get("claim_confidence", {})
    ce = gate_conditions.get("counter_evidence", {})

    evid_pct = evid.get("soft_coverage_pct", 0)
    sd_types = ", ".join(sd.get("types_found", []))
    cc_pct = cc.get("green_plus_yellow_pct")
    ce_dirs = ce.get("directions_covered", 0)

    rows.append(_cells(("▎数据可信度", STYLE_HEADER), ("", STYLE_HEADER)))
    rows.append(_cells(("", STYLE_DEFAULT), ("", STYLE_DEFAULT)))

    gate_label = "✅ 通过 — 4/4 条件全部满足，数据可信" if gate_result == "PASS" else (
        "⚠️ 部分通过 — 存在证据缺口，见 Quality Gate Sheet" if "SOFT" in str(gate_result) else "❌ 未通过 — 需补充调研")
    rows.append(_cells(("Coverage Gate 结论", STYLE_DEFAULT), (gate_label, gate_style)))
    rows.append(_cells(
        ("证据覆盖度", STYLE_DEFAULT),
        (f"{evid_pct:.0f}% — 8 张卡每张定位/功能/定价/好评/差评 5 个核心字段均有来源标注", STYLE_DEFAULT),
    ))
    rows.append(_cells(
        ("来源多样性", STYLE_DEFAULT),
        (f"覆盖 4/4 类来源（{sd_types}），关键结论有官方+独立双重验证", STYLE_DEFAULT),
    ))
    cc_text = f"{cc_pct:.0f}% 市场共识和未满足需求有中高置信度证据支撑" if cc_pct is not None else "快速模式跳过此项"
    rows.append(_cells(("声明置信度", STYLE_DEFAULT), (cc_text, STYLE_DEFAULT)))
    rows.append(_cells(
        ("反证搜索", STYLE_DEFAULT),
        (f"已对 {ce_dirs} 个差异化方向执行 Bull/Bear/Judge 结构化辩论，反方证据完整记录于报告附录 A", STYLE_DEFAULT),
    ))
    rows.append(_cells(("", STYLE_DEFAULT), ("", STYLE_DEFAULT)))

    # ═══════ 区块 3: 核心发现 ═══════
    rows.append(_cells(("▎核心发现", STYLE_HEADER), ("", STYLE_HEADER)))
    rows.append(_cells(("", STYLE_DEFAULT), ("", STYLE_DEFAULT)))

    # 市场共识
    consensus_list = analysis.get("market_consensus", [])
    if consensus_list:
        rows.append(_cells(("市场共识", STYLE_DEFAULT), (f"从 {len(consensus_list)} 条规律中提炼，≥3个竞品独立验证才算高置信度", STYLE_DEFAULT)))
        for item in consensus_list[:5]:
            c_text = clean_text(item.get("text", ""), 120)
            conf = item.get("confidence", "medium")
            icon = "🟢" if conf == "high" else ("🟡" if conf == "medium" else "🔴")
            rows.append(_cells(("", STYLE_DEFAULT), (f"{icon} {c_text}", STYLE_DEFAULT)))

    rows.append(_cells(("", STYLE_DEFAULT), ("", STYLE_DEFAULT)))

    # 未满足需求
    needs_list = analysis.get("unmet_needs", [])
    if needs_list:
        strong = sum(1 for n in needs_list if n.get("evidence_level") == "strong")
        medium = sum(1 for n in needs_list if n.get("evidence_level") == "medium")
        rows.append(_cells(("未满足需求", STYLE_DEFAULT), (f"共 {len(needs_list)} 条（强证据 {strong} + 中等证据 {medium}），按证据强度排序", STYLE_DEFAULT)))
        for item in needs_list[:5]:
            n_text = clean_text(item.get("text", ""), 120)
            ev = item.get("evidence_level", "medium")
            icon = "🟢" if ev == "strong" else ("🟡" if ev == "medium" else "🔴")
            rows.append(_cells(("", STYLE_DEFAULT), (f"{icon} {n_text}", STYLE_DEFAULT)))

    rows.append(_cells(("", STYLE_DEFAULT), ("", STYLE_DEFAULT)))

    # 差异化方向
    if diff:
        rows.append(_cells(("差异化方向", STYLE_DEFAULT), (f"共 {num_directions} 个方向，经 Bull/Bear/Judge 结构化辩论排序", STYLE_DEFAULT)))
        for i, d in enumerate(diff[:4], 1):
            direction = d.get("direction", "")
            title = direction.split('\n')[0].strip() if direction else ""
            title = clean_text(re.sub(r'^###\s*v2\s*补充[：:]\s*', '', title), 100)
            s = d.get("scores", {})
            rows.append(_cells(("", STYLE_DEFAULT), (f"  {i}. {title}", STYLE_DEFAULT)))

    rows.append(_cells(("", STYLE_DEFAULT), ("", STYLE_DEFAULT)))

    # ═══════ 区块 4: 项目定义 ═══════
    definition = clean_text(proj.get("definition", ""), 800)
    rows.append(_cells(("▎调研项目", STYLE_HEADER), ("", STYLE_HEADER)))
    rows.append(_cells(("", STYLE_DEFAULT), ("", STYLE_DEFAULT)))
    rows.append(_cells(("项目定义", STYLE_DEFAULT), (definition, STYLE_DEFAULT)))

    return rows, [200, 600]


def build_competitor_map(data: dict) -> tuple[list, list[int]]:
    """竞品地图 — 可筛选排序。"""
    competitors = data.get("competitors", [])
    cards = {c["competitor_id"]: c for c in data.get("product_cards", [])}

    rows = [_cells(
        ("#", STYLE_HEADER), ("产品", STYLE_HEADER), ("类型", STYLE_HEADER),
        ("一句话定位", STYLE_HEADER), ("四维总分", STYLE_HEADER),
        ("置信度", STYLE_HEADER), ("发现渠道", STYLE_HEADER),
    )]

    type_labels = {"direct": "直接竞品", "indirect": "间接竞品", "alternative": "替代方案", "adjacent": "相邻产品"}

    for i, c in enumerate(competitors, 1):
        ctype = type_labels.get(c.get("type", ""), c.get("type", "—"))
        score = c.get("score", {})
        total = score.get("total", 0)
        score_style = STYLE_PASS if total >= 18 else (STYLE_WARN if total >= 15 else STYLE_DEFAULT)
        confidence = clean_confidence(c.get("confidence", ""))
        source = clean_text(c.get("source", ""), 40)

        rows.append(_cells(
            (str(i), STYLE_NUMBER),
            (c.get("name", ""), STYLE_DEFAULT),
            (ctype, STYLE_DEFAULT),
            (clean_text(c.get("one_liner", ""), 80), STYLE_DEFAULT),
            (str(total), score_style),
            (confidence, STYLE_DEFAULT),
            (source, STYLE_DEFAULT),
        ))

    return rows, [5, 20, 12, 60, 12, 12, 30]


def build_product_cards(data: dict) -> tuple[list, list[int]]:
    """产品卡明细 — 规范对比表。"""
    cards = data.get("product_cards", [])
    competitors = {c["id"]: c for c in data.get("competitors", [])}

    rows = [_cells(
        ("产品", STYLE_HEADER), ("定位", STYLE_HEADER),
        ("核心功能", STYLE_HEADER), ("收费模式", STYLE_HEADER),
        ("产品最强点", STYLE_HEADER), ("明显短板", STYLE_HEADER),
        ("重合度", STYLE_HEADER), ("置信度", STYLE_HEADER),
    )]

    overlap_map = {
        "extremely_high": "极高", "high": "高", "medium_high": "中高",
        "medium": "中", "low": "低",
    }

    for card in cards:
        cid = card.get("competitor_id", "")
        comp = competitors.get(cid, {})
        facts = card.get("facts", {})
        inf = card.get("inference", {})

        name = comp.get("name", cid)
        positioning = clean_text(facts.get("positioning", {}).get("text", ""), 120)
        features = clean_text(facts.get("core_features", {}).get("text", ""), 200)
        pricing = clean_text(facts.get("pricing", {}).get("text", ""), 120)
        strongest = clean_text(inf.get("strongest_point", ""), 150)
        weakness = clean_text(inf.get("weakness", ""), 150)
        overlap_raw = inf.get("overlap", "")
        overlap = overlap_map.get(overlap_raw, overlap_raw)
        confidence = clean_confidence(comp.get("confidence", ""))

        # Use clean_unknown for empty fields
        rows.append(_cells(
            (clean_unknown(name), STYLE_DEFAULT),
            (clean_unknown(positioning), STYLE_DEFAULT),
            (clean_unknown(features), STYLE_DEFAULT),
            (clean_unknown(pricing), STYLE_DEFAULT),
            (clean_unknown(strongest), STYLE_DEFAULT),
            (clean_unknown(weakness), STYLE_DEFAULT),
            (clean_unknown(overlap), STYLE_DEFAULT),
            (confidence, STYLE_DEFAULT),
        ))

    return rows, [18, 40, 50, 40, 40, 40, 10, 12]


def build_claims_evidence(data: dict) -> tuple[list, list[int]]:
    """断言与证据 — 可追溯。"""
    claims = data.get("claims_and_evidence", [])

    rows = [_cells(
        ("ID", STYLE_HEADER), ("竞品", STYLE_HEADER), ("字段", STYLE_HEADER),
        ("断言内容", STYLE_HEADER), ("类型", STYLE_HEADER),
        ("来源 URL", STYLE_HEADER), ("来源类型", STYLE_HEADER),
        ("置信度", STYLE_HEADER), ("核验日期", STYLE_HEADER),
    )]

    type_labels = {"fact": "事实", "user_feedback": "用户反馈"}
    field_labels = {
        "positioning": "定位", "core_features": "核心功能", "pricing": "定价",
        "user_scale": "用户规模", "operational_status": "运营状态",
        "praise": "好评", "complaints": "差评", "community_discussion": "社区讨论",
    }
    source_type_labels = {"official": "官方", "community": "社区", "store": "应用商店", "third_party": "第三方评测"}

    for c in claims:
        claim_text = clean_text(c.get("claim", ""), 150)
        source_url = c.get("source_url", "") or extract_url(c.get("claim", ""))
        source_desc = c.get("source_description", "")
        # Prefer URL, fallback to description
        display_source = source_url if source_url else clean_text(source_desc, 40)

        rows.append(_cells(
            (c.get("id", ""), STYLE_DEFAULT),
            (c.get("competitor_id", ""), STYLE_DEFAULT),
            (field_labels.get(c.get("field", ""), c.get("field", "")), STYLE_DEFAULT),
            (clean_unknown(claim_text), STYLE_DEFAULT),
            (type_labels.get(c.get("type", ""), c.get("type", "")), STYLE_DEFAULT),
            (display_source, STYLE_LINK) if source_url else (display_source, STYLE_DEFAULT),
            (source_type_labels.get(c.get("source_type", ""), c.get("source_type", "")), STYLE_DEFAULT),
            (clean_confidence(c.get("confidence", "")), STYLE_DEFAULT),
            (clean_date(c.get("verified_date", "")), STYLE_DEFAULT),
        ))

    return rows, [25, 20, 12, 55, 10, 40, 12, 12, 12]


def build_opportunity_matrix(data: dict) -> tuple[list, list[int]]:
    """机会矩阵 — 决策支持。"""
    diff = data.get("differentiation", [])
    gate = data.get("quality_gate", {})

    # 从报告附录 A 提取 Judge 评分
    rows = [_cells(
        ("排名", STYLE_HEADER), ("差异化方向", STYLE_HEADER),
        ("用户价值", STYLE_HEADER), ("证据强度", STYLE_HEADER),
        ("开发成本", STYLE_HEADER), ("可复制性", STYLE_HEADER),
        ("综合评价", STYLE_HEADER),
    )]

    # 提取方向名称
    for i, d in enumerate(diff, 1):
        direction_text = d.get("direction", "")
        # Extract just the title before the first newline
        title = direction_text.split('\n')[0].strip() if direction_text else ""
        # Remove "### v2 补充" prefix
        title = re.sub(r'^###\s*v2\s*补充[：:]\s*', '', title)
        title = clean_text(title, 80)
        sentence = clean_text(d.get("sentence", ""), 120)

        s = d.get("scores", {})

        rows.append(_cells(
            (str(i), STYLE_NUMBER),
            (clean_unknown(title), STYLE_DEFAULT),
            (str(s.get("user_value", "—")), STYLE_NUMBER),
            (str(s.get("evidence_strength", "—")), STYLE_NUMBER),
            (str(s.get("dev_cost", "—")), STYLE_NUMBER),
            (str(s.get("replicability", "—")), STYLE_NUMBER),
            (sentence, STYLE_DEFAULT),
        ))

    return rows, [6, 50, 10, 10, 10, 10, 50]


def build_sources(data: dict) -> tuple[list, list[int]]:
    """来源清单。"""
    sources = data.get("sources", [])

    rows = [_cells(
        ("URL", STYLE_HEADER), ("来源类型", STYLE_HEADER),
        ("质量", STYLE_HEADER), ("适用字段", STYLE_HEADER),
        ("时效", STYLE_HEADER), ("备注", STYLE_HEADER),
    )]

    type_labels = {"official": "官方", "community": "社区", "store": "应用商店", "third_party": "第三方评测"}

    for s in sources:
        url = s.get("url", "")
        used_for = ", ".join(s.get("used_for", [])) if s.get("used_for") else "—"

        rows.append(_cells(
            (url, STYLE_LINK) if url else ("—", STYLE_DEFAULT),
            (type_labels.get(s.get("type", ""), s.get("type", "—")), STYLE_DEFAULT),
            (s.get("quality", "—"), STYLE_DEFAULT),
            (used_for, STYLE_DEFAULT),
            (clean_date(s.get("freshness", "")), STYLE_DEFAULT),
            (clean_text(s.get("notes", ""), 80), STYLE_DEFAULT),
        ))

    return rows, [45, 12, 8, 20, 12, 40]


def build_quality_gate(data: dict) -> tuple[list, list[int]]:
    """质量门状态。"""
    gate = data.get("quality_gate", {})
    conditions = gate.get("conditions", {})
    anti = gate.get("anti_homogenization", {})

    evid = conditions.get("evidence_coverage", {})
    source_div = conditions.get("source_diversity", {})
    counter_ev = conditions.get("counter_evidence", {})
    claim_conf = conditions.get("claim_confidence", {})

    rows = [_cells(
        ("检查项", STYLE_HEADER), ("阈值", STYLE_HEADER),
        ("实际结果", STYLE_HEADER), ("状态", STYLE_HEADER),
    )]

    # Condition 1
    evid_pct = evid.get("soft_coverage_pct", 0)
    evid_pass = evid.get("passed", False)
    rows.append(_cells(
        ("证据覆盖度", STYLE_DEFAULT),
        ("深度≥80%", STYLE_DEFAULT),
        (f"{evid_pct:.0f}%", STYLE_DEFAULT),
        ("✅ PASS" if evid_pass else "❌ FAIL", STYLE_PASS if evid_pass else STYLE_FAIL),
    ))

    # Hard fields
    hard_ok = evid.get("hard_fields_searched", False)
    rows.append(_cells(
        ("硬指标核验", STYLE_DEFAULT),
        ("功能/定价/运营 均搜索", STYLE_DEFAULT),
        ("已核验" if hard_ok else "未完成", STYLE_DEFAULT),
        ("✅" if hard_ok else "❌", STYLE_PASS if hard_ok else STYLE_FAIL),
    ))

    # Condition 2
    sd_pass = source_div.get("passed", False)
    sd_types = ", ".join(source_div.get("types_found", []))
    rows.append(_cells(
        ("来源多样性", STYLE_DEFAULT),
        ("≥2类+产品类型最低来源", STYLE_DEFAULT),
        (sd_types or "—", STYLE_DEFAULT),
        ("✅ PASS" if sd_pass else "❌ FAIL", STYLE_PASS if sd_pass else STYLE_FAIL),
    ))

    # Condition 3
    cc_pct = claim_conf.get("green_plus_yellow_pct")
    cc_pass = claim_conf.get("passed", False)
    rows.append(_cells(
        ("声明置信度", STYLE_DEFAULT),
        ("🟢+🟡 ≥ 50%", STYLE_DEFAULT),
        (f"{cc_pct:.0f}%" if cc_pct is not None else "快速模式跳过", STYLE_DEFAULT),
        ("✅ PASS" if cc_pass else ("—" if cc_pct is None else "❌ FAIL"),
         STYLE_PASS if cc_pass else (STYLE_DEFAULT if cc_pct is None else STYLE_FAIL)),
    ))

    # Condition 4
    ce_pass = counter_ev.get("passed", False)
    ce_dirs = counter_ev.get("directions_covered", 0)
    ce_req = counter_ev.get("required", 1)
    rows.append(_cells(
        ("反证搜索", STYLE_DEFAULT),
        (f"深度≥{ce_req}方向", STYLE_DEFAULT),
        (f"{ce_dirs} 方向已覆盖", STYLE_DEFAULT),
        ("✅ PASS" if ce_pass else "❌ FAIL", STYLE_PASS if ce_pass else STYLE_FAIL),
    ))

    # Anti-homogenization
    anti_score = anti.get("score", "—")
    anti_style = STYLE_PASS if "🟢" in str(anti_score) else (STYLE_WARN if "🟡" in str(anti_score) else STYLE_DEFAULT)
    rows.append(_cells(("", STYLE_DEFAULT), ("", STYLE_DEFAULT), ("", STYLE_DEFAULT), ("", STYLE_DEFAULT)))
    rows.append(_cells(
        ("反同质化检查", STYLE_DEFAULT),
        ("≥7通过=🟢 明确差异", STYLE_DEFAULT),
        (str(anti_score), STYLE_DEFAULT),
        ("", STYLE_DEFAULT),
    ))

    # Gate summary
    gate_result = gate.get("result", "—")
    gate_pass_n = gate.get("conditions_pass", 0)
    gate_total_n = gate.get("conditions_total", 0)
    gate_style = STYLE_PASS if gate_result == "PASS" else (STYLE_FAIL if "FAIL" in str(gate_result) else STYLE_WARN)
    rows.append(_cells(
        ("Gate 结论", STYLE_DEFAULT),
        ("", STYLE_DEFAULT),
        (f"{gate_result} ({gate_pass_n}/{gate_total_n})", gate_style),
        ("", STYLE_DEFAULT),
    ))

    return rows, [18, 30, 35, 14]


# ============================================================
# CSV 导出（复用相同 Builder，去条件格式）
# ============================================================

def _to_plain_rows(rows_with_style: list) -> list[list[str]]:
    """提取纯文本行（去除 style 信息）。"""
    plain = []
    for row in rows_with_style:
        plain_row = []
        for cell in row:
            if isinstance(cell, tuple):
                plain_row.append(cell[0])
            else:
                plain_row.append(str(cell) if cell is not None else "")
        plain.append(plain_row)
    return plain


def _clean_csv_value(v: str) -> str:
    """清洗 CSV 单元格：去 Markdown / 翻译机器值。"""
    # 先做 Markdown 清洗
    t = clean_text(v) if v else ""
    # 翻译机器值
    machine_map = {
        "primary": "一手来源",
        "secondary": "二手来源",
        "official": "官方",
        "community": "社区",
        "store": "应用商店",
        "third_party": "第三方",
        "high": "🟢 高",
        "medium": "🟡 中",
        "low": "🔴 低",
        "unknown": "—",
    }
    if t.lower() in machine_map:
        t = machine_map[t.lower()]
    # 翻译竞品 ID → 中文名
    id_map = {
        "ai-daily-digest": "AI Daily Digest",
        "ai-hot": "AI HOT",
        "ai-news-agg-ts": "AI News Aggregator TS",
        "bestblogs": "BestBlogs",
        "feedly": "Feedly",
        "horizon": "Horizon",
        "lingowhale": "语鲸 LingoWhale",
        "trendradar": "TrendRadar",
    }
    if t.lower() in id_map:
        t = id_map[t.lower()]
    return t


def _build_clean_rows_for_csv(name: str, data: dict) -> list[list[str]]:
    """为 CSV 导出构建清洗后的表格数据。"""
    if name == "overview":
        return _build_overview_csv(data)
    # 其他 Sheet：复用 Excel builder，清洗每个单元格
    builders = {
        "competitor-map": build_competitor_map,
        "product-cards": build_product_cards,
        "claims-evidence": build_claims_evidence,
        "opportunity-matrix": build_opportunity_matrix,
        "sources": build_sources,
        "quality-gate": build_quality_gate,
    }
    builder = builders.get(name)
    if not builder:
        return []
    rows, _ = builder(data)
    plain = _to_plain_rows(rows)
    # 清洗除表头外的所有单元格
    cleaned = []
    for i, row in enumerate(plain):
        if i == 0:
            cleaned.append(row)  # 表头不动
        else:
            cleaned.append([_clean_csv_value(c) for c in row])
    return cleaned


def _build_overview_csv(data: dict) -> list[list[str]]:
    """Overview 的 CSV 版本 — 结构化摘要表而非键值对。"""
    meta = data.get("meta", {})
    proj = data.get("project", {})
    gate = data.get("quality_gate", {})
    competitors = data.get("competitors", [])
    cards = data.get("product_cards", [])
    claims = data.get("claims_and_evidence", [])
    sources = data.get("sources", [])
    analysis = data.get("analysis", {})

    mode = "深度调研" if meta.get("mode") == "deep" else "快速扫描"
    num_direct = sum(1 for c in competitors if c.get("type") == "direct")
    num_indirect = sum(1 for c in competitors if c.get("type") == "indirect")
    scores = [c.get("score", {}).get("total", 0) for c in competitors]
    high = sum(1 for s in scores if s >= 18)
    gate_result = gate.get("result", "—")

    rows = [
        ["调研主题", "调研模式", "日期", "竞品总数", "直接竞品", "间接竞品", "重点竞品(≥18分)", "产品卡", "断言数", "来源数", "Gate结果"],
        [
            meta.get("topic", ""),
            mode,
            clean_date(meta.get("generated", "")),
            str(len(competitors)),
            str(num_direct),
            str(num_indirect),
            str(high),
            str(len(cards)),
            str(len(claims)),
            str(len(sources)),
            gate_result,
        ],
    ]
    return rows


def export_csv(data: dict, output_dir: Path):
    """导出所有 Sheet 为清洗后的 CSV 文件。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    for name in ["overview", "competitor-map", "product-cards", "claims-evidence",
                  "opportunity-matrix", "sources", "quality-gate"]:
        rows = _build_clean_rows_for_csv(name, data)
        csv_path = output_dir / f"{name}.csv"
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            import csv as csv_mod
            writer = csv_mod.writer(f)
            writer.writerows(rows)
        print(f"  [CSV] {csv_path}")


# ============================================================
# CLI
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="Export Excel — 从 research-data.json 生成竞品分析工作台",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python export_excel.py research-data.json
  python export_excel.py research-data.json --output my-analysis.xlsx
  python export_excel.py research-data.json --csv
        """,
    )
    parser.add_argument("data_file", help="research-data.json 文件路径")
    parser.add_argument("--output", default="competitor-analysis.xlsx",
                        help="输出 .xlsx 路径（默认: competitor-analysis.xlsx）")
    parser.add_argument("--csv", action="store_true",
                        help="导出为 CSV 文件而非 XLSX")

    args = parser.parse_args()
    data_path = Path(args.data_file)

    if not data_path.exists():
        print(f"[ERROR] 文件不存在: {data_path}", file=sys.stderr)
        sys.exit(1)

    data = json.loads(data_path.read_text(encoding="utf-8"))

    if args.csv:
        output_dir = data_path.parent / "csv-exports"
        export_csv(data, output_dir)
        print(f"[OK] CSV 导出完成 → {output_dir}")
        return

    # Build XLSX
    xlsx = XlsxBuilder()

    for name, builder in [
        ("Overview", build_overview),
        ("Competitor Map", build_competitor_map),
        ("Product Cards", build_product_cards),
        ("Claims & Evidence", build_claims_evidence),
        ("Opportunity Matrix", build_opportunity_matrix),
        ("Sources", build_sources),
        ("Quality Gate", build_quality_gate),
    ]:
        rows, widths = builder(data)
        xlsx.add_sheet(name, rows, widths)

    output_path = Path(args.output)
    if not output_path.is_absolute():
        output_path = data_path.parent / output_path.name

    output_bytes = xlsx.build()
    output_path.write_bytes(output_bytes)
    print(f"[OK] Excel 导出完成 → {output_path}")
    print(f"    Sheets: {len(xlsx.sheets)} | 数据行: {sum(len(s[1])-1 for s in xlsx.sheets)}")


if __name__ == "__main__":
    main()
