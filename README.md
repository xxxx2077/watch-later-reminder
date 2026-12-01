# Watch Later Reminder（待看清单 + 主动提醒）

零服务器、完全免费，专为 **iOS + B站 App + 文章链接** 设计的待看管理系统：

- **无感收藏**：B站 App 内照常一键收藏到公开 `cache` 收藏夹；知乎/博客用 iOS 系统「分享」1 秒存进 GitHub Issues。
- **被动提醒**：每天定时通过 **Bark** 随机推送 1 个视频 + 1 篇文章到 iPhone，点视频通知直接用 `bilibili://video/BV号` 唤起 B站 App 播放。
- **主动获取**：自动部署手机端 PWA 网页（可添加到 iPhone 主屏幕），地铁无聊时打开即可按时长筛选、随机抽签、点击直跳 B站 App。

---

## 快速部署（约 10 分钟）

### 第 1 步：准备 Bark 和 B站收藏夹 ID
1. 在 iPhone App Store 安装免费的 **Bark**，打开后复制推送 URL（`https://api.day.app/你的Key/`），记下 **`你的Key`**。
2. 在 B站 iOS App 新建一个**公开**收藏夹（例如叫 `cache`），点分享复制链接，其中 `fid=xxxxxx` 的数字就是 **`BILI_MEDIA_ID`**。

### 第 2 步：推送代码到 GitHub 并配置 Secrets
1. 在 GitHub 新建仓库（建议公开仓库以免费使用 GitHub Pages，如 `watch-later-reminder`）。
2. 将本项目推送到你的 GitHub 仓库：
   ```bash
   git init
   git branch -M main
   git add .
   git commit -m "init watch-later-reminder"
   git remote add origin https://github.com/<你的用户名>/watch-later-reminder.git
   git push -u origin main
   ```
3. 打开仓库 **Settings → Secrets and variables → Actions → New repository secret**，添加：
   - `BARK_KEY`：你的 Bark Key
   - `BILI_MEDIA_ID`：你的 B站公开收藏夹 ID

### 第 3 步：开启 GitHub Pages 并测试运行
1. 打开仓库 **Settings → Pages**，在 **Build and deployment → Source** 选择 **GitHub Actions**。
2. 打开仓库 **Actions → Watch Later Reminder → Run workflow**，保持 `send_notify = true` 点运行。
3. 大约 30 秒后：
   - 你的 iPhone 会收到一条 Bark 推送，点击可直接跳进 B站 App 播放视频。
   - 访问 `https://<你的用户名>.github.io/watch-later-reminder/` 即可看到手机端待看清单。
4. 在 iPhone Safari 打开上述网址，点底部分享按钮 → **「添加到主屏幕」**，就拥有了一个桌面 PWA App。

### 第 4 步：配置 iPhone 一键存文章（快捷指令）
1. 在 GitHub 右上角头像 → **Settings → Developer settings → Personal access tokens → Fine-grained tokens** 生成一个 Token，仅勾选本仓库的：
   - `Issues`: **Read and write**
   - `Actions`: **Read and write**（可选，用于在 PWA 页面点 🔄 立即同步）
2. 在 iPhone「快捷指令」App 新建一个快捷指令，命名为 **`存待看`**：
   - 打开「在共享表单中显示」，接收类型勾选 `URL`。
   - 添加动作：**「获取 URL 内容」**
     - URL：`https://api.github.com/repos/<你的用户名>/watch-later-reminder/issues`
     - 方法：`POST`
     - 头部：
       - `Authorization`: `Bearer <你的Token>`
       - `Accept`: `application/vnd.github+json`
     - 请求体（JSON）：
       - `title`: `快捷指令输入`
       - `body`: `快捷指令输入`
3. 以后在知乎、Safari、微信看到好文章，点「分享 → 存待看」，1 秒入库并自动刷新待看清单。

---

## 日常使用闭环
- **看完 B站视频**：在 B站 App 里顺手取消收藏（移出 `cache` 夹），下次同步就不会再推。
- **看完文章**：在待看清单 PWA 页面点一下「✅ 已读」（在右上角 ⚙️ 填入上面的 Token 即可一键关闭 Issue），或者直接去 GitHub Issue 点 Close。
