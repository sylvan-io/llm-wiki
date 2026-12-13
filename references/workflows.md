# LLM Wiki 工作流

## 1. 通用执行顺序

除用户另有明确要求外，每次会修改 Wiki 的任务都按以下顺序执行：

1. 确定目标 Wiki 根目录。
2. 读取目标 `AGENTS.md`。
3. 读取 `wiki/index.md` 和 `wiki/log.md` 的最近条目。
4. 检查与本任务相关的现有页面，避免创建重复页面。
5. 判断是否需要原始来源；需要时先读 `raw/`。
6. 执行修改。
7. 更新 `wiki/index.md` 与 `wiki/log.md`。
8. 运行 `scripts/lint_wiki.py`，修复由本次修改引入的问题。
9. 汇报结果、冲突和未解决问题。

只读查询不需要写 log，除非用户要求记录一次重要的分析或决定。

## 2. 初始化

### 触发条件

- 用户要求创建新的 LLM Wiki。
- 目标工程存在 `raw/` 或资料，但没有 `wiki/` 结构。
- 用户希望把现有项目改造成持久知识库。

### 步骤

1. 要求用户明确指定目标根目录。不要默认使用当前目录，也不要把 Skill 源码目录误当成目标 Wiki。
2. 检查是否已有 `AGENTS.md`、`raw/` 或 `wiki/`。已有内容时先分析并说明如何兼容，不要覆盖。
3. 使用初始化脚本：

```bash
python3 <skill-dir>/scripts/init_wiki.py --root <target-root> --title "知识库名称"
```

4. 若无法运行脚本，复制 `assets/wiki-template/` 中的目录和文件，并把 `{{DATE}}`、`{{WIKI_TITLE}}`、`{{ROOT_NAME}}` 替换为实际值。
5. 阅读生成后的 `AGENTS.md`，确认是否还需要加入用户的语言、领域或页面偏好。
6. 运行 lint。
7. 汇报结构。不要自动创建示例知识页。

初始化会创建 `.inbox/pdf/` 和 `raw/documents/pdf/`，供本地 PDF 导入使用。这两个目录
属于可选运行目录；已有 Wiki 缺少它们时 lint 不应失败，首次运行 PDF 导入器时会按需创建。

### 已有项目初始化注意

- 已有 `raw/`：保留内容，只新增 Wiki 层。
- 已有 `wiki/`：先审计而非重新初始化。
- 已有 `AGENTS.md`：先阅读并合并规则，不要直接覆盖。
- 已有 Git 历史：不自动创建 commit。

## 3. Ingest

### 默认模式

默认采用交互式 ingest：

1. 读取来源并形成初步理解。
2. 向用户给出紧凑的变更计划：来源页、拟新增页面、拟更新页面、主要冲突和不确定点。
3. 用户确认后写入。若用户已经明确说“直接 ingest/直接处理”，可跳过确认，但仍按完整流程执行。

### 输入资料检查

- 资料是否已在 `raw/` 中。
- 文件是否完整可读。
- 是否存在 URL、作者、日期、版本等元数据。
- 是否为同一来源的重复副本。
- 是否含图片、表格、脚注或代码，需要额外处理。

如果资料不在 `raw/`：

- 本地文件：征得用户同意后复制到 `raw/`，保留原文件名或使用稳定命名。
- 网页：在用户要求获取该 URL 时保存 Markdown 或 HTML 快照到 `raw/`，并记录 URL 与获取日期。
- PDF、图片、视频和 Office 文件：保留原始文件；OCR、转录、文本提取和表格导出保存到 `raw/derived/<source-slug>/`，不能替代原始文件。
- 不要修改或删除用户原有文件。

各格式的提取工具、引用定位和失败处理见 `references/ingestion-formats.md`。

### 内置 crawler 来源包

当来源由内置 crawler 直接下载到 Wiki 时，确定性部分由 `scripts/import_source.py` 完成：

1. 校验 `bundle.json` 和主文件。
2. 以 `platform + content_type + external_id` 识别逻辑来源，以主文件 SHA-256 识别内容版本。
3. 将原件写入 `raw/articles/` 或 `raw/videos/`，视频转录写入 `raw/derived/`。
4. 生成来源页骨架、公众号发布者实体和作者实体；非微信平台生成作者/频道实体。
5. 更新 index/log，并把任务写入 `.compile-queue/`。

随后 Agent 使用 `scripts/compile_queue.py --next --json` 领取任务，完成来源摘要和引用后使用 `--complete` 标记完成。转录失败时仍保留视频和元数据，不根据未转录视频编造内容。

### 本地 PDF 书籍与教材

当来源是带文本层的单栏书籍、教材或报告时，先检查后端：

```bash
python3 <skill-dir>/scripts/import_pdf.py --doctor
```

再通过确定性入口完成原件入库、提取、来源页和编译任务：

```bash
python3 <skill-dir>/scripts/import_pdf.py \
  --root <target-root> \
  --title "教材标题" \
  --author "作者" \
  /path/to/book.pdf
```

批量目录会递归收集 `.pdf`；多个输入不得使用统一的 `--title`、`--author` 或
`--published`，需要覆盖元数据时逐个导入。仅检查提取质量、不生成来源页和队列时使用
`--extract-only`。

PDF 第一版不执行 OCR。整份无文本层标记 `no_text_layer`，混合扫描页标记 `partial`；
加密文件标记 `encrypted` 且不解密。后端按 `PyMuPDF → Poppler → pypdf` 降级，结构状态
依次为 `structured`、`degraded`、`text_only`。PyMuPDF 的 AGPL 许可已确认接受，依赖安装：

```bash
python3 -m pip install -r <skill-dir>/scripts/pdf/requirements.txt
```

原件写入 `raw/documents/pdf/`，派生结果写入
`raw/derived/<source-key>/<capture-id>/extractions/`。`--reextract` 创建新版本，不覆盖
历史 extraction。章节文件始终生成；表格和图注只是尽力恢复，不能可靠恢复时保留缺口。
引用使用 `p. 印刷页码（PDF p. 物理页码）`，无印刷页码时使用 `PDF p. 物理页码`。

### 分析内容

读取来源后，提取：

- 核心主张和论证结构。
- 新实体、概念、术语和关系。
- 与现有页面的增量，而不是重复摘要。
- 与既有结论一致、补充、冲突或过时之处。
- 重要引用位置：章节、页码、时间戳、图表编号。
- 来源局限、方法、语境和潜在偏差。

### 规划页面

至少考虑：

- 一个 `sources/` 来源页。
- 受影响的 `entities/` 页面。
- 受影响的 `concepts/` 页面。
- 受影响的 `topics/` 页面。
- 是否需要新的 `syntheses/` 页面。

一个来源可能合理影响 5–15 个页面，但不要为了数量而制造低价值页面。优先更新已有规范页。

### 写入顺序

1. 创建或更新来源页，记录 `source_path` 和元数据。
2. 更新实体页中的事实、关系和来源。
3. 更新概念页中的定义、机制、争议和案例。
4. 更新主题页的跨来源综述。
5. 必要时创建或更新 synthesis 页。
6. 补充双向交叉链接。
7. 更新 `index.md`。
8. 追加 `log.md`。
9. 运行 lint。

### 冲突处理

- 先判断是定义差异、语境差异、时间差、方法差异还是实质矛盾。
- 在相关页面新增“争议与冲突”内容，并列出来源。
- 设置 `status: contested`，必要时降低 `confidence`。
- 不要因为新来源更晚就自动认为它更正确。
- 在 log 中记录待解决的问题和可能需要的补充资料。

### 完成汇报

汇报应简短但完整：

- 处理了什么来源。
- 新增和更新了哪些页面。
- 形成的关键增量。
- 发现的冲突或过时点。
- 当前数据缺口。
- lint 结果。

## 4. Query

### 检索顺序

1. 读取 `wiki/index.md`。
2. 选择相关页面；必要时读取多个候选页。
3. 使用搜索脚本定位关键词：

```bash
python3 <skill-dir>/scripts/search_wiki.py --root <target-root> --scope wiki "关键词"
```

在 `raw/` 中搜索 PDF 时，默认只读 `latest.json` 指向的当前 extraction 的 `content.md`，
不搜索历史 extraction、manifest/structure，也不重复读取当前版本的 `chapters/`、`pages/`
和 `tables/`。需要逐页或逐章核对当前版本时增加 `--include-fragments`。

4. 对关键事实、数字、引用和高风险结论，读取来源页并核对 `raw/`。
5. 如果 Wiki 没有覆盖问题，检查 `raw/` 是否存在尚未 ingest 的相关资料。

### 回答要求

- 直接回答问题，不要只复述 index。
- 综合多个页面时说明依据和推理边界。
- 引用来源页，并尽量给出 `raw/` 中的精确位置。
- 区分“Wiki 中已有结论”“本次综合推断”和“资料缺口”。
- 不把聊天中的临时推测写成确定事实。

### 归档查询结果

只有用户明确要求归档时才执行：

1. 判断结果是否足够稳定、可复用。
2. 使用 `syntheses/` 模板创建页面。
3. 在 frontmatter 中列出相关来源。
4. 添加与实体、概念、主题页面的交叉链接。
5. 更新 `index.md` 和 `log.md`。
6. 运行 lint。

如果答案只是一次性解释、低置信度推测或很快会变化的状态，建议不归档。

## 5. Lint

### 自动检查

运行：

```bash
python3 <skill-dir>/scripts/lint_wiki.py --root <target-root>
```

脚本检查：

- 必要目录和文件是否存在。
- Wiki 页面的 frontmatter 是否完整。
- Wikilink 和相对 Markdown 链接是否可解析。
- `index.md` 是否覆盖内容页面。
- 内容页面是否存在明显孤立。
- `log.md` 标题是否使用可解析格式。

严格模式：

```bash
python3 <skill-dir>/scripts/lint_wiki.py --root <target-root> --strict
```

### 人工语义检查

脚本通过不代表 Wiki 健康。继续检查：

- 同一概念是否存在多个重复页面。
- 页面是否只引用二手摘要而没核对来源。
- 重要概念是否只有提及、没有独立页面。
- 是否存在缺少入站链接的孤岛。
- 是否有页面仍引用已标记 `stale` 的结论。
- 是否存在未解决的 `contested` 状态。
- 是否有相互矛盾的摘要或定义。
- 是否遗漏关键交叉引用。
- 是否存在应补来源的数据缺口。
- 是否有可转化为研究问题的空白。

### 修复原则

- 小范围、确定性修复可直接执行。
- 大规模重命名、合并、删除或语义重写先报告计划。
- 不自动删除页面；优先合并并在 log 中记录。
- 不修改 `raw/` 来“修复” Wiki 错误。
- 修复后重新运行 lint，并在 log 中记录结果。

## 6. 批量 Ingest

只有用户明确要求批量处理时使用。

1. 为每个来源建立独立来源页。
2. 先按来源逐个提取，不要把所有内容压成一个摘要。
3. 所有来源处理完后，再统一更新跨来源主题页和 synthesis 页。
4. 对相互冲突的来源建立明确的冲突矩阵。
5. `log.md` 可记录一个批次摘要加每个来源的独立条目。
6. 最后执行一次全量 lint。

如果批量资料很多，可按目录、主题或用户指定顺序分批，并在每批结束后汇报。

## 7. 多格式资料

- Markdown 和纯文本可直接读取；其他编码或提取结果放入 `raw/derived/`。
- 网页在用户明确要求时保存快照，并记录原始 URL、最终 URL、标题和获取日期。
- PDF 第一版只使用文本层，不执行 OCR；书籍/教材优先使用 `import_pdf.py`，保留章节、
  物理/印刷页码、表格和图注状态。扫描页记录缺口，不猜测内容。
- 图片放入 `raw/assets/` 后单独查看；OCR 和图表读数标明机器提取与不确定性。
- 视频优先使用字幕、文字稿或用户提供的转录，引用必须带时间戳。
- Word、Excel 和 PowerPoint 保留章节、工作表/单元格或幻灯片编号；不执行宏或嵌入代码。
- 二进制原件不能仅凭文件存在就视为已读；无法可靠提取时只接入已确认内容并报告缺口。

详细规则见 `references/ingestion-formats.md`。

## 8. Schema 演进

当需要改变目录、frontmatter 或工作流时：

1. 说明变更原因和影响范围。
2. 优先选择向后兼容、可增量迁移的方案。
3. 更新目标 `AGENTS.md`。
4. 更新受影响页面和 index。
5. 在 log 中记录 `schema` 操作。
6. 运行 lint。

不要在未告知用户的情况下大规模重命名目录或改变链接格式。
