# Study-Guard-AI

通过 ADB 随机检查手机屏幕并提醒你学习的 AI 工具。
An AI tool that checks your phone screen via ADB and reminds you to study.

## 准备 / Requirements

- Python 3.10+
- [Android platform-tools](https://developer.android.com/tools/releases/platform-tools)（`adb` 加入 PATH）
- 命令行可调用的离线 OCR，默认 [Umi-OCR](https://github.com/hiroi-sora/Umi-OCR)
- DeepSeek API Key
- 开启了 USB 调试或无线调试的安卓手机

## 开始 / Quick start (Windows)

```bash
git clone https://github.com/xclowdiyun/Study-Guard-AI.git
cd Study-Guard-AI
python -m venv .venv
.venv\\Scripts\\pip install -r requirements.txt
copy config.example.json config.json
```

在 `config.json` 里填写 API Key 和 OCR 路径（路径用 `/`），然后运行：

```bash
.venv\\Scripts\\python app.py
```

浏览器会打开 http://127.0.0.1:8000 。换 OCR 工具时改 `app.py` 里的 `OCR_COMMAND`。

## 手机控制 / MCP

`phone_mcp.py` 提供 `lock_screen` 和 `wake_screen`。网页聊天里可以直接让 AI 锁屏或点亮屏幕。
设了密码的手机只能点亮，不能代替你输入密码。
也可以用 `python phone_mcp.py` 作为 stdio MCP 服务器运行（多台设备时设置 `ADB_SERIAL`）。

## 隐私 / Privacy

- 截图和 OCR 结果文件识别完立即删除。
- **屏幕上识别出的文字会保存在本地 `history.json`，并发送给 DeepSeek**（每次最近 20 条），聊天记录同理。
- 检测到摸鱼时会强制关闭 `app.py` 里 `NON_STUDY_PACKAGES` 列出的应用，运行前请先看一眼。

仅供个人学习使用 / For personal study only.
