# Monitoring — 竞品持续监控协议 (v2)

> 竞品调研不是一次性的。市场在变，竞品在更新，新玩家在入场。

## 监控维度

### 1. 竞品变更检测

| 监控项 | 检测方式 | 频率建议 |
|--------|----------|----------|
| 定价变动 | 定期抓取定价页，对比上次记录 | 每月 |
| 新功能发布 | App Store 版本更新 / 官网 Changelog | 每周 |
| 运营状态变化 | 最后活跃证据是否更新 | 每周 |
| 融资/并购 | 新闻搜索 | 每周 |
| 用户评价趋势 | App Store 评分变化 / 新增评论数 | 每月 |

### 2. 新竞品发现

| 监控项 | 检测方式 | 频率建议 |
|--------|----------|----------|
| 新上线产品 | Product Hunt / App Store 新上架 | 每周 |
| 开源项目增长 | GitHub trending / new repos | 每周 |
| 相邻赛道入侵 | 监控相邻产品是否新增相关功能 | 每月 |

### 3. 市场信号

| 监控项 | 检测方式 | 频率建议 |
|--------|----------|----------|
| 竞品关闭/被收购 | 新闻搜索 + 官网检测 | 每周 |
| 行业趋势变化 | Newsletter / Hacker News / 36Kr | 每周 |
| 用户需求变化 | Reddit / V2EX / 知乎相关讨论 | 每月 |

## 监控配置

调研目录下创建 `monitor.yaml`：

```yaml
# 竞品持续监控配置
topic: "AI News"
created: "2026-07-20"

# 监控的竞品列表
competitors:
  - name: "Horizon"
    type: "direct"
    github: "Thysrael/Horizon"
    website: null
    app_store_id: null
    last_checked: "2026-07-20"

  - name: "BestBlogs"
    type: "direct"
    github: "ginobefun/BestBlogs"
    website: "https://bestblogs.dev"
    app_store_id: null
    last_checked: "2026-07-20"

  - name: "Feedly"
    type: "indirect"
    github: null
    website: "https://feedly.com"
    app_store_id: null
    last_checked: "2026-07-20"

# 搜索保存（用于新竞品检测）
saved_searches:
  - query: "AI news aggregator open source github"
    last_checked: "2026-07-20"
  - query: "best AI newsletter tool 2025"
    last_checked: "2026-07-20"

# 监控设置
settings:
  check_interval_days: 7       # 建议检查间隔
  alert_on_pricing_change: true
  alert_on_new_competitor: true
  alert_on_shutdown: true
  output_dir: "./monitor-reports"
```

## 监控报告模板

每次检查生成 `monitor-reports/YYYY-MM-DD-monitor.md`：

```markdown
# 竞品监控报告 — YYYY-MM-DD

> 上次检查: YYYY-MM-DD | 间隔: N 天

## 🔴 重要变更

| 竞品 | 变更类型 | 详情 | 影响评估 |
|------|----------|------|----------|
| X | 定价变更 | Pro 从 $10→$15/月 | 低 |
| Y | 停止运营 | 官网无法访问 | 高 |

## 🟡 值得关注

| 竞品 | 变更类型 | 详情 |
|------|----------|------|
| Z | 新功能 | 新增 AI 摘要 |

## 🆕 新竞品发现

| 名称 | 来源 | 一句话定位 | 威胁级别 |
|------|------|-----------|----------|
| NewApp | PH | AI news aggregator | 中 |

## 📊 趋势

- App Store 评分变化: 持平
- 新竞品数量: +2 (上次检查以来)
- 赛道热度: 上升 (GitHub 新项目增加)
```

## 与核心流程的集成

```
竞品调研报告产出
    ↓
自动询问: "是否需要设置持续监控？"
    ↓
[是] → 生成 monitor.yaml → 启动定期检查
[否] → 报告末尾提供"手动检查"命令
```

## monitor.py 脚本

`scripts/monitor.py` 提供 CLI：

```bash
# 初始化监控配置
python monitor.py init --topic "AI News" --dir ./2026-07-20-ai-news

# 运行一次检查
python monitor.py check --config ./monitor.yaml

# 列出上次检查以来的变更
python monitor.py diff --since 2026-07-20

# 生成监控报告
python monitor.py report --config ./monitor.yaml
```

## 边界情况

| 情况 | 处理 |
|------|------|
| GitHub repo 被删除/设为私有 | 标记"仓库不可访问"，建议移除监控 |
| 竞品被收购 | 标记"被收购"，监控其后续变化 |
| 竞品 pivoted | 标记"已转型"，重新评估相关性 |
| 监控配置过期 (>180天未检查) | 提示用户确认是否继续监控 |
| 网络请求失败 | 记录失败，下次重试，连续3次失败标记"监控中断" |
