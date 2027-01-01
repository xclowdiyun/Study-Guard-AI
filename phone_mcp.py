"""手机控制 MCP 工具：熄屏 / 唤醒。

app.py 直接在进程内调用；也可以单独运行 `python phone_mcp.py`，
作为 stdio MCP 服务器接给其他 MCP 客户端。
"""
import os
import subprocess

from mcp.server.fastmcp import FastMCP

ADB_PATH = os.environ.get("ADB_PATH", "adb")
ADB_SERIAL = os.environ.get("ADB_SERIAL") or None

mcp = FastMCP("study-guard-phone")


def _adb(*args):
    command = [ADB_PATH]
    if ADB_SERIAL:
        command += ["-s", ADB_SERIAL]
    result = subprocess.run(command + list(args), capture_output=True, text=True, timeout=15)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "adb 执行失败").strip())


@mcp.tool()
def lock_screen() -> str:
    """熄屏并锁定手机。屏幕本来就是黑的也不会被点亮。"""
    _adb("shell", "input", "keyevent", "223")
    return "已锁屏"


@mcp.tool()
def wake_screen() -> str:
    """点亮手机屏幕并收起锁屏界面。设了密码的手机仍需本人输入密码。"""
    _adb("shell", "input", "keyevent", "224")
    _adb("shell", "wm", "dismiss-keyguard")
    return "已唤醒屏幕（如设有密码，需本人输入）"


if __name__ == "__main__":
    mcp.run()
