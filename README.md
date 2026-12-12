# 界面评价实验室

这个项目可以用两种方式使用：

1. **日常实验：**打开部署后的网站链接即可。被试用首页，主试用 `/wizard`。
2. **修改项目：**在新电脑上用 Codex 或 VS Code 打开 GitHub 仓库，修改后保存并推送到 GitHub；Render 会自动更新网站。

旧电脑不需要一直开机。Render 负责运行网站，GitHub 负责保存代码。

## 部署到 Render

仓库中已有 `render.yaml`，它会让 Render 用 Python 启动 FastAPI，并把 SQLite 日志保存到 1 GB 持久磁盘。此配置使用 Render 付费的 Starter 服务；Render 当前基础费用约为每月 7 美元，磁盘另计。

1. 在 GitHub 新建一个 **Private（私有）** 仓库，把本项目文件上传进去。
2. 登录 Render，选择 **New → Blueprint**，连接这个 GitHub 仓库。
3. Render 读取 `render.yaml` 后显示服务和磁盘费用；确认后开始部署。
4. 部署完成后，在 Render 服务页面复制 `onrender.com` 网站地址。
5. 被试打开网站首页；主试打开同一地址后加 `/wizard`。

代码仓库设为私有只会隐藏源文件，不会限制网站链接的访问。部署前请先设置好主试台和日志的访问保护；当前版本尚未提供登录保护。实验日志也不要上传到 GitHub，`.gitignore` 已排除本机 SQLite 日志文件。

## 在新电脑本机运行

如果要离线修改或临时本机运行，需要先安装 Python 3.11 或更新版本，然后在项目文件夹打开终端，依次运行：

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app:app --reload
```

浏览器访问 `http://127.0.0.1:8000`。此地址仅供这台电脑本机使用；若要让异地被试访问，请使用 Render 部署后的网址。关闭本机程序后，本机网址就会停止服务。

## 实验日志

本机运行时，日志保存在项目目录的 `experiment_logs.db`。Render 部署时，日志保存在 Render 持久磁盘中，可从网站的 `/api/logs.csv` 导出。不要把真实实验日志提交到代码仓库。
