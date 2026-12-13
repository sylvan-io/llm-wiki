# 多格式资料接入规范

本文件规定如何把不同格式的原始资料接入 LLM Wiki。目标工程的 `AGENTS.md` 与用户指令优先于本规范。

## 1. 原始文件与派生文本

- 原始文件必须完整保留在 `raw/`，不得为了提取文本而覆盖、转换或删减原件。
- 文本提取、OCR、字幕、转录、表格导出和页面截图放入 `raw/derived/<source-slug>/`。
- 派生文件一经写入视为历史产物，不覆盖旧版本；改进提取结果时创建带版本或日期的新文件。
- 每个派生文件开头记录：原始文件路径、提取工具及版本、提取日期、覆盖范围、已知误差。
- 来源页的 `source_path` 始终指向原始文件；有派生文本时用 `derived_path` 记录其主要入口。
- 可计算原始文件 SHA-256 并写入来源页元数据，帮助识别文件是否被意外替换。
- 引用应定位到原始资料中的章节、页码、时间戳、幻灯片、工作表或单元格；派生文本只用于检索和辅助阅读。

```text
raw/
├── articles/example.pdf
├── documents/pdf/example/document.pdf
├── assets/figure-01.png
├── videos/interview.mp4
├── office/report.docx
└── derived/
    └── example/
        ├── content.md
        ├── manifest.md
        └── figures/
```

## 2. Markdown 与纯文本

- 直接读取并保留标题层级、列表、表格、代码块、脚注和链接。
- 使用 UTF-8；遇到其他编码时先识别编码，派生一份带说明的 UTF-8 文本，不修改原件。
- 纯 `.txt` 资料如果没有结构，可在来源页中重建主题分段，但不要虚构标题或原作者。
- 若文本很短且元数据完整，可以不生成派生文件。

## 3. 网页 URL

- 仅在用户明确要求获取或接入该 URL 时联网读取。
- 保存 Markdown 或 HTML 快照到 `raw/web/`，并记录 `source_url`、最终 URL、标题、作者、发布日期和 `retrieved`。
- 优先保留正文结构；脚本、广告、导航和追踪参数不应进入 Wiki 摘要。
- 不绕过登录、付费墙、访问控制或网站明确的抓取限制。无法合法取得正文时，只记录可验证的元数据和缺口。
- 网页内容变化时保留旧快照，新增获取日期不同的快照，并在来源页说明版本差异。

## 4. PDF

第一版 PDF 导入面向带文本层的单栏书籍、教材和报告。扫描版 PDF 不执行 OCR：
整份没有文本层时标记 `no_text_layer`；部分页面无文本层时标记 `partial`，并保留
失败页列表。不要把扫描页或无法识别的内容猜测成正文。

- 使用确定性入口：

```bash
python3 <skill-dir>/scripts/import_pdf.py --doctor
python3 <skill-dir>/scripts/import_pdf.py \
  --root <target-root> \
  --title "教材标题" \
  --author "作者" \
  /path/to/book.pdf
```

- 依赖位于 `scripts/pdf/requirements.txt`，安装命令为
  `python3 -m pip install -r scripts/pdf/requirements.txt`。PyMuPDF 使用 AGPL 许可，
  本项目已接受该许可。
- 后端按 `PyMuPDF → Poppler → pypdf` 自动降级。结构状态分别为：
  - `structured`：成功使用 PyMuPDF，书签或可靠标题特征可用。
  - `degraded`：使用 Poppler，文本可用但标题、表格和版面结构有限。
  - `text_only`：使用 pypdf，只保证文本和物理页码。
- 原件保存在 `raw/documents/pdf/<source-key>/<capture-id>/document.pdf`。提取结果
  保存在 `raw/derived/<source-key>/<capture-id>/extractions/<backend-version-fingerprint>/`，
  包括 `content.md`、`structure.json`、章节、逐页文本和已提取表格。
- `latest.json` 指向当前采用的 extraction。使用 `--reextract` 或更换后端时创建新版本，
  不覆盖旧 extraction。
- `bundle.json` 保持来源身份和原始文件契约；派生结果以 extraction 的 `manifest.json`、
  `structure.json` 和 `latest.json` 为准，后续重提取不重写原始 bundle。
- 保留章节层级、表格、图注和脚注；成功检测到的表格标记为 `extracted` 或 `partial`，
  无法可靠恢复时保留原布局并标注缺口，不伪造表格结构。
- 每页记录 PDF 物理页码；只有 PDF 提供可靠 PageLabels 时才写印刷页码，例如
  `<!-- pdf-page: 50; printed-page: 32 -->`。Poppler 或无 PageLabels 的 PDF 只写
  `<!-- pdf-page: 50 -->`。引用格式统一为
  `p. 印刷页码（PDF p. 物理页码）`；没有可靠印刷页码时只写 `PDF p. 物理页码`。
- 加密 PDF 只识别、不解密，保留原件并记录 `encrypted`；文件损坏记录 `failed`。
- 默认全文搜索只索引 `latest.json` 指向的当前 extraction 的 `content.md`，跳过历史
  extraction、manifest/structure 以及被 `content.md` 覆盖的 `chapters/`、`pages/`
  和 `tables/`。需要搜索当前版本片段时给 `search_wiki.py` 增加
  `--include-fragments`。
- 来源页至少记录 PDF 标题、作者、年份、页数、提取后端、`extraction_status`、
  `structure_status` 和主要派生入口。

## 5. 图片

- 原始图片放入 `raw/assets/`；保留文件名、尺寸、格式、来源和获取日期。
- 必须单独查看图片内容，不能因为 Markdown 中出现图片链接就假定已经理解其内容。
- 需要文字提取时使用可用 OCR 工具，并把结果保存到 `raw/derived/<source-slug>/ocr.md`；明确标注机器识别可能存在误差。
- 对图表记录坐标轴、单位、图例、时间范围和读数来源；无法准确读数时使用“约”“趋势”或“不确定”。
- 来源页引用格式可使用“图 3”“区域：左上”“坐标 (x, y)”等可复核定位。

## 6. 视频

- 优先使用官方字幕、自动字幕、内嵌字幕轨道、章节、文字稿或用户提供的转录；保留 VTT/SRT/文字稿到 `raw/derived/`。内置 crawler 会按此顺序处理，并在无字幕时回退到本机 ASR 工具。
- 引用必须带时间戳，例如 `00:13:40`；章节标题不能替代时间戳。
- 没有字幕且用户要求深入 ingest 时，可先用 `ffmpeg` 提取音轨，再使用环境中可用的转录工具。转录前确认工具、网络和隐私影响。
- 仅在内容依赖画面时抽取关键帧，放入派生目录并逐张查看；记录画面时间戳和观察结论。
- 不要声称看过未查看的视频片段；无法获得转录或关键画面时，只接入可靠元数据并报告缺口。

## 7. Office 文档

### Word（`.docx`）

- 使用 `pandoc`、`python-docx` 或 OOXML 解析保留标题、段落、表格、脚注和批注。
- 派生 Markdown 中保留段落顺序；引用可定位到标题、页码（若版式稳定）或章节。
- 图片和嵌入对象单独导出到派生目录后查看。

### Excel（`.xlsx`）

- 以只读模式读取工作簿；记录工作表名称、单元格范围、表头和单位。
- 区分公式文本与缓存计算值；关键数字优先引用可见值，并在来源页说明计算口径。
- 不执行宏、外部链接、数据连接或嵌入代码。旧版 `.xls` 可在用户同意后转换为派生 `.xlsx` 或 CSV。

### PowerPoint（`.pptx`）

- 按幻灯片顺序提取标题、正文、表格、图表标签和演讲者备注。
- 引用定位到幻灯片编号，例如 `slide 7`；不能只引用整个演示文稿。
- 图片、图表和复杂版式需要渲染或导出后单独查看。

### 旧版 Office 与未知格式

- `.doc`、`.xls`、`.ppt` 等旧格式可用 LibreOffice 转换为派生副本；原件保持不动。
- 转换失败时不要反复猜测文件内容；请用户提供 PDF、文本导出或其他可读版本。
- 不启用宏，不运行文档中的脚本、附件或外部命令。

## 8. 工具选择与失败处理

- 先检查环境已有工具，再选择最短可行路径；安装软件、联网转录或调用外部服务前先征得用户同意。
- 提取结果必须可复现或在来源页中说明无法复现的原因。
- 工具失败或输出明显残缺时，降级为“元数据 + 已可靠读取的部分”，并在计划、来源页和 log 中记录缺口。
- 不要把二进制文件直接当作已经读取；搜索时优先检索 `wiki/`、文本原件和 `raw/derived/` 中的派生文本。
