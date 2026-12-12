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
│   ├── search_wiki.py
│   └── lint_wiki.py
├── tests/
│   └── test_scripts.py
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
wiki/index.md
wiki/log.md
wiki/sources/
wiki/entities/
wiki/concepts/
wiki/topics/
wiki/syntheses/
```

### Ingest

```text
Use $llm-wiki to ingest raw/articles/example.md into the wiki.
```

默认先给出变更计划，确认后更新来源页、实体/概念/主题页、index 和 log。

### Query

```bash
python3 <skill-dir>/scripts/search_wiki.py --root . --scope wiki "查询词"
```

查询默认只返回带来源的回答；只有用户明确要求时才归档到 `wiki/syntheses/`。

### Lint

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

三个脚本只使用 Python 标准库。建议使用 Python 3.9 或更高版本。
