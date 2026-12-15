# Watch Later Reminder + AI 速读助手

零服务器、纯 Python 标准库（零第三方依赖），专为 **iOS + B站 App + 文章链接** 设计的待看管理与 AI 速读系统：

- **无感收藏**：B站 App 内照常一键收藏到公开 `cache` 收藏夹；知乎/博客用 iOS 系统「分享」1 秒存进 GitHub Issues。
- **AI 速读助手**：支持阅读指定链接的 **B站视频 / YouTube 视频 / 网页文章**，自动提取字幕或正文并调用 OpenAI 兼容大模型生成结构化速读报告（一句话 TL;DR、推荐星级、核心要点、精读笔记、行动建议）。
  - 支持 **本地命令行（CLI）** 即时生成 Markdown 报告。
  - 支持 **GitHub Actions 自动为新收藏生成摘要**，并在 **PWA 网页按需输入任意链接或点「✨ AI 摘要」** 生成与阅读。
- **被动提醒**：每天定时通过 **Bark** 随机推送 1 个视频 + 1 篇文章到 iPhone（若已生成 AI 摘要，推送里会附带一句话速读）。
- **主动获取**：自动部署手机端 PWA 网页（可添加到 iPhone 主屏幕），按时长筛选、随机抽签、直接阅读 AI 速读报告、点击直跳 B站 App。

---

## 快速部署

### 第 1 步：准备 Bark、B站收藏夹 ID 与大模型 API
1. 在 iPhone App Store 安装免费的 **Bark**，打开后复制推送 URL（`https://api.day.app/你的Key/`）或仅记下 **`你的Key`**（两者均自动兼容）。
2. 在 B站 iOS App 新建一个**公开**收藏夹（例如叫 `cache`），点分享复制链接，记下其中的 `fid=xxxxxx` 数字（直接填完整链接也可自动识别）作为 **`BILI_MEDIA_ID`**。
3. （启用 AI 速读）准备任意 **OpenAI 兼容接口**的 API Key，例如：
   - **DeepSeek**：`LLM_BASE_URL=https://api.deepseek.com/v1`，`LLM_MODEL=deepseek-chat`
   - **OpenAI**：`LLM_BASE_URL=https://api.openai.com/v1`，`LLM_MODEL=gpt-4o-mini`
   - **硅基流动**：`LLM_BASE_URL=https://api.siliconflow.cn/v1`，`LLM_MODEL=Qwen/Qwen2.5-72B-Instruct`
   - **OpenRouter**：`LLM_BASE_URL=https://openrouter.ai/api/v1`，`LLM_MODEL=google/gemini-2.0-flash-001`

### 第 2 步：配置 GitHub Repository Secrets
打开仓库 **Settings → Secrets and variables → Actions → New repository secret**，添加：

| Secret 名称 | 必填 | 说明 |
| --- | --- | --- |
| `BARK_KEY` | 推荐 | Bark Key 或完整推送 URL |
| `BILI_MEDIA_ID` | 推荐 | B站公开收藏夹 `fid` 或完整收藏夹链接 |
| `LLM_API_KEY` | AI 速读必填 | 大模型 API Key |
| `LLM_BASE_URL` | 可选 | OpenAI 兼容接口 Base URL（默认 `https://api.openai.com/v1`） |
| `LLM_MODEL` | 可选 | 模型名称（如 `deepseek-chat`、`gpt-4o-mini`） |
| `BILI_SESSDATA` | 可选 | B站 Cookie 中的 `SESSDATA`，配置后可抓取需要登录的 B站 AI/CC 字幕（不配置则自动回退到视频简介、分P目录与热评） |

### 第 3 步：开启 GitHub Pages 并运行
1. 打开仓库 **Settings → Pages**，在 **Build and deployment → Source** 选择 **GitHub Actions**。
2. 推送代码到 `main` 分支，或在 **Actions → Watch Later Reminder → Run workflow** 手动触发。
3. 访问 `https://<你的用户名>.github.io/watch-later-reminder/` 即可查看待看清单与 AI 速读报告，在 iPhone Safari 点底部分享 → **「添加到主屏幕」** 即可作为 App 使用。

### 第 4 步：配置 iPhone 一键存文章 & PWA 快捷操作
1. 在 GitHub 右上角头像 → **Settings → Developer settings → Personal access tokens → Fine-grained tokens** 生成一个 Token，勾选本仓库的：
   - `Issues`: **Read and write**
   - `Actions`: **Read and write**（用于在 PWA 页面点 🔄 同步、或点「✨ AI 摘要」/ 输入链接生成速读报告）
2. 在 PWA 页面右上角 ⚙️ 填入 Token（仅保存在当前浏览器本地）。
3. 在 iPhone「快捷指令」App 新建 **`存待看`**，接收 `URL` 后 POST 到 `https://api.github.com/repos/<你的用户名>/watch-later-reminder/issues`（`title` 和 `body` 均填 `快捷指令输入`）。

---

## 本地 CLI 使用 AI 速读助手

在项目根目录创建 `.env`（已被 `.gitignore` 忽略，不会提交到 Git）：

```bash
LLM_API_KEY=sk-xxxxxxxx
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat
# 可选：获取需要登录的 B站 AI 字幕
# BILI_SESSDATA=你的SESSDATA
```

直接对任意视频或文章链接生成速读报告：

```bash
# 直接在终端输出 Markdown 速读报告
python3 summarizer.py "https://www.bilibili.com/video/BV1xx411c7mD"

# 也支持 YouTube 或任意文章链接，并保存为 Markdown 文件
python3 summarizer.py "https://example.com/some-article" -o report.md

# 同时写入 PWA 的摘要库 docs/summaries.json
python3 summarizer.py "https://..." --store docs/summaries.json

# 忽略已有缓存强制重新生成
python3 summarizer.py "https://..." --store docs/summaries.json --force
```

---

## 日常使用闭环
- **快速筛选**：在待看清单直接看 AI 生成的一句话总结与推荐星级，判断值不值得花时间看原片/原文。
- **任意链接速读**：切换到 **🤖 AI 速读** 标签，粘贴任意链接即可后台生成结构化报告，或本地运行 `summarizer.py` 秒出报告。
- **看完 B站视频**：在 B站 App 里移出 `cache` 收藏夹，下次同步自动移除。
- **看完文章**：在 PWA 页面点「✅ 已读」自动关闭对应 Issue。
