import ctypes
import json
import os
import re
import subprocess
import threading
import time
import webbrowser
from datetime import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import mss
import mss.tools
from openai import OpenAI

WORKSPACE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(WORKSPACE_DIR, "web")
HISTORY_PATH = os.path.join(WORKSPACE_DIR, "history.json")
CHAT_PATH = os.path.join(WORKSPACE_DIR, "chat.json")
SCREENSHOT_PATH = os.path.join(WORKSPACE_DIR, "screen.png")


def load_config():
    path = os.path.join(WORKSPACE_DIR, "config.json")
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


CONFIG = load_config()
DEFAULT_OCR_EXE_PATH = os.path.join(WORKSPACE_DIR, "ocr", "ocr.bat")
OCR_EXE_PATH = os.environ.get("OCR_EXE_PATH") or CONFIG.get("OCR_EXE_PATH") or DEFAULT_OCR_EXE_PATH
OCR_OUTPUT_PATH = os.path.join(WORKSPACE_DIR, "ocr_result.txt")

# OCR 命令模板（换 OCR 工具时改这里即可）
# 占位符: {exe} → OCR_EXE_PATH, {input} → 截图路径, {output} → 结果文件路径
# 本地 RapidOCR: '"{exe}" --path "{input}" --output "{output}"'
# Umi-OCR      : '"{exe}" --path "{input}" --output "{output}"'
# Tesseract    : '"{exe}" "{input}" "{output}" -l chi_sim'
OCR_COMMAND = '"{exe}" --path "{input}" --output "{output}"'

DEFAULT_NEXT_CHECK_SECONDS = 300
NO_TEXT_NEXT_CHECK_SECONDS = 300
MIN_LOOP_INTERVAL_SECONDS = 30
MAX_LOOP_INTERVAL_SECONDS = 3600
ERROR_RETRY_SECONDS = 60
AI_HISTORY_LIMIT = 20

HOST = "127.0.0.1"
PORT = 8000
BASE_URL = f"http://{HOST}:{PORT}"

MODEL_NAME = "deepseek-chat"
DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY") or CONFIG.get("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = "https://api.deepseek.com"

STATE_LOCK = threading.Lock()
APP_STATE = {
    "event_id": 0,
    "event_type": "status",
    "event_text": "系统启动完成",
    "status_line": "[00:00:00] 系统启动完成",
    "automation_running": False,
    "history_count": 0,
    # 自动化系统推送给用户的消息队列
    "sys_msg_id": 0,
    "sys_msg_text": "",
}

# 受保护的系统/终端/自身进程，防止 AI 误杀
PROTECTED_PROCESSES = {
    "system",
    "idle",
    "registry",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "services.exe",
    "lsass.exe",
    "svchost.exe",
    "winlogon.exe",
    "dwm.exe",
    "explorer.exe",
    "taskmgr.exe",
    "conhost.exe",
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "windowsterminal.exe",
    "python.exe",
    "pythonw.exe",
}

# 用于用户对话的消息历史（仅用户↔AI对话，落盘到 chat.json）
CHAT_LOCK = threading.Lock()

# ─────────────────────────────────────────────
# 系统提示词
# ─────────────────────────────────────────────

SUPERVISOR_SYSTEM_PROMPT = (
    "你是用户的电脑学习监督助手。\n"
    "你会收到电脑屏幕截图的 OCR 文字，以及当前正在运行的电脑任务/进程列表。\n"
    "请严格按以下 5 行格式输出，不要添加多余解释：\n"
    "第1行：只回答 学习 或 摸鱼\n"
    "第2行：只回答一个数字（30 到 3600），表示下一次截图检查要等多少秒（摸鱼时数字小，学习时数字大）\n"
    "第3行：KILL: 后面写需要终止的摸鱼进程名（如 KILL: cloudmusic.exe, WeChat.exe），不需要终止则写 KILL: 无\n"
    "第4行：LOCK: 后面写 是 或 否，表示是否立即锁屏\n"
    "第5行：给用户的一句简洁中文回应（不超过30字）"
)

DECISION_SYSTEM_PROMPT = (
    "你是电脑屏幕监控调度器。根据历史OCR记录判断现在有没有必要截屏检查用户在干什么。\n"
    "第一行只回答 是 或 否，后面可加一句极简理由。"
)

CHAT_SYSTEM_PROMPT = (
    "你是用户的电脑学习助手。\n"
    "你可以调用工具查看当前运行任务、终止摸鱼进程或锁屏。\n"
    "当你不知道说什么或用户要求锁屏时，调用 lock_screen 锁屏。\n"
    "每句话不超过25字。"
)


# ─────────────────────────────────────────────
# 工具函数
# ─────────────────────────────────────────────

def now_time():
    return datetime.now().strftime("%H:%M:%S")


def terminal_line(message):
    return f"[{now_time()}] {message}"


def run_command(command, capture_output=False):
    try:
        result = subprocess.run(
            command,
            capture_output=capture_output,
            shell=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        if capture_output:
            return result.stdout.strip()
    except subprocess.CalledProcessError as error:
        if capture_output:
            return (error.stderr or error.stdout or "").strip()
        print(f"Command failed: {command}\n{error}")
    except FileNotFoundError:
        print(f"Command not found: {command}")
    return None


# ─────────────────────────────────────────────
# History JSON & Chat JSON
# ─────────────────────────────────────────────

def ensure_history_file():
    if os.path.exists(HISTORY_PATH):
        return
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump([], f, ensure_ascii=False, indent=2)


def ensure_chat_file():
    if os.path.exists(CHAT_PATH):
        return
    with open(CHAT_PATH, "w", encoding="utf-8") as f:
        json.dump([], f, ensure_ascii=False, indent=2)


def load_history():
    ensure_history_file()
    try:
        with open(HISTORY_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return data
    except (OSError, json.JSONDecodeError):
        pass
    return []


def load_chat_history():
    ensure_chat_file()
    try:
        with open(CHAT_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                normalized = normalize_chat_history(data)
                if normalized != data:
                    save_chat_history(normalized)
                return normalized
    except (OSError, json.JSONDecodeError):
        pass
    return []


def save_chat_history(items):
    normalized = normalize_chat_history(items)
    with open(CHAT_PATH, "w", encoding="utf-8") as f:
        json.dump(normalized, f, ensure_ascii=False, indent=2)


def normalize_chat_record(item):
    if not isinstance(item, dict):
        return None

    message_id = item.get("id")
    if not isinstance(message_id, int):
        return None

    time_value = item.get("time") or item.get("created_at") or item.get("capture_time")
    if not isinstance(time_value, str) or not time_value.strip():
        time_value = datetime.now().strftime("%H:%M:%S")
    else:
        time_value = time_value.strip()
        if " " in time_value:
            time_value = time_value.split()[-1]

    speaker = item.get("speaker")
    if not speaker:
        role = item.get("role")
        if role == "user":
            speaker = "user"
        elif role == "system":
            speaker = "ai"
        else:
            speaker = "ai"

    text_value = item.get("text")
    if text_value is None:
        text_value = item.get("content", "")

    return {
        "id": message_id,
        "time": time_value,
        "speaker": speaker,
        "text": str(text_value),
    }


def normalize_chat_history(items):
    normalized = []
    for item in items or []:
        record = normalize_chat_record(item)
        if record is not None:
            normalized.append(record)
    normalized.sort(key=lambda x: x.get("id", 0))
    return normalized


def next_chat_id(history):
    numeric_ids = [item.get("id") for item in history if isinstance(item, dict) and isinstance(item.get("id"), int)]
    return (max(numeric_ids) + 1) if numeric_ids else 1


def append_chat_message(speaker, text):
    with CHAT_LOCK:
        history = load_chat_history()
        record = {
            "id": next_chat_id(history),
            "time": datetime.now().strftime("%H:%M:%S"),
            "speaker": speaker,
            "text": str(text),
        }
        history.append(record)
        save_chat_history(history)
        return record


def seed_chat_history():
    with CHAT_LOCK:
        history = load_chat_history()
        if history:
            return
        history.append(
            {
                "id": 1,
                "time": datetime.now().strftime("%H:%M:%S"),
                "speaker": "ai",
                "text": "电脑监督系统已就绪。我会定时截屏并检查你的运行任务。",
            }
        )
        save_chat_history(history)


def update_chat_message(message_id, text):
    with CHAT_LOCK:
        history = load_chat_history()
        changed = False
        for item in history:
            if isinstance(item, dict) and item.get("id") == message_id:
                item["text"] = str(text)
                item["time"] = item.get("time") or datetime.now().strftime("%H:%M:%S")
                changed = True
                break
        if changed:
            save_chat_history(history)
        return changed


def delete_chat_message(message_id):
    with CHAT_LOCK:
        history = load_chat_history()
        new_history = [item for item in history if not (isinstance(item, dict) and item.get("id") == message_id)]
        if len(new_history) == len(history):
            return False
        save_chat_history(new_history)
        return True


def append_history_record(text):
    history = load_history()
    numeric_ids = [item.get("id") for item in history if isinstance(item, dict) and isinstance(item.get("id"), int)]
    next_id = (max(numeric_ids) + 1) if numeric_ids else 1
    record = {
        "id": next_id,
        "capture_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "text": text,
    }
    history.append(record)
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)
    with STATE_LOCK:
        APP_STATE["history_count"] = len(history)
    return record


# ─────────────────────────────────────────────
# PC 截图、OCR 与任务管理
# ─────────────────────────────────────────────

def take_screenshot():
    """截取电脑全屏（等效 PrtSc）保存到 SCREENSHOT_PATH"""
    with mss.mss() as sct:
        monitor = sct.monitors[0]
        sct_img = sct.grab(monitor)
        mss.tools.to_png(sct_img.rgb, sct_img.size, output=SCREENSHOT_PATH)


def remove_temp_files():
    for path in (SCREENSHOT_PATH, OCR_OUTPUT_PATH):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as error:
            print(f"删除临时文件失败：{path} {error}")


def perform_ocr():
    """通用 OCR 调用：用 OCR_COMMAND 模板拼命令，优先读输出文件，兜底读 stdout"""
    if not os.path.exists(OCR_EXE_PATH):
        return ""
    if not os.path.exists(SCREENSHOT_PATH) or os.path.getsize(SCREENSHOT_PATH) == 0:
        return ""
    try:
        if os.path.exists(OCR_OUTPUT_PATH):
            os.remove(OCR_OUTPUT_PATH)
    except OSError:
        pass
    command = OCR_COMMAND.format(exe=OCR_EXE_PATH, input=SCREENSHOT_PATH, output=OCR_OUTPUT_PATH)
    ocr_console = run_command(command, capture_output=True)
    if os.path.exists(OCR_OUTPUT_PATH):
        try:
            with open(OCR_OUTPUT_PATH, "r", encoding="utf-8") as f:
                text = f.read().strip()
            if text:
                return text
        except OSError:
            pass
    return (ocr_console or "").strip()


def is_no_text_ocr_result(ocr_text):
    return not (ocr_text or "").strip()


def get_running_tasks(limit=40):
    """在终端查询当前正在运行的带窗口应用/任务"""
    ps_cmd = (
        'powershell -NoProfile -Command "'
        "Get-Process | Where-Object { $_.MainWindowTitle -ne '' } | "
        "Select-Object -First 40 ProcessName, Id, MainWindowTitle | "
        'ConvertTo-Json -Compress"'
    )
    raw = run_command(ps_cmd, capture_output=True) or ""
    lines = []
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                data = [data]
            for item in data[:limit]:
                proc = str(item.get("ProcessName", "")).strip()
                pid = item.get("Id", "")
                title = str(item.get("MainWindowTitle", "")).strip()
                if proc:
                    lines.append(f"{proc}.exe (PID:{pid}) - {title}")
        except json.JSONDecodeError:
            pass

    if not lines:
        csv_out = run_command("tasklist /FO CSV /NH", capture_output=True) or ""
        for row in csv_out.splitlines()[:limit]:
            parts = [p.strip('"') for p in row.split('","')]
            if len(parts) >= 2 and parts[0]:
                lines.append(f"{parts[0]} (PID:{parts[1]})")

    return "\n".join(lines) if lines else "未能获取运行任务列表"


def normalize_process_name(name):
    cleaned = (name or "").strip().strip('"').strip("'")
    if not cleaned:
        return ""
    if not cleaned.lower().endswith(".exe"):
        cleaned += ".exe"
    return cleaned


def kill_processes(process_names):
    """在终端终止指定进程（带系统关键进程保护）"""
    killed = []
    skipped = []
    for raw_name in process_names:
        proc = normalize_process_name(raw_name)
        if not proc:
            continue
        if proc.lower() in PROTECTED_PROCESSES:
            skipped.append(proc)
            continue
        result = run_command(f'taskkill /F /IM "{proc}"', capture_output=True)
        if result is not None and ("success" in result.lower() or "成功" in result):
            killed.append(proc)
        else:
            skipped.append(proc)
    return killed, skipped


def lock_screen():
    """锁定 Windows 屏幕"""
    ok = ctypes.windll.user32.LockWorkStation()
    if not ok:
        run_command("rundll32.exe user32.dll,LockWorkStation")
    return "已锁定电脑屏幕"


# ─────────────────────────────────────────────
# AI 调用
# ─────────────────────────────────────────────

def build_client():
    if not DEEPSEEK_API_KEY:
        return None
    return OpenAI(api_key=DEEPSEEK_API_KEY, base_url=DEEPSEEK_BASE_URL)


def call_ai_simple(system_prompt, user_content):
    """单轮 AI 调用，返回文本"""
    client = build_client()
    if client is None:
        return "请先设置有效的 DEEPSEEK_API_KEY。"
    response = client.chat.completions.create(
        model=MODEL_NAME,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        stream=False,
    )
    return (response.choices[0].message.content or "").strip() or "[空回复]"


PC_TOOL_SPECS = [
    {
        "type": "function",
        "function": {
            "name": "list_running_tasks",
            "description": "查看电脑当前正在运行的有窗口任务和进程",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "kill_process",
            "description": "在终端强制结束指定进程（如 cloudmusic.exe）",
            "parameters": {
                "type": "object",
                "properties": {
                    "process_name": {"type": "string", "description": "进程名称，如 WeChat.exe"}
                },
                "required": ["process_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lock_screen",
            "description": "立即锁定电脑屏幕",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
]


def run_pc_tool(name, arguments):
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        args = {}

    if name == "list_running_tasks":
        return get_running_tasks()
    if name == "kill_process":
        proc = str(args.get("process_name", "")).strip()
        killed, skipped = kill_processes([proc])
        if killed:
            return f"已终止进程：{', '.join(killed)}"
        return f"未能终止或受保护跳过：{', '.join(skipped) or proc}"
    if name == "lock_screen":
        return lock_screen()
    return f"未知工具：{name}"


def call_ai_chat(user_message):
    """多轮对话：system_prompt + 最近记录 + 新消息，AI 可调用 PC 工具"""
    client = build_client()
    if client is None:
        return "请先设置有效的 DEEPSEEK_API_KEY。"

    with CHAT_LOCK:
        history = load_chat_history()[-AI_HISTORY_LIMIT:]

    messages = [{"role": "system", "content": CHAT_SYSTEM_PROMPT}]
    messages.extend(
        {"role": "user" if item.get("speaker") == "user" else "assistant", "content": item["text"]}
        for item in history
        if item.get("text")
    )
    messages.append({"role": "user", "content": user_message})

    reply = ""
    for _ in range(3):
        message = client.chat.completions.create(
            model=MODEL_NAME, messages=messages, tools=PC_TOOL_SPECS, stream=False
        ).choices[0].message
        reply = (message.content or "").strip()
        if not message.tool_calls:
            break
        messages.append(message.model_dump(exclude_none=True))
        for call in message.tool_calls:
            output = run_pc_tool(call.function.name, call.function.arguments)
            update_state("status", output, terminal_line(f"工具 {call.function.name}：{output}"))
            messages.append({"role": "tool", "tool_call_id": call.id, "content": output})
            reply = output
    reply = reply or "[空回复]"

    append_chat_message("user", user_message)
    append_chat_message("ai", reply)
    return reply


# ─────────────────────────────────────────────
# 自动化决策 prompts
# ─────────────────────────────────────────────

def build_decision_prompt():
    history_json = json.dumps(load_history()[-AI_HISTORY_LIMIT:], ensure_ascii=False, indent=2)
    return (
        f"以下是电脑屏幕OCR历史记录：\n{history_json}\n\n"
        "现在要不要截屏检查用户在干什么？只回答 是 或 否，附一句极简理由。"
    )


def build_ocr_judge_prompt(ocr_text, running_tasks):
    return (
        f"以下是刚刚电脑截屏的OCR文字：\n{ocr_text or '[无文字]'}\n\n"
        f"以下是终端查到的当前运行任务：\n{running_tasks}\n\n"
        "请严格按 5 行格式判断：\n"
        "1. 学习 或 摸鱼\n"
        "2. 下次检查等待秒数（30到3600之间的整数）\n"
        "3. KILL: 需要终止的进程名（逗号分隔），不终止则写 KILL: 无\n"
        "4. LOCK: 是 或 否（是否立即锁屏）\n"
        "5. 给用户的简洁中文回应（不超过30字）"
    )


def is_yes_reply(reply):
    first = reply.strip().splitlines()[0].strip().lower() if reply.strip() else ""
    return first.startswith("是") or first.startswith("yes") or first.startswith("y")


def parse_interval_seconds(text):
    match = re.search(r"\d+", text or "")
    if not match:
        return DEFAULT_NEXT_CHECK_SECONDS
    seconds = int(match.group(0))
    return max(MIN_LOOP_INTERVAL_SECONDS, min(MAX_LOOP_INTERVAL_SECONDS, seconds))


def parse_ocr_judge(reply):
    """返回 (is_studying, next_interval_seconds, kill_targets, should_lock, message)"""
    lines = [l.strip() for l in reply.strip().splitlines() if l.strip()]
    first = lines[0] if lines else ""
    is_studying = first.startswith("学习")
    next_interval = parse_interval_seconds(lines[1] if len(lines) > 1 else "")

    kill_line = lines[2] if len(lines) > 2 else ""
    kill_targets = []
    if kill_line.upper().startswith("KILL:"):
        raw_kills = kill_line.split(":", 1)[1].strip()
        if raw_kills and raw_kills not in ("无", "none", "None", "NO", "no"):
            kill_targets = [p.strip() for p in re.split(r"[,，、\s]+", raw_kills) if p.strip()]

    lock_line = lines[3] if len(lines) > 3 else ""
    should_lock = False
    if lock_line.upper().startswith("LOCK:"):
        lock_val = lock_line.split(":", 1)[1].strip().lower()
        should_lock = lock_val.startswith("是") or lock_val.startswith("yes") or lock_val == "true"

    message = lines[4] if len(lines) > 4 else ""
    if not message:
        message = "继续保持，加油！" if is_studying else "📵 别摸鱼了，回去学习！"

    return is_studying, next_interval, kill_targets, should_lock, message


# ─────────────────────────────────────────────
# 状态管理
# ─────────────────────────────────────────────

def update_state(event_type, event_text, status_line=None):
    with STATE_LOCK:
        APP_STATE["event_id"] += 1
        APP_STATE["event_type"] = event_type
        APP_STATE["event_text"] = event_text
        APP_STATE["status_line"] = status_line or terminal_line(event_text)


def push_sys_message(text):
    """自动化系统向前端对话区推送一条消息"""
    with STATE_LOCK:
        APP_STATE["sys_msg_id"] += 1
        APP_STATE["sys_msg_text"] = text
    append_chat_message("ai", text)


def get_state_snapshot():
    with STATE_LOCK:
        snapshot = dict(APP_STATE)
        snapshot["history_count"] = len(load_history())
        snapshot["chat_count"] = len(load_chat_history())
        return snapshot


# ─────────────────────────────────────────────
# 主自动化循环
# ─────────────────────────────────────────────

def automation_loop():
    with STATE_LOCK:
        APP_STATE["automation_running"] = True

    next_interval_seconds = 0
    while True:
        if next_interval_seconds > 0:
            time.sleep(next_interval_seconds)
        next_interval_seconds = DEFAULT_NEXT_CHECK_SECONDS
        try:
            # Step 1: AI 决策要不要截屏
            decision_reply = call_ai_simple(DECISION_SYSTEM_PROMPT, build_decision_prompt())
            update_state("decision", decision_reply, terminal_line(f"决策：{decision_reply.splitlines()[0]}"))

            if not is_yes_reply(decision_reply):
                update_state("status", "暂不截屏", terminal_line("决策：暂不截屏，继续等待"))
                continue

            # Step 2: 电脑截屏 + OCR + 查询当前运行任务
            update_state("status", "截屏并读取运行任务中…", terminal_line("开始电脑截屏与OCR"))
            try:
                take_screenshot()
                ocr_text = perform_ocr()
            finally:
                remove_temp_files()

            running_tasks = get_running_tasks()

            # Step 3: 无文字且无有效信息时按空闲处理
            if is_no_text_ocr_result(ocr_text) and not running_tasks:
                next_interval_seconds = NO_TEXT_NEXT_CHECK_SECONDS
                no_text_message = f"屏幕无内容或已锁屏，{next_interval_seconds} 秒后再看"
                append_chat_message("ai", no_text_message)
                update_state("status", no_text_message, terminal_line(f"OCR无文字：{no_text_message}"))
                continue

            # Step 4: 发给 AI 判断学习/摸鱼、是否杀进程/锁屏
            if ocr_text:
                append_history_record(ocr_text)
                update_state("ocr", ocr_text, terminal_line(f"OCR：{ocr_text[:50]}"))

            judge_reply = call_ai_simple(SUPERVISOR_SYSTEM_PROMPT, build_ocr_judge_prompt(ocr_text, running_tasks))
            is_studying, next_interval_seconds, kill_targets, should_lock, user_message = parse_ocr_judge(judge_reply)
            update_state("judge", judge_reply, terminal_line(f"判断：{judge_reply.splitlines()[0]}"))

            if is_studying and not kill_targets and not should_lock:
                append_chat_message("ai", user_message)
                update_state(
                    "status",
                    f"用户在学习，{next_interval_seconds} 秒后再看",
                    terminal_line(f"判断：学习中，{next_interval_seconds} 秒后再看"),
                )
                continue

            # Step 5: 摸鱼或 AI 要求执行终端动作
            push_sys_message(f"{user_message}\n{next_interval_seconds} 秒后再看")
            update_state(
                "warn",
                user_message,
                terminal_line(f"摸鱼警告：{user_message}；{next_interval_seconds} 秒后再看"),
            )

            actions_taken = []
            if kill_targets:
                killed, skipped = kill_processes(kill_targets)
                if killed:
                    actions_taken.append(f"已终止：{', '.join(killed)}")
                if skipped:
                    actions_taken.append(f"跳过：{', '.join(skipped)}")

            if should_lock:
                time.sleep(0.5)
                lock_screen()
                actions_taken.append("已锁屏")

            if actions_taken:
                summary = "；".join(actions_taken)
                update_state("status", summary, terminal_line(summary))

        except Exception as error:
            next_interval_seconds = ERROR_RETRY_SECONDS
            update_state("status", f"异常：{error}", terminal_line(f"自动化异常：{error}"))


# ─────────────────────────────────────────────
# HTTP Handler
# ─────────────────────────────────────────────

class AppHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        if "/api/state" in (args[0] if args else ""):
            return
        super().log_message(fmt, *args)

    def _send_json(self, payload, status=200):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/history":
            self._send_json(load_history())
            return
        if self.path == "/api/chat-history":
            self._send_json(load_chat_history())
            return
        if self.path == "/api/state":
            self._send_json(get_state_snapshot())
            return
        super().do_GET()

    def do_POST(self):
        host = self.headers.get("Host", "")
        content_type = self.headers.get("Content-Type", "")
        if host not in (f"{HOST}:{PORT}", f"localhost:{PORT}") or not content_type.startswith("application/json"):
            self._send_json({"error": "Forbidden"}, status=403)
            return

        if self.path == "/api/chat":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8") if length else "{}"
                payload = json.loads(body)
            except (ValueError, json.JSONDecodeError):
                self._send_json({"error": "Invalid JSON"}, status=400)
                return

            prompt = str(payload.get("prompt", "")).strip()
            if not prompt:
                self._send_json({"error": "Prompt is empty"}, status=400)
                return

            try:
                reply = call_ai_chat(prompt)
            except Exception as error:
                self._send_json({"error": str(error)}, status=500)
                return

            self._send_json({"reply": reply})
            return

        if self.path == "/api/chat-history":
            self._send_json({"error": "Not found"}, status=404)
            return

        self._send_json({"error": "Not found"}, status=404)

    def do_PUT(self):
        self._handle_chat_history_mutation("PUT")

    def do_DELETE(self):
        self._handle_chat_history_mutation("DELETE")

    def _handle_chat_history_mutation(self, method):
        if not self.path.startswith("/api/chat-history/"):
            self._send_json({"error": "Not found"}, status=404)
            return

        try:
            message_id = int(self.path.rsplit("/", 1)[-1])
        except ValueError:
            self._send_json({"error": "Invalid message id"}, status=400)
            return

        if method == "DELETE":
            ok = delete_chat_message(message_id)
            if not ok:
                self._send_json({"error": "Message not found"}, status=404)
                return
            self._send_json({"ok": True})
            return

        if method == "PUT":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8") if length else "{}"
                payload = json.loads(body)
            except (ValueError, json.JSONDecodeError):
                self._send_json({"error": "Invalid JSON"}, status=400)
                return

            content = str(payload.get("content", "")).strip()
            if not content:
                self._send_json({"error": "Content is empty"}, status=400)
                return

            ok = update_chat_message(message_id, content)
            if not ok:
                self._send_json({"error": "Message not found"}, status=404)
                return

            self._send_json({"ok": True})
            return

        self._send_json({"error": "Not found"}, status=404)


def start_server():
    handler = partial(AppHandler, directory=WEB_DIR)
    server = ThreadingHTTPServer((HOST, PORT), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ─────────────────────────────────────────────
# 入口
# ─────────────────────────────────────────────

def main():
    ensure_history_file()
    ensure_chat_file()
    seed_chat_history()

    print(f"OCR 路径：{OCR_EXE_PATH}")
    ready = True
    if not DEEPSEEK_API_KEY:
        print("缺少 DEEPSEEK_API_KEY：请在 config.json 里填写。")
        ready = False
    if not os.path.exists(OCR_EXE_PATH):
        print("找不到 OCR 程序：请检查 config.json 里的 OCR_EXE_PATH 或 ocr/ocr.bat。")
        ready = False

    server = start_server()
    url = f"{BASE_URL}/"
    print(f"\nHTTP server 已启动：{url}")
    threading.Timer(0.4, lambda: webbrowser.open(url)).start()

    if ready:
        update_state("status", "自动化循环已启动", terminal_line("自动化循环已启动"))
        threading.Thread(target=automation_loop, daemon=True).start()
    else:
        update_state("status", "配置未就绪，自动化不可用", terminal_line("配置未就绪"))

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
