# LLM Wiki 目标结构规范

本文件定义 Skill 在目标工程初始化后应遵循的默认 schema。目标工程的 `AGENTS.md` 是运行时权威；本文件用于初始化、解释和演进 schema。

## 1. 三层架构

```text
target-project/
├── AGENTS.md                 # 目标 Wiki 的权威规则
├── raw/                      # 不可变原始资料
│   ├── assets/               # 图片、附件和本地资源
│   ├── derived/              # OCR、转录、文本提取等派生内容
│   ├── documents/pdf/        # PDF 原件及捕获版本
│   └── <source files>
└── wiki/                     # LLM 维护的 Markdown 知识层
    ├── index.md              # 内容目录
    ├── log.md                # 追加式操作日志
    ├── sources/              # 单个来源的结构化摘要
    ├── entities/             # 人、组织、产品、地点、事件等实体
    ├── concepts/             # 概念、方法、术语、原则
    ├── topics/               # 跨来源主题和领域综述
    └── syntheses/            # 比较、分析、问答归档和阶段性结论
```

### `raw/`

- 原始资料是不可变的事实来源。
- 不要改写、截断、重新格式化或删除已有原始文件。
- 纠正错误时添加新的勘误来源或在 Wiki 中记录，而不是覆盖历史快照。
- 可以新增本地副本、网页快照、PDF、图片、音视频、Office 文档和数据文件。
- 新增外部资料时，在来源页记录原始 URL、作者、发布日期和获取日期。
- 文本提取、OCR、字幕和转录放入 `raw/derived/<source-slug>/`；派生内容不能替代原件，也不覆盖旧版本。
- PDF 原件放入 `raw/documents/pdf/<source-key>/<capture-id>/document.pdf`；提取结果放入
  `raw/derived/<source-key>/<capture-id>/extractions/`。同一 PDF 的重新提取创建新目录，
  由 `latest.json` 指向当前版本。

### `wiki/`

- LLM 拥有写入权，人类主要负责选材、提问和审阅。
- 每个页面只承担一个清晰主题，避免创建内容重复的页面。
- 页面应持续更新，而不是每次查询都复制一份新摘要。
- 页面之间的链接和冲突记录属于知识资产，不能只保存在聊天记录里。

### `AGENTS.md`

- 定义目标工程的结构、命名、frontmatter、工作流和用户偏好。
- 当用户逐步调整约定时，同步更新 `AGENTS.md`，避免规则漂移。
- 本 Skill 提供默认值；目标 `AGENTS.md` 中的明确约定优先。

## 2. 文件命名与页面粒度

- 目录和文件名使用小写 ASCII kebab-case，例如 `retrieval-augmented-generation.md`。
- 中文或其他语言的标题写入 frontmatter 的 `title`，不要求文件名使用中文。
- 一个实体、概念或主题通常对应一个规范页面。
- 使用 `aliases` 记录常见别名、缩写和翻译，减少重复页面。
- 来源页按来源而不是按作者创建；同一来源只保留一个来源页。
- 查询归档和跨来源综合放入 `syntheses/`，不要伪装成原始来源。

推荐文件名：

```text
wiki/sources/karpathy-llm-wiki-2026.md
wiki/entities/openai.md
wiki/concepts/retrieval-augmented-generation.md
wiki/topics/personal-knowledge-management.md
wiki/syntheses/rag-vs-llm-wiki.md
```

## 3. Frontmatter

除 `index.md` 和 `log.md` 外，每个 Wiki 页面使用以下 frontmatter：

```yaml
---
title: "页面标题"
type: source
status: active
created: "2026-12-12"
updated: "2026-12-12"
tags: []
aliases: []
sources: []
confidence: medium
---
```

### 必填字段

| 字段 | 说明 |
|---|---|
| `title` | 人类可读页面标题 |
| `type` | `source`、`entity`、`concept`、`topic` 或 `synthesis` |
| `status` | `active`、`contested` 或 `stale` |
| `created` | 创建日期，`YYYY-MM-DD` |
| `updated` | 最后实质更新日期，`YYYY-MM-DD` |
| `tags` | 字符串列表 |
| `sources` | 来源页路径列表，例如 `["sources/example"]` |

### 可选字段

| 字段 | 说明 |
|---|---|
| `aliases` | 别名、缩写、翻译 |
| `confidence` | `high`、`medium` 或 `low` |
| `source_path` | 仅来源页使用，指向 `raw/` 中的原始文件 |
| `derived_path` | 仅来源页使用，指向 `raw/derived/` 中的主要派生文本 |
| `source_type` | 仅来源页使用，例如 `article`、`webpage`、`paper`、`image`、`video`、`document`、`spreadsheet`、`presentation`、`book` |
| `source_url` | 原始网页或外部来源 URL |
| `published` | 原始资料发布日期 |
| `retrieved` | 本地快照或获取日期 |
| `extraction_status` | PDF：`success`、`partial`、`no_text_layer`、`encrypted` 或 `failed` |
| `structure_status` | PDF：`structured`、`degraded` 或 `text_only` |
| `extraction_backend` | PDF 实际使用的后端：`pymupdf`、`poppler` 或 `pypdf` |
| `pdf_page_count` | PDF 物理页数 |

### 状态含义

- `active`：当前仍有证据支持，可正常引用。
- `contested`：存在未解决的冲突、争议或相反证据。页面必须包含“争议与冲突”部分。
- `stale`：可能被更新资料取代，尚未完成复核。页面应说明过时风险。

## 4. 类型职责

| 类型 | 职责 | 不应包含 |
|---|---|---|
| `source` | 记录单个来源的元数据、摘要、关键主张、引用位置和局限 | 跨来源的大段综合 |
| `entity` | 维护一个人、组织、产品、地点或事件的稳定画像 | 与实体无关的长篇主题综述 |
| `concept` | 解释一个概念、方法、术语或原则及其来源 | 多个概念的松散集合 |
| `topic` | 组织一个领域或问题空间，连接多个实体、概念和来源 | 只复述单一来源 |
| `synthesis` | 回答一个明确问题，或形成跨来源比较、判断和阶段性结论 | 没有来源依据的个人猜测 |

## 5. 页面内容要求

页面没有固定章节数量，但通常应包含：

- 一段可直接阅读的摘要。
- 有来源支持的关键事实或论点。
- 指向相关实体、概念和主题的交叉引用。
- 来源链接和必要的精确定位。
- 已知局限、未解决问题或数据缺口。
- `contested` 或 `stale` 页面所需的专门说明。

不要为了模板完整而制造空章节。模板中的可选部分在无内容时应删除。

## 6. 引用与可追溯性

### 来源页

来源页是 Wiki 与 `raw/` 之间的稳定中介：

```yaml
source_path: "raw/articles/example.md"
source_url: "https://example.com/article"
retrieved: "2026-12-12"
```

来源页必须：

- 链接到原始资料。
- 概括来源的核心主张，而不是复制全文。
- 记录作者、发布日期、方法、语境和明显局限（若可得）。
- 为后续引用保留章节、页码、时间戳或段落定位。

### 多格式来源定位

| 来源类型 | 推荐定位 |
|---|---|
| Markdown/文本 | 标题、章节或段落 |
| 网页 | 标题、章节锚点或引用段落 |
| PDF | `p. 印刷页码（PDF p. 物理页码）`、章节、图表编号 |
| 图片 | 图号、区域、坐标或 OCR 行号 |
| 视频 | `HH:MM:SS` 时间戳和章节 |
| Word | 标题、章节或稳定页码 |
| Excel | 工作表、单元格范围、表头 |
| PowerPoint | 幻灯片编号和备注 |

详细提取规则见 `ingestion-formats.md`。无法可靠提取的多模态内容必须标注为资料缺口，不能根据文件名或上下文猜测内容。

### 内容页引用

推荐格式：

```markdown
LLM Wiki 将知识维护成本从查询时转移到增量编译阶段
（[[sources/karpathy-llm-wiki-2026|Karpathy: LLM Wiki]] §The core idea）。
```

如果同一来源包含多个关键位置，分别标注定位，例如 `§Operations`、`p. 12`、`00:13:40`。

### 引用规则

- 每个实质结论至少能追溯到一个来源页。
- 综合结论可以引用多个来源，并说明综合方式。
- 来源之间冲突时并列展示，不要只保留更“新”或更符合偏好的说法。
- 没有来源支持的推断必须明确标记为推断、假设或待验证。

## 7. 冲突与过时处理

发现冲突时：

1. 不要删除旧主张。
2. 比较来源质量、日期、方法、语境和定义差异。
3. 在相关页面增加或更新“争议与冲突”部分。
4. 将受影响页面状态设为 `contested`，并降低 `confidence`。
5. 在 `wiki/log.md` 记录冲突来源和待解决问题。
6. 只有获得足够证据或用户明确决策后，才收敛结论并恢复 `active`。

发现过时信息时：

- 保留历史结论和原始来源。
- 标明被哪个新来源取代、取代范围和仍可能有效的部分。
- 将页面标记为 `stale`，或更新为带有历史说明的 `active` 内容。

## 8. `index.md`

`index.md` 是内容导航，不是变更日志。每次新增、删除、重命名或实质修改页面后更新。

建议结构：

```markdown
# Wiki Index

> 最后更新：2026-12-12

## 来源
- [[sources/example|示例来源]] — 一句话摘要

## 实体
- [[entities/example|示例实体]] — 一句话摘要

## 概念
- [[concepts/example|示例概念]] — 一句话摘要

## 主题
- [[topics/example|示例主题]] — 一句话摘要

## 综合
- [[syntheses/example|示例综合]] — 一句话摘要
```

要求：

- 每个 Wiki 内容页至少出现一次。
- 每项包含链接和一句话说明。
- 可按领域增加二级分类，但保持可扫描。
- 不要把完整正文复制进 index。

## 9. `log.md`

`log.md` 是按时间追加的操作记录，不是内容目录。

标准条目：

```markdown
## [2026-12-12] ingest | 来源标题

- 新增：`sources/example`
- 更新：`concepts/example`、`topics/example`
- 冲突：无
- 后续：补充另一来源进行验证
```

约定：

- 标题格式固定为 `## [YYYY-MM-DD] action | subject`。
- 常用 action：`init`、`ingest`、`query`、`lint`、`schema`、`maintain`。
- 已有条目只追加，不重写历史；勘误以新条目记录。
- 批量操作可为每个来源创建条目，并额外记录一个批次摘要。

## 10. 检索与规模

默认使用 `index.md` 加全文搜索，不要求向量数据库或 embedding 基础设施。

- 小规模：先读 index，再读相关页面。
- 中规模：使用 `scripts/search_wiki.py` 或 `rg`。
- 大规模：先评估现有搜索是否足够，再引入外部工具；不要让索引基础设施成为初始化前置条件。
- PDF extraction 默认只索引 `latest.json` 指向的当前 `content.md`，跳过历史 extraction、
  源目录 metadata/bundle、manifest/structure 以及被 `content.md` 覆盖的
  `chapters/`、`pages/`、`tables/`；显式使用 `--include-fragments` 才搜索当前版本片段。

## 11. Obsidian 兼容

默认兼容 Obsidian：

- 使用 `[[wikilinks]]`。
- 使用 YAML frontmatter。
- 图片和附件放在 `raw/assets/`。
- 页面文件保持纯 Markdown。
- 不依赖必须安装的 Obsidian 插件才能读取内容；Dataview 等能力只能作为增强。
