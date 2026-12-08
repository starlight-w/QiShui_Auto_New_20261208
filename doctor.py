# -*- coding: utf-8 -*-
"""
环境自检。换手机、换电脑先跑这个，能提前把问题暴露出来。

用法：
    python doctor.py            # 自动选设备
    python doctor.py --serial XXX
"""

import os
import re
import sys
import time
import shutil
import argparse
import subprocess

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

OK, WARN, BAD = "✅", "⚠️", "❌"
problems = []
ADB_PATH = ""      # 自检开始时定位到的 adb，退出时用它关服务
KEEP_ADB = False   # --keep-adb：自检完不动 adb 后台服务


def say(flag, title, detail=""):
    line = f"{flag} {title}"
    if detail:
        line += f"  —— {detail}"
    print(line)
    if flag == BAD:
        problems.append(title)


def find_adb():
    for name in ("adb.exe", "adb"):
        p = os.path.join(SCRIPT_DIR, "platform-tools", name)
        if os.path.isfile(p):
            return p
    return shutil.which("adb") or ""


def run(cmd, timeout=25):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        return type("R", (), {"returncode": -1, "stdout": "", "stderr": str(e)})()


def run_bytes(cmd, timeout=40):
    """截屏是二进制，不能走 text=True，否则 PNG 会被解坏。"""
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout)
    except Exception as e:
        return type("R", (), {"returncode": -1, "stdout": b"", "stderr": str(e)})()


def main():
    global ADB_PATH, KEEP_ADB
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", default="")
    ap.add_argument("--keep-adb", action="store_true",
                    help="自检完保留 adb 后台服务（默认关掉，别让它占内存）")
    args = ap.parse_args()
    KEEP_ADB = bool(args.keep_adb)

    print("=" * 60)
    print("  汽水音乐自动看广告  环境自检")
    print("=" * 60)
    print()

    # 1. Python
    v = sys.version_info
    if (3, 9) <= (v.major, v.minor) <= (3, 12):
        say(OK, f"Python {v.major}.{v.minor}.{v.micro}")
    elif (v.major, v.minor) >= (3, 13):
        say(WARN, f"Python {v.major}.{v.minor}", "rapidocr/onnxruntime 在 3.13+ 装不上，建议用 3.10~3.12")
    else:
        say(BAD, f"Python {v.major}.{v.minor}", "太旧了，需要 3.9 以上")

    # 2. 依赖
    for mod, name in (("cv2", "opencv-python"), ("numpy", "numpy"),
                      ("rapidocr_onnxruntime", "rapidocr-onnxruntime")):
        try:
            __import__(mod)
            say(OK, f"依赖 {name}")
        except Exception as e:
            say(BAD, f"依赖 {name}", f"没装上（{type(e).__name__}）")

    # 3. adb
    adb = find_adb()
    ADB_PATH = adb
    if not adb:
        say(BAD, "adb", "没找到，运行 安装.bat 或把 platform-tools 放进项目目录")
        print()
        print("先把上面几个 ❌ 解决掉再往下看。")
        return 1
    say(OK, "adb", adb)

    # 4. 设备
    devices = []
    r = run([adb, "devices"])
    for line in (r.stdout or "").splitlines()[1:]:
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        p = line.split()
        if len(p) >= 2:
            devices.append((p[0], p[1]))

    if not devices:
        say(BAD, "手机连接", "没检测到设备。检查数据线/授权/USB调试")
        return 1

    for serial, state in devices:
        if state == "device":
            say(OK, f"设备 {serial}", "已授权")
        elif state == "unauthorized":
            say(BAD, f"设备 {serial}", "未授权，手机上点「允许 USB 调试」")
        else:
            say(BAD, f"设备 {serial}", f"状态 {state}")

    serial = args.serial or next((s for s, st in devices if st == "device"), "")
    if not serial:
        return 1

    def sh(*cmd):
        return run([adb, "-s", serial] + list(cmd))

    # 5. 设备信息
    model = (sh("shell", "getprop", "ro.product.model").stdout or "").strip()
    brand = (sh("shell", "getprop", "ro.product.brand").stdout or "").strip()
    andro = (sh("shell", "getprop", "ro.build.version.release").stdout or "").strip()
    sdk = (sh("shell", "getprop", "ro.build.version.sdk").stdout or "").strip()
    say(OK, "机型", f"{brand} {model}  Android {andro} (API {sdk})")

    if brand.lower() in ("xiaomi", "redmi", "poco", "oppo", "realme", "oneplus", "vivo", "iqoo"):
        # 与其让用户到处翻「允许模拟点击」开关，不如直接试一次，
        # 从 logcat 里看这次触摸注入到底有没有被系统拦下来。
        run([adb, "-s", serial, "logcat", "-c"])
        run([adb, "-s", serial, "shell", "input", "tap", "2", "2"])
        time.sleep(1.2)
        lg = run([adb, "-s", serial, "logcat", "-d", "-t", "400"]).stdout or ""
        if "Permission Denial" in lg or "INJECT_EVENTS" in lg:
            say(BAD, "触摸注入", "被系统拦了：去开发者选项开「USB 调试(安全设置)」")
        elif "injectInputEvent" in lg:
            say(OK, "触摸注入", "正常，模拟点击没被系统拦")
        else:
            say(WARN, "触摸注入", "没抓到日志，无法确认；能点就没问题")

    size = (sh("shell", "wm", "size").stdout or "").strip()
    say(OK, "分辨率", size.replace("\n", " "))

    dens = (sh("shell", "wm", "density").stdout or "").strip()
    say(OK, "像素密度", dens.replace("\n", " "))

    # 6. 亮屏
    power = (sh("shell", "dumpsys", "power").stdout or "")
    awake = "mWakefulness=Awake" in power
    say(OK if awake else WARN, "屏幕状态", "亮屏" if awake else "熄屏（脚本会自动唤醒）")

    # 6.1 锁屏：设了密码的话 adb 解不开，只能靠常亮避免
    win = (sh("shell", "dumpsys", "window").stdout or "")
    locked = ("isKeyguardShowing=true" in win) or ("mDreamingLockscreen=true" in win)
    if locked and "mKeyguardOccluded=true" in win:
        say(OK, "锁屏", "锁着，但当前画面盖在锁屏上面，能直接点")
    elif locked:
        say(WARN, "锁屏", "正停在锁屏；上滑只能过“滑动解锁”，设了密码/图案要你手动解一次")
    else:
        say(OK, "锁屏", "未锁定")

    # 6.2 插电保持唤醒（脚本开跑会临时打开，退出还原）
    stay = (sh("shell", "settings", "get", "global", "stay_on_while_plugged_in").stdout or "").strip()
    if stay.isdigit():
        say(OK, "插电保持唤醒", f"{stay}（0 = 关；脚本会临时打开 USB 位，退出还原）")
    else:
        say(WARN, "插电保持唤醒", "读不到，脚本会跳过这项，长跑可能中途熄屏")

    # 6.5 勿扰（脚本开跑会打开，避免通知横幅挡住广告按钮，退出还原）
    zen = (sh("shell", "settings", "get", "global", "zen_mode").stdout or "").strip()
    if zen.isdigit():
        say(OK, "勿扰模式", f"zen_mode={zen}（0 = 关；脚本会临时打开完全静音，退出还原）")
    else:
        say(WARN, "勿扰模式", "读不到，脚本会跳过这项，通知可能弹出来挡住按钮")

    # 6.6 媒体音量（脚本开跑会把它压到 0 静音，退出还原）
    vol = ""
    for args_v in (("cmd", "media_session", "volume", "--stream", "3", "--get"),
                   ("media", "volume", "--stream", "3", "--get")):
        vol = (sh("shell", *args_v).stdout or "")
        if "volume is" in vol:
            break
    m = re.search(r"volume is (\d+) in range \[(\d+)\.\.(\d+)\]", vol)
    if m:
        cur, top = int(m.group(1)), int(m.group(3))
        if cur == 0:
            say(OK, "媒体音量", f"{cur} / {top}（已静音）")
        else:
            say(OK, "媒体音量", f"{cur} / {top}（开跑时会静音，退出还原）")
    else:
        say(WARN, "媒体音量", "读不到，不影响点击，静音功能会自动跳过")

    # 7. 截图
    r = run_bytes([adb, "-s", serial, "exec-out", "screencap", "-p"])
    if r.returncode != 0 or not r.stdout:
        say(BAD, "截图", "adb screencap 失败")
        return 1
    import numpy as np
    import cv2
    img = cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        say(BAD, "截图", "截到了但解不开 PNG")
        return 1
    h, w = img.shape[:2]
    say(OK, "截图", f"{w}x{h}  平均亮度 {img.mean():.1f}")
    if w > h:
        say(WARN, "画面方向", "当前是横屏，脚本需要竖屏")

    # 8. OCR
    try:
        from rapidocr_onnxruntime import RapidOCR
        ocr = RapidOCR()
        scale = 900 / float(w) if w > 900 else 1.0
        im = cv2.resize(img, (int(w * scale), int(h * scale))) if scale < 1 else img
        res, _ = ocr(im)
        n = len(res or [])
        say(OK, "OCR", f"识别到 {n} 段文字")
        for row in (res or [])[:6]:
            print(f"     · {row[1]}")
        if n == 0:
            say(WARN, "OCR 结果", "一个字都没认出来，可能画面没有文字或截图是黑的")
    except Exception as e:
        say(BAD, "OCR", f"{type(e).__name__}: {e}")

    # 9. 写权限
    test_dir = os.path.join(SCRIPT_DIR, "debug_clicks")
    try:
        os.makedirs(test_dir, exist_ok=True)
        p = os.path.join(test_dir, "_write_test.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(p)
        say(OK, "目录可写", test_dir)
    except Exception as e:
        say(BAD, "目录可写", f"{test_dir} 写不进去：{e}")

    print()
    print("-" * 60)
    if problems:
        print(f"发现 {len(problems)} 个问题：")
        for i, p in enumerate(problems, 1):
            print(f"  {i}. {p}")
        print()
        print("解决后再跑一次：python doctor.py")
        return 1
    print("全部通过，可以双击 启动.bat 开跑了。")
    return 0


def adb_kill_server():
    """自检会把 adb 后台服务拉起来，这里收个尾，别让 adb.exe 一直占内存。"""
    if not ADB_PATH or KEEP_ADB:
        return
    try:
        subprocess.run([ADB_PATH, "kill-server"], capture_output=True, timeout=15)
    except Exception:
        pass


if __name__ == "__main__":
    try:
        _code = main()
    finally:
        adb_kill_server()
    sys.exit(_code)