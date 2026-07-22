# Caching — 增量调研缓存协议 (v2)

> 快速扫描产物可被深度调研复用，无需从零开始。

## 缓存策略

```
快速扫描产出:
  cards/<product-slug>.md      ← 产品卡（可复用）
  evidence/<product-slug>.md   ← 证据归档（可复用）
  report.md                    ← 报告（可参考）
        ↓
深度调研启动时:
  检测 cards/ 目录是否存在
        ↓
  ┌─ 存在 → 复用模式
  │   1. 读取所有 cards/*.md
  │   2. 对比阶段2新筛选清单
  │   3. 已有卡 → 直接进入阶段3补充调研
  │   4. 新竞品 → 从零创建产品卡
  │   5. 已有卡需更新 → 标注"增量更新"，仅补充缺失字段
  └─ 不存在 → 正常模式（从阶段0开始）
```

## 缓存文件结构

调研目录下自动生成 `.cache/` 隐藏目录：

```
YYYY-MM-DD-<topic>/
├── .cache/
│   ├── manifest.json       ← 缓存清单（记录了哪些文件何时生成）
│   └── phase-state.json    ← 上次执行的阶段状态
├── cards/
├── evidence/
└── report.md
```

### manifest.json

```json
{
  "created": "2026-07-20T10:30:00",
  "mode": "quick-scan",
  "skill_version": "1.1",
  "products": {
    "horizon": {
      "card": "cards/horizon.md",
      "evidence": null,
      "score": 20,
      "confidence": "high",
      "last_updated": "2026-07-20T10:35:00"
    }
  },
  "source_count": 15,
  "core_count": 8,
  "card_count": 6,
  "gate_result": "soft_pass"
}
```

### phase-state.json

```json
{
  "last_phase": 6,
  "phases_completed": [0,1,2,3,4,5,6],
  "gate_passed": true,
  "adversarial_done": true,
  "anti_homogeneity_score": "yellow"
}
```

## 复用规则

### 什么可以复用

| 产物 | 复用条件 | 用法 |
|------|----------|------|
| 产品卡 | 距创建 ≤30 天 且 竞品仍在运营 | 直接进入阶段4综合分析 |
| 证据归档 | 距创建 ≤30 天 | 作为阶段3调研起点，优先补最新信息 |
| 候选清单 | 距创建 ≤90 天 | 作为阶段1发现起点，优先搜新竞品 |
| 市场共识 | 距创建 ≤30 天 | 作为阶段4分析起点，验证是否仍然成立 |

### 什么必须重新获取

| 信息 | 原因 |
|------|------|
| 定价 | 可能已变更 |
| 运营状态 | 可能已停运 |
| 用户评价 | 可能有新反馈 |
| 新竞品 | 上次可能未收录 |

### 过期策略

- 超过 90 天的缓存 → 提示用户确认是否仍要复用
- 超过 180 天的缓存 → 自动作废，从零开始
- 用户可强制 `--no-cache` 跳过所有缓存

## 深度调研增量流程

```
阶段0-1: 读取 .cache/manifest.json
    ├── 候选清单未过期 → 以现有清单为起点，仅搜索"最近新增"
    └── 候选清单已过期 → 正常发现流程
        ↓
阶段2: 读取 cards/ 已有评分
    ├── 四维总分不变 → 保留原分
    ├── 竞品已停止运营 → 标记"已失效"
    └── 新发现竞品 → 正常评分
        ↓
阶段3: 逐品调研
    ├── 已有卡 + 置信度 ≥🟡 → 仅补充"需重新获取"字段
    ├── 已有卡 + 置信度 🔴 → 完整重新调研
    └── 新竞品 → 从零创建
        ↓
阶段4-6: 正常流程（基于更新后的 cards/）
```

## 与 SKILL.md 的集成

SKILL.md 模式选择部分增加：
```
- 升级深度调研时，自动检测已有 cards/ → 复用模式（增量补充）
- 用户可用 --no-cache 强制从零开始
```

## 边界情况

| 情况 | 处理 |
|------|------|
| cards/ 存在但 manifest.json 缺失 | 扫描 cards/ 重建 manifest（降级模式） |
| 部分产品卡文件损坏 | 跳过损坏卡，对该竞品重新调研 |
| 两次调研 topic 名不同但实质相同 | 需要用户手动指定 `--cache-from <path>` |
| 缓存来自旧版 skill | 检查 skill_version，不兼容则提示重建 |
