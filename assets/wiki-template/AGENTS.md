# {{WIKI_TITLE}} Wiki Schema

本工程是一个 LLM Wiki。目标不是每次查询时重新从文档中检索答案，而是持续维护一个可追溯、相互链接的 Markdown 知识库。

## 角色

- 人类负责选择来源、提出问题、指导分析方向和审阅重要变化。
- LLM 负责阅读来源、维护页面、交叉引用、索引、日志和一致性。
- Wiki 是主要知识产物；聊天回答只有在明确要求时才归档。

## 目录

```text
raw/                不可变原始资料
raw/assets/         图片和附件
raw/derived/        OCR、转录、文本提取等派生内容
raw/documents/pdf/  PDF 原件及捕获版本
.inbox/crawler/     crawler 暂存在途来源包
.inbox/pdf/         本地 PDF 导入暂存区
.compile-queue/     待 LLM 编译的来源任务
wiki/index.md       内容目录
wiki/log.md         追加式操作日志
wiki/sources/       单个来源的结构化摘要
wiki/entities/      人物、组织、产品、地点、事件等实体
wiki/concepts/      概念、方法、术语和原则
wiki/topics/        跨来源主题综述
wiki/syntheses/     比较、分析和重要问答归档
```

## 不变量

1. `raw/` 中的既有文件不可改写、截断或删除。只允许新增原始资料及其明确标注的派生文件。
2. 每个事实和综合结论必须能追溯到来源页及其原始资料。
3. 每个 Wiki 内容页必须有 YAML frontmatter；`index.md` 和 `log.md` 除外。
4. 每次 ingest、查询归档、lint 修复或 schema 变更都必须更新 `wiki/index.md` 和 `wiki/log.md`。
5. Query 默认只回答，不自动归档。
6. 不自动执行 git commit、push、批量删除或大规模重命名。
7. 新来源与旧结论冲突时，保留旧结论、记录冲突并将相关页面标记为 `contested`。
8. 找不到证据时标记未知或待验证，不编造事实、引用或页面。

## 页面格式

除 `index.md` 和 `log.md` 外，每个页面使用：

```yaml
---
title: "页面标题"
type: source | entity | concept | topic | synthesis
status: active | contested | stale
created: "YYYY-MM-DD"
updated: "YYYY-MM-DD"
tags: []
aliases: []
sources: []
confidence: high | medium | low
---
```

来源页额外包含：

```yaml
source_path: "raw/path/to/source"
derived_path: "raw/derived/source-slug/content.md"
source_type: article
source_url: "https://example.com/source"
published: "YYYY-MM-DD"
retrieved: "YYYY-MM-DD"
extraction_status: success
structure_status: structured
extraction_backend: pymupdf
pdf_page_count: 320
```

要求：

- 文件名使用小写英文 kebab-case。
- 人类可读标题可以使用中文或其他语言。
- 使用 Obsidian 兼容的 `[[path/to/page|显示文本]]`。
- 内容页通过 `sources: ["sources/slug"]` 关联来源页。
- 引用写成：`（[[sources/slug|来源标题]] §3.2）`。
- `contested` 页面必须包含“争议与冲突”部分。
- `stale` 页面必须说明过时风险和被取代范围。
- 原始文件不得改写；派生文本放入 `raw/derived/<source-slug>/`，不能替代原件。
- PDF 原件放入 `raw/documents/pdf/<source-key>/<capture-id>/document.pdf`；重新提取时
  在 `raw/derived/<source-key>/<capture-id>/extractions/` 下创建新版本，不覆盖旧结果。

## 多格式资料

- Markdown 和纯文本：直接读取，保留标题、表格、脚注和代码结构。
- 网页：用户明确要求时保存快照，记录原始 URL、最终 URL、标题和获取日期。
- PDF：第一版只处理带文本层的单栏书籍、教材和报告，不执行 OCR。后端按
  `PyMuPDF → Poppler → pypdf` 降级，结构状态为 `structured`、`degraded` 或
  `text_only`；整份无文本层标记 `no_text_layer`，混合扫描页标记 `partial`。加密文件
  只识别、不解密。引用写 `p. 印刷页码（PDF p. 物理页码）`；无印刷页码时写
  `PDF p. 物理页码`。
- 图片：放入 `raw/assets/` 后单独查看；OCR、图表读数和视觉推断标明不确定性。
- 视频：优先使用字幕或文字稿，引用必须带时间戳；未查看的画面不能声称已理解。
- 内置 crawler 来源：视频原件必须保存在 `raw/videos/`，转录保存在 `raw/derived/`；微信来源同时维护公众号发布者实体和文章作者实体。
- Office：Word 保留章节，Excel 记录工作表和单元格，PowerPoint 记录幻灯片编号；不执行宏、脚本或外部命令。
- 工具选择、派生文件命名和失败处理的详细规则由 LLM Wiki Skill 提供；若 Skill 不在当前环境中，按本节约束执行。

## Ingest

默认先给出简短的变更计划，再执行；用户明确要求直接处理时可连续完成。

1. 读取本文件、`wiki/index.md`、`wiki/log.md` 最近条目和相关页面。
2. 确认来源位于 `raw/`；外部资料先建立不可变副本并记录 URL、路径和获取日期。
3. 按资料格式提取内容；派生文本写入 `raw/derived/`，并在来源页记录 `source_path`、可用的 `derived_path` 和提取局限。
   PDF 书籍/教材使用 `scripts/import_pdf.py`。默认全文搜索只索引 extraction 的
   `content.md`，需要逐章或逐页核对时给 `search_wiki.py` 增加 `--include-fragments`。
4. 提取摘要、实体、概念、主题、矛盾、引用位置和来源局限。
5. 创建或更新来源页。
6. 更新受影响实体页、概念页、主题页和必要的 synthesis 页。
7. 补充交叉链接。
8. 更新 `wiki/index.md`。
9. 追加 `wiki/log.md`。
10. 运行健康检查。

不要为了页面数量制造低价值内容。优先更新已有规范页。

## Query

1. 先读 `wiki/index.md`。
2. 选择并阅读相关 Wiki 页面。
3. 对关键事实和重要结论核对来源页及 `raw/` 原始位置。
4. 用证据回答问题并给出来源链接和定位。
5. 明确区分已有结论、综合推断和资料缺口。
6. 只有用户明确要求时才把答案归档到 `wiki/syntheses/`。

## Lint

定期检查：

- 结构、frontmatter、链接、索引覆盖和孤立页面。
- 重复概念、缺少独立页面的重要概念。
- 矛盾、过时结论、未解决的 `contested` 状态。
- 缺少交叉引用、来源薄弱或数据缺口。
- 可转化为新研究问题或新来源需求的内容。

小范围确定性修复可直接执行；大规模合并、删除或语义重写先报告计划。

## Index

`wiki/index.md` 按内容分类列出每个 Wiki 页面，每项包含链接和一句话说明。新增、删除、重命名或实质更新页面后同步修改。

## Log

`wiki/log.md` 只追加，不改写历史。条目标题使用：

```markdown
## [YYYY-MM-DD] action | subject
```

常用 action：`init`、`ingest`、`query`、`lint`、`schema`、`maintain`。

## 当前偏好

- 语言：中文优先。
- 链接：Obsidian wikilinks。
- 检索：index 优先，辅以全文搜索；默认不使用 embedding。
- 领域：研究、个人成长。
- 资料类型：Markdown/文本、网页 URL、PDF、图片、视频、Office 文档。
- 初始化日期：{{DATE}}
