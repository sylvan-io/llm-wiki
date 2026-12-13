# Integrated Crawler

微信公众号文章、抖音、视频号和 YouTube 抓取代码已作为 LLM Wiki Skill 的内部模块维护，不再依赖外部 crawler 命令或源码路径。

## 安装依赖

```bash
python3 -m pip install -r scripts/crawler/requirements.txt
```

还需要系统安装 Google Chrome、`yt-dlp`、`ffmpeg` 和 `ffprobe`。YouTube/抖音下载会尝试保存官方字幕和自动字幕；没有可用字幕时，importer 会检查内嵌字幕轨道，再自动查找 `faster-whisper`、`whisper-ctranslate2`、`whisper` 或 `mlx_whisper`。可用 `--asr-executable <path>` 显式指定 ASR 命令。

## 运行

从 Skill 根目录执行：

```bash
python3 -m scripts.crawler crawl '<url>' --wiki-root /path/to/knowledge
python3 -m scripts.crawler crawl --account '<公众号URL>' --wiki-root /path/to/knowledge
python3 -m scripts.crawler sync douyin --wiki-root /path/to/knowledge
```

也可以使用包装入口：

```bash
python3 scripts/crawl.py crawl '<url>' --wiki-root /path/to/knowledge
```

初始化本地配置：

```bash
cp scripts/crawler/config.example.toml scripts/crawler/config.toml
cp scripts/crawler/douyin.example.yml scripts/crawler/douyin.yml
```

未显式传入 `--config` 时，会依次查找当前目录和 `scripts/crawler/` 下的 `config.toml`。抖音主页配置可通过 `--profiles` 指定。
