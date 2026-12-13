# LLM Wiki Skill

一个面向 Codex 等 LLM Agent 的 Skill，用于在研究和个人成长场景中初始化并持续维护持久化、相互链接的 Markdown 知识库。

设计基于 Karpathy 的 [LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) 模式：

- `raw/` 保存不可变的原始资料。
- `raw/derived/` 保存 OCR、字幕、转录和文本提取等派生内容。
- `wiki/` 保存 LLM 持续维护的结构化知识。
- `AGENTS.md` 定义目标工程的 Wiki schema。
- `wiki/index.md` 提供内容导航。
- `wiki/log.md` 记录追加式操作历史。
- Ingest、Query、Lint 都可以把有价值的结果沉淀回 Wiki。

本仓库只包含 Skill 源码和初始化模板，不是 Wiki 数据目录。

## 目录

```text
.
├── SKILL.md
├── agents/openai.yaml
├── references/
│   ├── schema.md
│   ├── workflows.md
│   ├── ingestion-formats.md
│   └── page-templates.md
├── scripts/
│   ├── init_wiki.py
│   ├── import_source.py
│   ├── import_pdf.py
│   ├── compile_queue.py
│   ├── crawl.py
│   ├── crawler/
│   ├── pdf/
│   ├── search_wiki.py
│   └── lint_wiki.py
├── tests/
│   ├── test_scripts.py
│   ├── test_import_source.py
│   └── test_crawler_integration.py
└── assets/
    └── wiki-template/
        ├── AGENTS.md
        ├── raw/
        └── wiki/
```

## 能力

- 初始化 Obsidian 兼容的 LLM Wiki 目录。
- 接入 Markdown/文本、网页 URL、PDF、图片、视频和 Office 文档。
- 按来源页、实体页、概念页、主题页和 synthesis 页组织知识。
- 在目标工程 `AGENTS.md` 中固化 ingest、query、lint 和维护规则。
- 无第三方依赖的全文搜索，覆盖 Wiki、原始文本和 `raw/derived/`。
- 检查 frontmatter、链接、索引覆盖、孤立页面和日志格式。
- 使用内置 crawler 直接抓取公众号、抖音、视频号和 YouTube，自动完成去重、原始资料入库、视频转录、来源页和作者实体页生成。
- 默认不修改 `raw/`、不自动 commit、不自动归档查询结果。

## 安装

将整个仓库放入 Codex 的 Skill 目录：

```bash
mkdir -p "${CODEX_HOME:-$HOME/.codex}/skills"
cp -R /path/to/llm-wiki "${CODEX_HOME:-$HOME/.codex}/skills/llm-wiki"
```

安装后可通过 `$llm-wiki` 显式调用，或由 Agent 根据 description 自动选择。

## 使用

### 初始化目标工程

```text
Use $llm-wiki to initialize a persistent knowledge base in this project.
```

或在目标工程中直接运行：

```bash
python3 <skill-dir>/scripts/init_wiki.py --root . --title "My Knowledge Base"
```

初始化会创建：

```text
AGENTS.md
raw/
raw/assets/
raw/derived/
raw/documents/pdf/
wiki/index.md
wiki/log.md
wiki/sources/
wiki/entities/
wiki/concepts/
wiki/topics/
wiki/syntheses/
.inbox/crawler/
.inbox/pdf/
.compile-queue/
```

### Ingest

```text
Use $llm-wiki to ingest raw/articles/example.md into the wiki.
```

默认先给出变更计划，确认后更新来源页、实体/概念/主题页、index 和 log。

### 导入本地 PDF 书籍或教材

PDF 导入面向带文本层的单栏书籍、教材和报告，不执行 OCR。先用 `--doctor`
检查当前解释器可用的提取后端：

```bash
python3 <skill-dir>/scripts/import_pdf.py --doctor
```

需要结构化表格提取时安装 PDF 依赖；未安装 PyMuPDF 时会自动降级到 Poppler，
再降级到 pypdf：

```bash
python3 -m pip install -r <skill-dir>/scripts/pdf/requirements.txt
```

导入单个 PDF：

```bash
python3 <skill-dir>/scripts/import_pdf.py \
  --root /path/to/knowledge \
  --title "教材标题" \
  --author "作者" \
  /path/to/book.pdf
```

目录会递归收集 `.pdf`。批量导入时不得为整批指定 `--title`、`--author` 或
`--published`，标题和作者优先来自每个 PDF 的元数据：

```bash
python3 <skill-dir>/scripts/import_pdf.py \
  --root /path/to/knowledge \
  /path/to/books/
```

只执行原件入库和文本提取，不生成来源页与编译任务：

```bash
python3 <skill-dir>/scripts/import_pdf.py \
  --root /path/to/knowledge \
  --extract-only \
  /path/to/book.pdf
```

默认按 `PyMuPDF → Poppler → pypdf` 选择后端，并把结构能力标记为
`structured`、`degraded` 或 `text_only`。`--timeout` 只约束外部 Poppler 子进程；
PyMuPDF 和 pypdf 在当前进程内提取。原件保存到
`raw/documents/pdf/<source-key>/<capture-id>/document.pdf`，派生结果保存到
`raw/derived/<source-key>/<capture-id>/extractions/`。重新提取使用
`--reextract` 创建新版本，不覆盖历史结果；加密 PDF 只识别、不解密，整份无文本层
时标记为 `no_text_layer`。PyMuPDF 的 AGPL 许可已确认可用于本项目。

PDF 引用统一使用 `p. 印刷页码（PDF p. 物理页码）`。默认全文搜索只索引 `latest.json`
指向的当前 extraction 中的 `content.md`，跳过历史提取、manifest/structure 和由它覆盖的
`chapters/`、`pages/`、`tables/`；需要搜索当前版本的这些片段时增加
`--include-fragments`。

### 使用内置 crawler 直接入库

先初始化用户指定的知识库根目录：

```bash
python3 <skill-dir>/scripts/init_wiki.py --root /path/to/knowledge --title "Knowledge"
```

下载并直接在当前进程完成入库：

```bash
python3 <skill-dir>/scripts/crawl.py crawl '<url>' \
  --wiki-root /path/to/knowledge
```

默认行为：

- 原始资料写入 `raw/`。视频优先保存平台字幕或自动字幕；没有外挂字幕时会检查内嵌字幕轨道，最后才调用 ASR 转录到 `raw/derived/`。
- ASR 默认按 `faster-whisper`、`whisper-ctranslate2`、`whisper`、`mlx_whisper` 的顺序自动查找本机工具；也可用 `--asr-executable` 指定命令。
- 生成来源页骨架、公众号发布者实体和作者实体；非微信平台生成作者/频道实体。
- 在 `.compile-queue/` 写入待编译任务。随后由 `$llm-wiki` 完成来源摘要、关键主张和引用定位。

查看并完成待编译任务：

```bash
python3 <skill-dir>/scripts/compile_queue.py --root /path/to/knowledge --next --json
python3 <skill-dir>/scripts/compile_queue.py --root /path/to/knowledge \
  --complete <queue-file>
```

也可以只运行确定性 importer：

```bash
python3 <skill-dir>/scripts/import_source.py \
  --root /path/to/knowledge \
  --bundle-root /path/to/bundles \
  --move \
  --asr-model base
```

内置 crawler 的第三方依赖位于 `scripts/crawler/requirements.txt`。运行抓取前需安装依赖，并确保 `yt-dlp`、`ffmpeg`、`ffprobe` 在 `PATH` 中。视频没有字幕时还需要至少一个 ASR 命令，例如 `faster-whisper` 或 OpenAI `whisper`。

```bash
python3 -m pip install -r <skill-dir>/scripts/crawler/requirements.txt
python3 -m pip install -U faster-whisper
```

若 Agent 运行环境的 `PATH` 很精简，脚本也会额外检查 `~/.local/bin`、`~/anaconda3/bin`、`~/miniconda3/bin`、`/opt/homebrew/bin` 和 `/usr/local/bin`。也可显式传入：

```bash
python3 <skill-dir>/scripts/crawl.py crawl '<url>' \
  --wiki-root /path/to/knowledge \
  --asr-executable ~/.local/bin/faster-whisper
```

### 在 AI 会话中调用

Query、Lint 和 Ingest 都可以直接通过自然语言调用，不需要用户自己执行 Python 脚本。Skill 会根据任务读取 `AGENTS.md`、Wiki 页面和 `raw/`，脚本只是它使用的确定性辅助工具。

例如：

```text
使用 $llm-wiki 在 /path/to/knowledge 中回答：
这个知识库目前如何理解“Agent 的记忆机制”？
请引用相关来源，并给出来源页和必要的时间戳或章节定位。
```

```text
使用 $llm-wiki 检查 /path/to/knowledge 的健康状态。
先只报告结构、链接、孤立页面、冲突和证据缺口，不要修改。
```

```text
使用 $llm-wiki 修复 /path/to/knowledge 中确定性的 lint 问题，
然后重新运行 lint，并告诉我修改了哪些页面。
```

```text
使用 $llm-wiki 把 <url> 下载到 /path/to/knowledge，
完成原始资料入库、视频转录、来源页和作者实体页生成。
```

Agent 内部可能调用 `search_wiki.py`、`lint_wiki.py` 或内置 crawler，但这些属于实现细节；用户只需要描述目标。

### Query

AI 会话调用：

```text
使用 $llm-wiki 查询：<问题>。请给出带来源的回答，
区分 Wiki 已有结论、本次推理和资料缺口。
```

Agent 会读取 `wiki/index.md`、检索相关页面、核对来源页和 `raw/`，再组织回答。

需要手动执行全文搜索时：

```bash
python3 <skill-dir>/scripts/search_wiki.py --root . --scope wiki "查询词"
python3 <skill-dir>/scripts/search_wiki.py --root . --scope raw --include-fragments "查询词"
```

查询默认只返回带来源的回答；只有用户明确要求时才归档到 `wiki/syntheses/`。

### Lint

AI 会话调用：

```text
使用 $llm-wiki 检查 /path/to/knowledge，先只报告问题。
```

```text
使用 $llm-wiki 修复确定性的结构、frontmatter 和链接问题，
修复后重跑 lint；语义冲突先列计划，不要直接改写结论。
```

Agent 会同时检查：

- frontmatter、链接、索引覆盖、孤立页面和 log 格式。
- 重复概念、矛盾、过时结论、证据缺口和薄弱交叉引用。

需要手动运行确定性检查时：

```bash
python3 <skill-dir>/scripts/lint_wiki.py --root .
python3 <skill-dir>/scripts/lint_wiki.py --root . --strict
```

## 开发与验证

运行脚本测试：

```bash
python3 -m unittest discover -s tests -v
```

验证 Skill 结构：

```bash
python3 "${CODEX_HOME:-$HOME/.codex}/skills/.system/skill-creator/scripts/quick_validate.py" .
```

Wiki 基础脚本使用 Python 标准库；PDF 结构化提取使用
`scripts/pdf/requirements.txt`，内置 crawler 使用
`scripts/crawler/requirements.txt` 中的可选依赖。建议使用 Python 3.10 或更高版本。
