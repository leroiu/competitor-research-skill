#!/usr/bin/env python3
"""
Competitor Monitor — 竞品持续监控

定期检查竞品变更、新竞品发现、定价变动，生成监控报告。

Usage:
    # 初始化监控配置（基于已有调研报告目录）
    python monitor.py init --dir ./2026-07-20-ai-news

    # 运行一次检查
    python monitor.py check --config ./monitor.yaml

    # 生成变更报告
    python monitor.py report --config ./monitor.yaml --since 2026-07-20

    # 列出监控的竞品
    python monitor.py list --config ./monitor.yaml

依赖: Python 3.10+ (纯标准库)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


# ============================================================
# 数据模型
# ============================================================

@dataclass
class CompetitorEntry:
    """监控的单个竞品。"""
    name: str
    type: str = "direct"            # direct / indirect / substitute / adjacent
    github: Optional[str] = None    # owner/repo
    website: Optional[str] = None
    app_store_id: Optional[int] = None
    last_checked: str = ""          # ISO date
    last_status: str = "active"     # active / inactive / unknown
    last_pricing: str = ""          # 上次已知定价
    notes: str = ""


@dataclass
class SavedSearch:
    """保存的搜索查询（用于新竞品检测）。"""
    query: str
    last_checked: str = ""


@dataclass
class MonitorConfig:
    """监控配置。"""
    topic: str = ""
    created: str = ""
    competitors: list[CompetitorEntry] = field(default_factory=list)
    saved_searches: list[SavedSearch] = field(default_factory=list)
    settings: dict = field(default_factory=lambda: {
        "check_interval_days": 7,
        "alert_on_pricing_change": True,
        "alert_on_new_competitor": True,
        "alert_on_shutdown": True,
        "output_dir": "./monitor-reports",
    })

    @classmethod
    def load(cls, path: str | Path) -> "MonitorConfig":
        """从 YAML 或 JSON 文件加载配置。"""
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"配置文件不存在: {path}")

        # 尝试 YAML（如果 PyYAML 可用），否则 JSON
        text = path.read_text(encoding="utf-8")
        if path.suffix in (".yaml", ".yml"):
            try:
                return cls.from_yaml(text)
            except ImportError:
                pass

        return cls.from_json(text)

    @classmethod
    def from_json(cls, text: str) -> "MonitorConfig":
        data = json.loads(text)
        return cls._from_dict(data)

    @classmethod
    def from_yaml(cls, text: str) -> "MonitorConfig":
        import yaml
        data = yaml.safe_load(text)
        return cls._from_dict(data)

    @classmethod
    def _from_dict(cls, data: dict) -> "MonitorConfig":
        competitors = [
            CompetitorEntry(**c) for c in data.get("competitors", [])
        ]
        searches = [
            SavedSearch(**s) for s in data.get("saved_searches", [])
        ]
        return cls(
            topic=data.get("topic", ""),
            created=data.get("created", ""),
            competitors=competitors,
            saved_searches=searches,
            settings=data.get("settings", cls().settings),
        )

    def to_dict(self) -> dict:
        return {
            "topic": self.topic,
            "created": self.created,
            "competitors": [asdict(c) for c in self.competitors],
            "saved_searches": [asdict(s) for s in self.saved_searches],
            "settings": self.settings,
        }

    def save(self, path: str | Path):
        path = Path(path)
        text = json.dumps(self.to_dict(), ensure_ascii=False, indent=2)
        path.write_text(text, encoding="utf-8")


# ============================================================
# 变更检测
# ============================================================

@dataclass
class Change:
    """单条变更记录。"""
    competitor: str
    change_type: str   # pricing / feature / status / new_competitor / shutdown
    severity: str      # critical / warning / info
    detail: str
    source: str = ""


def check_github(repo: str) -> dict:
    """检查 GitHub 仓库状态。"""
    url = f"https://api.github.com/repos/{repo}"
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "CompetitorMonitor/1.0",
            "Accept": "application/vnd.github.v3+json",
        })
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())
            return {
                "exists": True,
                "stars": data.get("stargazers_count", 0),
                "updated": data.get("updated_at", ""),
                "pushed": data.get("pushed_at", ""),
                "open_issues": data.get("open_issues_count", 0),
                "description": data.get("description", ""),
                "archived": data.get("archived", False),
            }
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"exists": False, "error": "repo not found"}
        return {"exists": True, "error": f"HTTP {e.code}"}
    except Exception as e:
        return {"exists": True, "error": str(e)}


def check_website(url: str) -> dict:
    """检查网站是否可访问。"""
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "CompetitorMonitor/1.0",
        })
        with urllib.request.urlopen(req, timeout=15) as resp:
            return {
                "accessible": True,
                "status": resp.status,
                "content_type": resp.headers.get("Content-Type", ""),
            }
    except Exception as e:
        return {"accessible": False, "error": str(e)}


def check_app_store(app_id: int, country: str = "us") -> dict:
    """检查 App Store 应用状态。"""
    url = f"https://itunes.apple.com/lookup?id={app_id}&country={country}"
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            data = json.loads(resp.read())
            results = data.get("results", [])
            if results:
                app = results[0]
                return {
                    "exists": True,
                    "name": app.get("trackName", ""),
                    "version": app.get("version", ""),
                    "updated": app.get("currentVersionReleaseDate", ""),
                    "price": app.get("formattedPrice", "Free"),
                    "rating": float(app.get("averageUserRating", 0)),
                }
            return {"exists": False, "error": "app not found"}
    except Exception as e:
        return {"exists": True, "error": str(e)}


def run_check(config: MonitorConfig) -> list[Change]:
    """运行一次完整检查，返回变更列表。"""
    changes: list[Change] = []
    now = datetime.now(timezone.utc).isoformat()

    for comp in config.competitors:
        name = comp.name

        # GitHub 检查
        if comp.github:
            gh = check_github(comp.github)
            if not gh.get("exists"):
                changes.append(Change(
                    name, "shutdown", "critical",
                    f"GitHub 仓库不可访问: {gh.get('error', 'unknown')}",
                    f"github.com/{comp.github}"
                ))
            elif gh.get("archived"):
                changes.append(Change(
                    name, "status", "warning",
                    "GitHub 仓库已归档（archived）",
                    f"github.com/{comp.github}"
                ))
            elif gh.get("error"):
                changes.append(Change(
                    name, "status", "info",
                    f"GitHub 检查异常: {gh['error']}",
                    f"github.com/{comp.github}"
                ))

        # 网站检查
        if comp.website:
            web = check_website(comp.website)
            if not web.get("accessible"):
                changes.append(Change(
                    name, "shutdown", "critical",
                    f"网站不可访问: {web.get('error', 'unknown')}",
                    comp.website
                ))

        # App Store 检查
        if comp.app_store_id:
            app = check_app_store(comp.app_store_id)
            if not app.get("exists"):
                changes.append(Change(
                    name, "status", "warning",
                    f"App Store 下架: {app.get('error', 'unknown')}",
                    f"apps.apple.com/app/id{comp.app_store_id}"
                ))

        comp.last_checked = now

    return changes


# ============================================================
# 报告生成
# ============================================================

def generate_report(config: MonitorConfig, changes: list[Change],
                    since: str = "") -> str:
    """生成监控报告 Markdown 文本。"""
    now = datetime.now().strftime("%Y-%m-%d")
    critical = [c for c in changes if c.severity == "critical"]
    warnings = [c for c in changes if c.severity == "warning"]
    infos = [c for c in changes if c.severity == "info"]

    lines = [
        f"# 竞品监控报告 — {now}",
        "",
        f"> 项目: {config.topic} | 监控竞品: {len(config.competitors)} 个",
    ]
    if since:
        lines.append(f"> 上次检查: {since}")
    lines.append("")

    if not changes:
        lines.extend([
            "## ✅ 无变更",
            "",
            "本次检查未发现值得关注的变更。所有竞品状态正常。",
            "",
        ])
    else:
        if critical:
            lines.extend([
                "## 🔴 重要变更",
                "",
                "| 竞品 | 变更类型 | 详情 | 来源 |",
                "|------|----------|------|------|",
            ])
            for c in critical:
                lines.append(f"| {c.competitor} | {c.change_type} | {c.detail} | {c.source} |")
            lines.append("")

        if warnings:
            lines.extend([
                "## 🟡 值得关注",
                "",
                "| 竞品 | 变更类型 | 详情 | 来源 |",
                "|------|----------|------|------|",
            ])
            for c in warnings:
                lines.append(f"| {c.competitor} | {c.change_type} | {c.detail} | {c.source} |")
            lines.append("")

        if infos:
            lines.extend([
                "## 🔵 信息",
                "",
                "| 竞品 | 变更类型 | 详情 |",
                "|------|----------|------|",
            ])
            for c in infos:
                lines.append(f"| {c.competitor} | {c.change_type} | {c.detail} |")
            lines.append("")

    # 状态汇总
    lines.extend([
        "## 📊 状态汇总",
        "",
        f"| 指标 | 值 |",
        f"|------|----|",
        f"| 监控竞品总数 | {len(config.competitors)} |",
        f"| 🔴 重要变更 | {len(critical)} |",
        f"| 🟡 值得关注 | {len(warnings)} |",
        f"| 🔵 信息 | {len(infos)} |",
        f"| 检查时间 | {now} |",
        "",
        "---",
        f"*由 competitor-monitor 自动生成*",
    ])

    return "\n".join(lines)


# ============================================================
# CLI
# ============================================================

def cmd_init(args):
    """初始化监控配置。"""
    import re

    dir_path = Path(args.dir)
    if not dir_path.exists():
        print(f"[ERROR] 目录不存在: {dir_path}", file=sys.stderr)
        sys.exit(1)

    cards_dir = dir_path / "cards"
    report_path = dir_path / "report.md"

    config = MonitorConfig(
        topic=dir_path.name,
        created=datetime.now().strftime("%Y-%m-%d"),
    )

    # 从 report.md 提取项目名
    if report_path.exists():
        text = report_path.read_text(encoding="utf-8")
        m = re.search(r'^# (.+)$', text, re.MULTILINE)
        if m:
            config.topic = m.group(1).replace("竞品调研报告", "").strip()

    # 从 cards/ 读取竞品列表
    if cards_dir.exists():
        for card_file in sorted(cards_dir.glob("*.md")):
            name = card_file.stem
            card_text = card_file.read_text(encoding="utf-8")
            # 尝试提取 GitHub repo 和 website
            gh_match = re.search(r'github\.com/([\w.-]+/[\w.-]+)', card_text)
            web_match = re.search(r'https?://(?!github\.com)([\w.-]+\.[a-z]+)', card_text)

            entry = CompetitorEntry(
                name=name,
                github=gh_match.group(1) if gh_match else None,
                website=web_match.group(0) if web_match else None,
                last_checked=datetime.now(timezone.utc).isoformat()[:10],
            )
            config.competitors.append(entry)

    output_path = Path(args.output or dir_path / "monitor.yaml")
    config.save(output_path)
    print(f"[OK] 监控配置已创建: {output_path}")
    print(f"    竞品数: {len(config.competitors)}")
    print(f"    下一步: python monitor.py check --config {output_path}")


def cmd_check(args):
    """运行检查。"""
    config = MonitorConfig.load(args.config)
    changes = run_check(config)

    # 更新配置（上次检查时间）
    config.save(args.config)

    if changes:
        for c in changes:
            icon = {"critical": "🔴", "warning": "🟡", "info": "🔵"}.get(c.severity, "⚪")
            print(f"  {icon} [{c.competitor}] {c.change_type}: {c.detail}")
    else:
        print("  ✅ 无变更")


def cmd_report(args):
    """生成报告。"""
    config = MonitorConfig.load(args.config)
    changes = run_check(config)

    # 保存更新后的配置
    config.save(args.config)

    output_dir = Path(config.settings.get("output_dir", "./monitor-reports"))
    output_dir.mkdir(parents=True, exist_ok=True)

    report_md = generate_report(config, changes, since=args.since or "")

    now = datetime.now().strftime("%Y-%m-%d")
    report_path = output_dir / f"{now}-monitor.md"
    report_path.write_text(report_md, encoding="utf-8")
    print(f"[OK] 监控报告: {report_path}")
    print(f"    🔴 {sum(1 for c in changes if c.severity == 'critical')} 重要")
    print(f"    🟡 {sum(1 for c in changes if c.severity == 'warning')} 关注")
    print(f"    🔵 {sum(1 for c in changes if c.severity == 'info')} 信息")


def cmd_list(args):
    """列出监控竞品。"""
    config = MonitorConfig.load(args.config)
    print(f"项目: {config.topic}")
    print(f"创建: {config.created}")
    print(f"竞品 ({len(config.competitors)}):")
    for i, c in enumerate(config.competitors, 1):
        sources = []
        if c.github:
            sources.append(f"github: {c.github}")
        if c.website:
            sources.append(f"web: {c.website}")
        if c.app_store_id:
            sources.append(f"app: {c.app_store_id}")
        print(f"  {i}. {c.name} [{c.type}] {' | '.join(sources)}")
        if c.last_checked:
            print(f"     上次检查: {c.last_checked}")


def main():
    parser = argparse.ArgumentParser(
        description="Competitor Monitor — 竞品持续监控",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python monitor.py init --dir ./2026-07-20-ai-news
  python monitor.py check --config ./monitor.yaml
  python monitor.py report --config ./monitor.yaml --since 2026-07-20
  python monitor.py list --config ./monitor.yaml
        """,
    )
    sub = parser.add_subparsers(dest="command", help="子命令")

    # init
    p_init = sub.add_parser("init", help="初始化监控配置")
    p_init.add_argument("--dir", required=True, help="调研报告目录")
    p_init.add_argument("--output", help="配置文件输出路径（默认：目录下 monitor.yaml）")

    # check
    p_check = sub.add_parser("check", help="运行一次检查")
    p_check.add_argument("--config", default="monitor.yaml", help="监控配置文件路径")

    # report
    p_report = sub.add_parser("report", help="生成监控报告")
    p_report.add_argument("--config", default="monitor.yaml", help="监控配置文件路径")
    p_report.add_argument("--since", help="上次检查日期（YYYY-MM-DD）")

    # list
    p_list = sub.add_parser("list", help="列出监控竞品")
    p_list.add_argument("--config", default="monitor.yaml", help="监控配置文件路径")

    args = parser.parse_args()

    if args.command == "init":
        cmd_init(args)
    elif args.command == "check":
        cmd_check(args)
    elif args.command == "report":
        cmd_report(args)
    elif args.command == "list":
        cmd_list(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
