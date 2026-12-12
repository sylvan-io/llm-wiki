# LLM Wiki 页面模板

复制模板后替换占位内容，删除不适用章节。日期使用 `YYYY-MM-DD`。

## 来源页

路径：`wiki/sources/<source-slug>.md`

```markdown
---
title: "来源标题"
type: source
status: active
created: "YYYY-MM-DD"
updated: "YYYY-MM-DD"
tags: [source]
aliases: []
sources: []
source_path: "raw/path/to/source"
derived_path: "raw/derived/source-slug/content.md"
source_type: article
source_url: "https://example.com/source"
published: "YYYY-MM-DD"
retrieved: "YYYY-MM-DD"
confidence: high
---

# 来源标题

## 摘要

用 2–4 句话说明来源讨论什么、为什么重要，以及它在 Wiki 中的主要增量。

## 元数据

- 作者：
- 发布方：
- 类型：
- 语言：
- 版本或日期：

## 核心主张

- 主张一。（§1）
- 主张二。（§2）

## 关键引用

> 原文摘录或准确转述。

位置：§2.1，p. 12，00:13:40 或其他可定位信息。

## 与现有知识的关系

- 补充：[[concepts/example|相关概念]]
- 挑战：[[topics/example|相关主题]]
- 关联实体：[[entities/example|相关实体]]

## 方法、语境和局限

- 方法：
- 适用范围：
- 潜在偏差：
- 未覆盖的问题：

## 提取与定位

- 原始文件：`raw/path/to/source`
- 派生文本：`raw/derived/source-slug/content.md`（如适用）
- 提取方式：文本层 / OCR / 字幕 / 转录 / 表格导出
- 引用定位：章节、页码、时间戳、幻灯片或单元格
- 提取误差：

## 待办

- [ ] 待核实内容
- [ ] 待补充来源
```

## 实体页

路径：`wiki/entities/<entity-slug>.md`

```markdown
---
title: "实体名称"
type: entity
status: active
created: "YYYY-MM-DD"
updated: "YYYY-MM-DD"
tags: [entity]
aliases: []
sources: ["sources/example"]
confidence: medium
---

# 实体名称

## 概述

用一段话说明它是什么、为何在知识库中重要。

## 关键事实

- 有来源支持的事实。（[[sources/example|来源]]）

## 关系

- 属于 / 关联 / 影响：[[entities/other|其他实体]]
- 相关概念：[[concepts/example|概念]]

## 时间线

- YYYY-MM-DD：事件或变化。

## 争议与冲突

只在存在冲突时保留。并列不同来源和立场。

## 开放问题

- 尚待确认的问题。
```

## 概念页

路径：`wiki/concepts/<concept-slug>.md`

```markdown
---
title: "概念名称"
type: concept
status: active
created: "YYYY-MM-DD"
updated: "YYYY-MM-DD"
tags: [concept]
aliases: []
sources: ["sources/example"]
confidence: medium
---

# 概念名称

## 定义

给出简洁定义，并说明不同来源是否存在定义差异。

## 为什么重要

说明这个概念在所属领域中的作用。

## 机制或构成

- 组成部分 / 步骤 / 原理。

## 示例

- 有来源支持的例子。

## 相关概念

- 上级：[[concepts/parent|上级概念]]
- 相关：[[concepts/related|相关概念]]
- 对比：[[concepts/contrast|对比概念]]

## 争议与局限

说明边界、误用、反例或来源冲突。

## 来源

- [[sources/example|来源标题]] §相关章节
```

## 主题页

路径：`wiki/topics/<topic-slug>.md`

```markdown
---
title: "主题名称"
type: topic
status: active
created: "YYYY-MM-DD"
updated: "YYYY-MM-DD"
tags: [topic]
aliases: []
sources: ["sources/source-a", "sources/source-b"]
confidence: medium
---

# 主题名称

## 范围

定义这个主题包含什么、不包含什么。

## 当前综合

跨来源说明当前理解。区分共识、分歧和仍待验证的部分。

## 关键实体与概念

- [[entities/example|实体]]
- [[concepts/example|概念]]

## 证据地图

| 主张 | 支持来源 | 反对或限定来源 | 状态 |
|---|---|---|---|
| 示例主张 | [[sources/source-a|A]] | [[sources/source-b|B]] | contested |

## 争议与冲突

并列不同来源、证据质量和语境差异。

## 数据缺口

- 需要补充的资料或问题。

## 相关综合

- [[syntheses/example|相关综合]]
```

## Synthesis 页

路径：`wiki/syntheses/<question-slug>.md`

用于比较、分析、重要问答归档或阶段性结论。

```markdown
---
title: "要回答的问题或结论标题"
type: synthesis
status: active
created: "YYYY-MM-DD"
updated: "YYYY-MM-DD"
tags: [synthesis]
aliases: []
sources: ["sources/source-a", "sources/source-b"]
confidence: medium
---

# 标题

## 结论摘要

用简洁段落直接回答问题。

## 分析

解释证据、推理链条和不同来源之间的关系。

## 比较

| 维度 | 方案 A | 方案 B |
|---|---|---|
| 核心机制 | ... | ... |
| 适用条件 | ... | ... |

## 证据与引用

- 主张一（[[sources/source-a|来源 A]] §2）。
- 主张二（[[sources/source-b|来源 B]] p. 8）。

## 局限与反例

说明结论成立的条件、反例和不确定性。

## 后续问题

- [ ] 需要进一步验证的问题。
```

## Index 条目

```markdown
## 来源
- [[sources/example|示例来源]] — 文章讨论的核心问题及其 Wiki 增量。

## 实体
- [[entities/example|示例实体]] — 实体身份、关键事实与关系。

## 概念
- [[concepts/example|示例概念]] — 概念定义、机制与主要争议。

## 主题
- [[topics/example|示例主题]] — 跨来源综述和当前证据状态。

## 综合
- [[syntheses/example|示例综合]] — 对特定问题的阶段性回答。
```

## Log 条目

```markdown
## [YYYY-MM-DD] ingest | 来源标题

- 新增：`sources/example`
- 更新：`concepts/example`、`topics/example`
- 冲突：记录了来源 A 与来源 B 在定义上的差异
- 后续：补充来源 C 进行验证
```

## Frontmatter 快速检查

- 使用了封闭的 `---` 块。
- 必填字段都存在：`title`、`type`、`status`、`created`、`updated`、`tags`、`sources`。
- 日期为 `YYYY-MM-DD`。
- `type`、`status`、`confidence` 使用允许值。
- `sources` 使用页面路径，而不是完整 URL。
- `contested` 页面包含冲突说明。
- `stale` 页面说明过时风险。
