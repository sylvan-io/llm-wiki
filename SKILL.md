---
name: llm-wiki
description: Initialize and maintain a persistent, interlinked Markdown knowledge base (LLM Wiki, 知识库) for research and personal growth from Markdown, text, web pages, PDFs, images, video, and Office files, including capture from WeChat articles, Douyin, WeChat Channels, and YouTube through the integrated crawler. Use when the user wants to create an LLM Wiki, download social/media sources into it, ingest sources, query or synthesize maintained knowledge, file a useful answer back into the wiki, audit contradictions and stale or orphan pages, or evolve the wiki schema. Do not use for one-off document Q&A that should not become a persistent knowledge base.
metadata:
  short-description: Build and maintain an LLM Wiki
---

# LLM Wiki

帮助用户把一个目标工程维护成持续积累、相互链接的 Markdown 知识库。核心产物不是一次性的 RAG 回答，而是可复用的 Wiki 页面、交叉引用、冲突记录和可追溯来源。

## 先判定工作区

- 本 `SKILL.md` 所在目录是 Skill 源码目录，不是 Wiki 数据目录。
- Wiki 根目录必须在初始化时由用户明确指定；未指定时先询问，不要自行选择目录。
- 如果当前目录看起来是 Skill 源码目录（同时存在 `SKILL.md`、`references/` 和 `scripts/`），不要在其中初始化 Wiki，先询问目标路径。
- Wiki 初始化后，以目标根目录的 `AGENTS.md` 为权威 schema。若本 Skill 与目标 `AGENTS.md` 冲突，优先目标 schema，除非用户要求升级它。

## 核心不变量

1. `raw/` 是唯一事实来源，必须保持不可变。只能读取、复制或新增原始资料；不要改写已有原始文件。OCR、转录、文本提取等派生内容放在 `raw/derived/`，不能替代原件。
2. Wiki 中的事实、综合结论和关系必须能追溯到 `raw/` 或明确的 Wiki 来源页。找不到依据时，标记为未知或待验证，不要编造。
3. 每个 Wiki 内容页使用 YAML frontmatter，并与 `references/schema.md` 及目标 `AGENTS.md` 保持一致。
4. 每次 ingest、归档查询、lint 修复或 schema 变更，都要同步更新 `wiki/index.md` 与 `wiki/log.md`。
5. Query 默认只返回回答；只有用户明确要求“归档”“写回 Wiki”或“保存为页面”时，才创建 `syntheses/` 页面。
6. 不自动执行 `git commit`、`git push`、批量删除或重写 `raw/`。这些动作必须由用户明确要求。
7. 新资料与原结论冲突时，不要静默覆盖。保留旧结论、记录冲突、降低置信度，并将页面标记为 `contested`。
8. 更新既有页面时保留仍有价值的观点和来源，只做有证据支持的合并、修订或废弃。

## 选择工作流

### Init

当目标工程还没有 Wiki 结构时：

1. 阅读 `references/schema.md`。
2. 确认目标根目录。若用户未指定，先询问；不要默认使用当前工作目录，也不要初始化在 Skill 源码目录。
3. 运行初始化脚本，或复制 `assets/wiki-template/` 到目标根目录。
4. 检查生成后的 `AGENTS.md`、`wiki/index.md` 和 `wiki/log.md`。
5. 只汇报创建结果，不擅自导入示例知识。

```bash
python3 <skill-dir>/scripts/init_wiki.py --root <target-root> --title "知识库名称"
```

### Ingest

当用户要求把资料加入 Wiki 时：

1. 阅读目标 `AGENTS.md`、`wiki/index.md`、`wiki/log.md` 最近记录，以及 `references/workflows.md` 的 Ingest 部分。
2. 确认资料已位于 `raw/`；若资料在外部，先在 `raw/` 中建立不可变副本，并记录原始 URL、路径或获取时间。按 `references/ingestion-formats.md` 处理 Markdown、网页、PDF、图片、视频和 Office 文档。
3. 先分析摘要、实体、概念、主题、矛盾和受影响页面。默认给出简短的变更计划，再执行；用户已明确要求直接处理时可连续完成。
4. 创建或更新来源页、相关实体/概念/主题页；需要跨来源综合时创建或更新 synthesis 页。
5. 更新 `wiki/index.md`、`wiki/log.md`，然后运行 lint。
6. 汇报新增/修改页面、关键结论、冲突和待补资料。

#### PDF 书籍与教材

当用户要把本地 PDF 书籍、教材或报告加入 Wiki 时，优先使用确定性导入器：

```bash
python3 <skill-dir>/scripts/import_pdf.py --doctor
python3 <skill-dir>/scripts/import_pdf.py \
  --root '<target-root>' \
  --title '教材标题' \
  --author '作者' \
  '/path/to/book.pdf'
```

- 第一版只支持带文本层的单栏书籍/教材，不执行 OCR。整份无文本层时记录 `no_text_layer`，混合扫描页时记录 `partial`，不要猜测缺失正文。
- 后端按 `PyMuPDF → Poppler → pypdf` 自动降级，结构状态分别为 `structured`、`degraded`、`text_only`。PyMuPDF 采用 AGPL，本项目已接受该许可。
- 原件保存到 `raw/documents/pdf/`，提取结果保存到 `raw/derived/<source-key>/<capture-id>/extractions/`。重新提取时使用 `--reextract` 新建版本，不覆盖旧结果。
- 加密 PDF 只识别、不解密；依赖安装在 `scripts/pdf/requirements.txt`，使用 `python3 -m pip install -r <skill-dir>/scripts/pdf/requirements.txt`。
- 批量目录会递归收集 PDF。多个输入不得统一指定 `--title`、`--author` 或 `--published`，应逐个导入需要覆盖元数据的文件。
- 只检查或提取而不创建来源页和编译任务时使用 `--extract-only`。
- PDF 引用写成 `p. 印刷页码（PDF p. 物理页码）`；没有可靠印刷页码时写 `PDF p. 物理页码`。默认搜索只读 `latest.json` 指向的当前 extraction 的 `content.md`，不搜索历史提取或 manifest/structure；`--include-fragments` 才搜索当前版本的章节、页面和表格。

#### 内置 crawler 来源包

当用户要求把微信公众号文章、抖音、视频号或 YouTube 内容直接下载到知识库时：

1. 确认用户已在目标根目录运行初始化脚本。初始化会创建 `.inbox/crawler/` 和 `.compile-queue/`。
2. 使用本 Skill 内置的 `scripts/crawler` 抓取；指定 `--wiki-root` 后会在当前进程直接调用 importer，不启动外部 crawler 命令：

```bash
python3 <skill-dir>/scripts/crawl.py crawl '<url>' \
  --wiki-root '<target-root>'
```

3. importer 会完成确定性步骤：内容哈希去重、原始资料原子写入 `raw/`、字幕/视频转录、来源页骨架、公众号发布者/作者实体页、index/log 和 `.compile-queue/` 任务。视频转录先使用外挂字幕或内嵌字幕轨道，再按 `faster-whisper`、`whisper-ctranslate2`、`whisper`、`mlx_whisper` 的顺序查找本机 ASR 工具；可用 `--asr-executable` 指定工具。
4. 使用队列脚本选择待编译来源：

```bash
python3 <skill-dir>/scripts/compile_queue.py --root '<target-root>' --next --json
```

5. 把对应来源页从 `compile_status: pending` 编译为摘要、关键主张、带章节或时间戳的引用，并补入已有概念和主题页。
6. 编译完成后标记任务和来源页状态：

```bash
python3 <skill-dir>/scripts/compile_queue.py --root '<target-root>' \
  --complete '<queue-file>'
```

7. 再次更新 index/log 并运行 lint。
8. 不要为视频编造未转录内容；转录失败时只总结可确认的元数据，并在来源页保留缺口。安装或指定 ASR 工具后，可用同一 URL 重新运行 crawler；重复内容会自动重试失败的字幕/转录。

### Query

当用户针对 Wiki 提问时：

1. 先读 `wiki/index.md`，再检索相关页面。优先使用：

```bash
python3 <skill-dir>/scripts/search_wiki.py --root <target-root> --scope wiki "查询词"
```

搜索 `raw/` 时，默认只索引每个 PDF extraction 的 `content.md`，不重复索引其
`chapters/`、`pages/` 和 `tables/`。需要检查这些片段时增加
`--include-fragments`。

2. 读取相关 Wiki 页面；对关键事实或高风险结论，继续核对来源页和 `raw/` 中的原始位置。
3. 用 Wiki 页面中的证据综合回答，并给出可点击的来源链接与必要的定位（章节、页码、时间戳）。
4. 证据不足时明确说明缺口，并建议需要补充的资料；不要把推测写成 Wiki 事实。
5. 只有用户明确要求时才归档回答；归档时使用 synthesis 模板，并同步 index 与 log。

### Lint

当用户要求健康检查，或一次较大更新结束后：

1. 运行：

```bash
python3 <skill-dir>/scripts/lint_wiki.py --root <target-root>
```

2. 处理结构、链接、索引、孤立页面和 frontmatter 问题。
3. 人工检查脚本无法判断的语义问题：矛盾、过时结论、缺失概念页、薄弱证据、缺失交叉引用、待补来源。
4. 默认先报告问题和修复计划；用户已授权修复时再批量修改。
5. 修复后重新运行 lint，并把 lint 结果追加到 `wiki/log.md`。

### Schema 演进

当现有约定无法表达用户需求时，先提出小幅、向后兼容的 schema 变更，说明影响页面和迁移方式。获得确认后同时更新目标 `AGENTS.md`、相关模板与 index；不要只改一两个页面而留下不一致规则。

## 页面与引用约定

- 文件和目录使用小写英文 kebab-case；页面标题使用用户语言。
- 使用 Obsidian 兼容的 `[[path/to/page|显示文本]]` 链接。
- 内容页通过 `sources: ["sources/slug"]` 关联来源页。
- 来源页记录 `source_path`，并链接到对应的 `raw/` 文件。
- 引用建议写成：`（[[sources/slug|来源标题]] §3.2）`。
- 图片放在 `raw/assets/`，来源页保留相对路径和上下文说明。
- `wiki/index.md` 负责内容导航，`wiki/log.md` 负责按时间追加操作记录。

## 参考文件

按需读取，不要一次加载全部：

- `references/schema.md`：目标目录、frontmatter、索引、日志和冲突规则。
- `references/workflows.md`：init、ingest、query、lint、批量处理和 schema 演进细节。
- `references/ingestion-formats.md`：Markdown、网页、PDF、图片、视频和 Office 文档的提取、派生与引用规则。
- `references/page-templates.md`：各类页面模板。
- `assets/wiki-template/`：首次初始化时复制到目标工程的骨架。

脚本是确定性辅助工具，不是唯一实现方式。若脚本不可运行，按相同不变量手动完成，并明确说明使用了手动流程。
