# Study-Guard-AI

定时截屏并通过 OCR + AI 判断你是在学习还是摸鱼，支持 **手机端（`main` 分支 / ADB）** 与 **电脑端（`for-pc` 分支 / PC）** 两种模式。  
An AI study supervisor that periodically captures your screen, extracts text via OCR, and reminds or intervenes when you slack off — supporting both **Android via ADB (`main`)** and **Windows PC (`for-pc`)**.

---

## 两种运行逻辑 / Two Modes

### 1. 手机端逻辑（`main` 分支 · ADB 模式）
1. **设备连接**：启动时通过 `adb`（USB 或无线调试）连接安卓手机。
2. **智能调度**：AI 根据 `history.json` 中的历史 OCR 记录决定本次是否需要截屏。
3. **手机截屏 + OCR**：通过 `adb exec-out screencap -p` 截取手机屏幕，调用外部离线 OCR（如 Umi-OCR）提取文字。
4. **AI 判断与干预**：
   - 将 OCR 文字发给 DeepSeek 判断 `学习` 或 `摸鱼`，并动态决定下次检查间隔（30–3600 秒）。
   - 若判定摸鱼：推送提醒消息到网页端，执行 `adb shell am force-stop` 强杀 `NON_STUDY_PACKAGES` 列表中的娱乐应用，并调用 `phone_mcp.py` 锁屏。
5. **网页聊天控制**：支持通过 `phone_mcp.py` 调用 `lock_screen` 和 `wake_screen`。

### 2. 电脑端逻辑（`for-pc` 分支 · PC 模式）
1. **免 ADB 启动**：无需连接手机，启动后直接开启本地网页控制台与后台监控循环。
2. **智能调度**：AI 根据 `history.json` 中的历史 OCR 记录决定本次是否需要截屏。
3. **电脑截屏 + 本地 OCR + 任务采集**：
   - 使用 `mss` 截取电脑全屏（等效 `PrtSc`），保存为临时 `screen.png`。
   - 通过项目内置的 `ocr/ocr.bat`（基于 `rapidocr-onnxruntime`）提取屏幕文字，识别后立即删除临时截图与结果文件。
   - 同时在终端查询当前正在运行的有窗口任务与进程（`Get-Process` / `tasklist`）。
4. **AI 判断与终端执行**：
   - 将 **OCR 文字 + 当前运行任务列表** 一并发送给 DeepSeek。
   - AI 返回：是否学习/摸鱼、下次检查间隔（30–3600 秒）、需要终止的摸鱼进程（`KILL`）、是否锁屏（`LOCK`）以及简短提醒。
   - 若需要干预：在终端执行 `taskkill /F /IM` 终止指定摸鱼进程（内置 `PROTECTED_PROCESSES` 白名单防止误杀系统/终端/自身进程），必要时调用 `LockWorkStation` 锁定电脑屏幕。
5. **网页聊天控制**：聊天框内置 PC 工具（`list_running_tasks`、`kill_process`、`lock_screen`），可直接对话让 AI 查看任务、结束进程或锁屏。

---

## 准备 / Requirements

- Python 3.10+
- DeepSeek API Key
- **手机端（`main` 分支）**额外需要：[Android platform-tools](https://developer.android.com/tools/releases/platform-tools)（`adb` 加入 PATH）、[Umi-OCR](https://github.com/hiroi-sora/Umi-OCR)（或其它命令行 OCR）及开启调试的安卓手机
- **电脑端（`for-pc` 分支）**开箱即用：依赖与本地 RapidOCR（`rapidocr-onnxruntime`）已包含在 `requirements.txt` 与 `ocr/` 目录中

## 开始 / Quick start (Windows)

```bash
git clone https://github.com/xclowdiyun/Study-Guard-AI.git
cd Study-Guard-AI
# 如需使用电脑端，切换到 for-pc 分支：
git checkout for-pc

python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy config.example.json config.json
```

在 `config.json` 里填写 `DEEPSEEK_API_KEY`（PC 版默认自动使用 `ocr/ocr.bat`，无需额外填写 OCR 路径；换其它 OCR 工具时可配置 `OCR_EXE_PATH` 或修改 `app.py` 中的 `OCR_COMMAND`），然后运行：

```bash
.venv\Scripts\python app.py
```

浏览器会自动打开 http://127.0.0.1:8000 。

## 隐私 / Privacy

- 截图（`screen.png`）和 OCR 临时结果（`ocr_result.txt`）在每次识别完成后立即删除。
- **屏幕上识别出的文字会保存在本地 `history.json`，并发送给 DeepSeek**（每次最近 20 条），聊天记录保存在 `chat.json`。
- 手机端检测到摸鱼时会关闭 `NON_STUDY_PACKAGES` 中的应用；电脑端检测到摸鱼时仅会终止 AI 指定且不在 `PROTECTED_PROCESSES` 白名单中的进程。

仅供个人学习使用 / For personal study only.
