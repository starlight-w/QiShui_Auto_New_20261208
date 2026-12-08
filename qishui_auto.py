# -*- coding: utf-8 -*-
"""
汽水音乐自动看广告脚本（OCR 版）
基于 sw78159/qishui-auto 二次开发，做了跨机型适配与稳定性加固。

思路：adb 截图 -> RapidOCR 认字 -> 按坐标点 -> 用下一帧文字判断“点了到底有没有反应”。
"""

import os
import re
import sys
import json
import time
import signal
import atexit
import random
import shutil
import argparse
import subprocess
from datetime import datetime

import cv2
import numpy as np

from rapidocr_onnxruntime import RapidOCR

# Windows 控制台不是 UTF-8 时，避免 emoji 直接把脚本打崩
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ================== 配置区 ==================
# 目标文字（按优先级：先点靠前的）
TARGETS = ["领取奖励", "继续观看", "继续互动", "领取成功"]

# OCR 置信度下限
OCR_SCORE = 0.5
# 允许轻微识别误差（去空格后做包含/近似匹配）
FUZZY = True
# 每轮截图间隔（秒）
POLL_INTERVAL = 1.2
# 普通目标点完后的冷却（秒）
CLICK_COOLDOWN = 2.0
# 未命中时是否随机上滑（默认关，避免误滑干扰排查）
ENABLE_RANDOM_SWIPE = False
SWIPE_PROB = 0.12

# 各目标允许点击的区域（相对屏幕宽高 0~1），换机型时主要靠这个自适应
TARGET_ROI = {
    "领取奖励": {"x": (0.20, 0.80), "y": (0.28, 0.88)},
    "继续观看": {"x": (0.20, 0.80), "y": (0.28, 0.88)},
    "继续互动": {"x": (0.15, 0.85), "y": (0.28, 0.90)},
    "领取成功": {"x": (0.00, 1.00), "y": (0.01, 0.97)},
}
CENTER_TARGETS = {"领取奖励", "继续观看", "继续互动"}

# 含这些标点的识别结果基本是整句文案，不是按钮
PUNCT_BAN = ["，", ",", "。", "！", "!", "？", "?", "：", ":", "；", ";", "、", "…"]
# 含这些词的是标题/说明文案，点了不会有反应
WORD_BAN = ["完成", "福利", "条件", "要求", "说明", "提示", "规则", "任务", "活动", "倒计时"]

# 关闭符号（广告播完右上角那颗 ×）
CLOSE_TOKENS = {"×", "✕", "✖", "✗", "╳", "X", "x"}
# 关闭符号的兜底搜索区域（找不到「领取成功」时用）
CLOSE_ROI = {"x": (0.55, 1.00), "y": (0.00, 0.18)}

# 点「领取成功」胶囊末端那颗 × 时，从文字右边界往右挪多少（占屏宽比例）。
# 第一个实测能点中的是 2%，后面的当候选，前一个没反应就往后换。
CLOSE_OFFSETS = [0.020, 0.035, 0.050, 0.008, 0.065, 0.090]
CLOSE_OFFSET_IDX = 0

# OCR 前把截图缩到这个宽度（兼顾速度与 2K/4K 屏的小字识别率）
OCR_MAX_WIDTH = 900
# OCR 宽度下限，太小的截图不放大
OCR_MIN_WIDTH = 540

# 每次点击保存带标记的调试图，方便排查误点
SAVE_CLICK_DEBUG = True
# 调试图最多保留多少张
DEBUG_KEEP = 20
# 日志文件大小上限（MB），超过自动改名轮转
LOG_MAX_MB = 2

# 开跑时把广告静音（看完自动还原原来的音量）
MUTE_ADS = True
# 媒体音量流（STREAM_MUSIC）
STREAM_MUSIC = 3

# 熄屏判定：整张图平均亮度低于这个值就当黑屏
DARK_MEAN = 6.0
# 同一落点连续点几次画面不动，就在本页把它彻底拉黑
DEAD_LIMIT = 2
# 整个运行过程最多按几次返回（这个 App 里连按返回会堆出「坚持退出」弹窗）
BACK_LIMIT_TOTAL = 5
# 两次返回之间的最小间隔（秒）
BACK_INTERVAL = 180
# 多久没有命中任何目标才考虑按返回（轮数）
IDLE_ROUNDS_BEFORE_BACK = 60
# ===========================================

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEBUG_DIR = os.path.join(SCRIPT_DIR, "debug_clicks")
LOG_PATH = os.path.join(SCRIPT_DIR, "qishui_auto.log")
# 开跑前的音量记在这里。脚本被强杀（关窗口、任务管理器、断电）时 finally 跑不到，
# 下次启动靠这个文件把音量补还原，不会让手机一直静着。
VOL_STATE_PATH = os.path.join(SCRIPT_DIR, ".volume_state.json")


# ---------------- 基础设施 ----------------

def find_adb():
    """优先用项目自带的 platform-tools，其次找系统 PATH 里的 adb。"""
    for name in ("adb.exe", "adb"):
        p = os.path.join(SCRIPT_DIR, "platform-tools", name)
        if os.path.isfile(p):
            return p
    return shutil.which("adb") or ""


ADB = find_adb()
SERIAL = ""          # 多设备时用 --serial 指定
DRY_RUN = False      # 只认字不点击，换手机调试用
ocr_engine = None
click_seq = 0
dark_hits = 0    # 连续暗帧计数，用来区分“真熄屏”和“偶尔一帧黑”


def log(msg=""):
    """同时打到控制台和日志文件，挂机出问题能回溯。"""
    try:
        print(msg)
    except Exception:
        print(str(msg).encode("utf-8", "replace").decode("utf-8", "replace"))
    if not LOG_PATH:
        return
    try:
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > LOG_MAX_MB * 1024 * 1024:
            old = LOG_PATH + ".1"
            if os.path.exists(old):
                os.remove(old)
            os.replace(LOG_PATH, old)
        with open(LOG_PATH, "a", encoding="utf-8", errors="replace") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
    except OSError:
        pass


def adb(args, text=False):
    """统一的 adb 调用入口：自动带 -s 序列号。"""
    cmd = [ADB] + (["-s", SERIAL] if SERIAL else []) + args
    try:
        return subprocess.run(cmd, capture_output=True, text=text, timeout=30)
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        log(f"⚠️ adb 调用失败: {e}")
        return None


def list_devices():
    """返回 [(序列号, 状态), ...]"""
    if not ADB:
        return []
    try:
        out = subprocess.run([ADB, "devices"], capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return []
    devs = []
    for line in out.splitlines()[1:]:
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            devs.append((parts[0], parts[1]))
    return devs


def pick_device(preferred=""):
    """选一台可用的设备；把问题说清楚，而不是让用户对着「截图失败」发呆。"""
    global SERIAL
    if not ADB:
        log("❌ 找不到 adb。")
        log("   解决：把 platform-tools 文件夹放到脚本同级目录，或运行 安装.bat 自动下载。")
        return False

    devs = list_devices()
    if not devs:
        log("❌ 没检测到手机。请检查：数据线是否支持传输、手机上「USB 调试」是否打开。")
        log("   注意：ColorOS/HyperOS 新系统上没有「允许模拟点击」这个开关，不用找。")
        log("   手机连上后一般要新解锁一次屏幕，adb 才能正常工作。")
        return False

    ok = [d for d in devs if d[1] == "device"]
    unauth = [d for d in devs if d[1] == "unauthorized"]
    offline = [d for d in devs if d[1] == "offline"]

    if preferred:
        hit = [d for d in devs if d[0] == preferred]
        if not hit:
            log(f"❌ 指定的设备 {preferred} 不在列表里：{devs}")
            return False
        if hit[0][1] != "device":
            log(f"❌ 设备 {preferred} 状态是 {hit[0][1]}，不是 device。")
            return False
        SERIAL = preferred
        log(f"✅ 使用设备 {SERIAL}")
        return True

    if not ok:
        if unauth:
            log(f"⚠️ 设备 {unauth[0][0]} 还没授权。请在手机屏幕上点「允许 USB 调试」。")
            log("   如果没弹窗：拔掉数据线重插，或在开发者选项里点「撤销 USB 调试授权」再试。")
        elif offline:
            log(f"⚠️ 设备 {offline[0][0]} 处于 offline。试着 adb kill-server 后重连。")
        return False

    if len(ok) > 1:
        log(f"⚠️ 检测到 {len(ok)} 台可用设备，默认用第一台 {ok[0][0]}")
        log("   想指定某台：python qishui_auto.py --serial 设备序列号")
    SERIAL = ok[0][0]
    log(f"✅ 使用设备 {SERIAL}")
    return True


def get_ocr():
    global ocr_engine
    if ocr_engine is None:
        log("⏳ 加载 OCR 模型...")
        ocr_engine = RapidOCR()
        log("✅ OCR 就绪")
    return ocr_engine


def _decode_png(data):
    """字节流转图；不是有效 PNG 就返回 None。"""
    if not data:
        return None
    try:
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return None
    if img is None or img.size == 0:
        return None
    return img


def screenshot():
    """
    截屏。

    主流机型走 exec-out 直接拿流；少数老设备/定制 ROM 不支持 exec-out，
    就退回“先存到手机再取回”的老办法，不然会一直报截图失败。
    """
    r = adb(["exec-out", "screencap", "-p"])
    if r is not None and r.returncode == 0:
        img = _decode_png(r.stdout)
        if img is not None:
            return img

    tmp = "/sdcard/.qishui_shot.png"
    adb(["shell", "screencap", "-p", tmp])
    r2 = adb(["exec-out", "cat", tmp])
    img = _decode_png(r2.stdout) if r2 is not None else None
    adb(["shell", "rm", "-f", tmp])
    return img


def tap(x, y):
    if DRY_RUN:
        log(f"    [dry-run] 本该点击 ({int(x)}, {int(y)})")
        return
    x, y = int(x), int(y)
    r = adb(["shell", "input", "tap", str(x), str(y)])
    # 个别 ROM 不认 input tap，得写成 input touchscreen tap
    if r is None or r.returncode != 0:
        adb(["shell", "input", "touchscreen", "tap", str(x), str(y)])


def key_back():
    adb(["shell", "input", "keyevent", "4"])


def imwrite_cn(path, img):
    """cv2.imwrite 遇到中文路径会静默失败，绕开它。"""
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        return False
    try:
        with open(path, "wb") as f:
            f.write(buf.tobytes())
        return True
    except OSError:
        return False


# ---------------- 广告静音 ----------------
# 页面左上角那颗喇叭是广告自己的控件，位置随广告素材变，是图形不是文字，
# OCR 认不出来，只能靠模板匹配，换一条广告就失效。
# 所以这里不去点它，直接把系统的媒体音量压到 0：对所有广告都有效，
# 而且不影响铃声、通知音，跑完再还原成你原来的音量。

def volume_get():
    """读媒体音量，返回 (当前值, 上限)；读不到返回 None。"""
    for args in (
        ["shell", "cmd", "media_session", "volume", "--stream", str(STREAM_MUSIC), "--get"],
        ["shell", "media", "volume", "--stream", str(STREAM_MUSIC), "--get"],
    ):
        r = adb(args)
        if not r or not r.stdout:
            continue
        text = r.stdout.decode("utf-8", "replace") if isinstance(r.stdout, bytes) else r.stdout
        m = re.search(r"volume is (\d+) in range \[(\d+)\.\.(\d+)\]", text)
        if m:
            return int(m.group(1)), int(m.group(3))
    return None


def volume_set(value):
    """直接设绝对值。有的系统（比如 ColorOS 15）会忽略这个，返回 False 就让调用方改用按键。"""
    for args in (
        ["shell", "cmd", "media_session", "volume", "--stream", str(STREAM_MUSIC), "--set", str(value)],
        ["shell", "media", "volume", "--stream", str(STREAM_MUSIC), "--set", str(value)],
    ):
        adb(args)
        got = volume_get()
        if got and got[0] == value:
            return True
    return False


def volume_state_save(state):
    """把开跑前的音量落到文件，给“被强杀”这种情况留条后路。"""
    if not state:
        return
    try:
        with open(VOL_STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except OSError:
        pass


def volume_state_load():
    try:
        with open(VOL_STATE_PATH, "r", encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict) and "level" in st:
            return st
    except (OSError, ValueError):
        pass
    return None


def volume_state_clear():
    try:
        if os.path.exists(VOL_STATE_PATH):
            os.remove(VOL_STATE_PATH)
    except OSError:
        pass


def recover_volume():
    """
    启动时先补上次没还原的音量。

    脚本被关窗口、任务管理器结束、断电时 finally 跑不到，
    手机就会一直静着。有残留状态就说明上次没收拾干净，这里补上。
    """
    st = volume_state_load()
    if not st:
        return
    got = volume_get()
    if got is None:
        volume_state_clear()
        return
    log(f"🔊 发现上次没还原的音量记录（原音量 {st.get('level')}，当前 {got[0]}），先补还原")
    unmute_ads(st)


def mute_ads():
    """
    静音，返回 {"level": 原音量, "flag": 是否靠静音标志静的音}（供还原用）。

    有的机型按 164 是把档位打到 0，有的是置一个静音标志、档位不变，
    两种都要记下来，不然后面还原不干净。
    """
    got = volume_get()
    if got is None:
        log("🔇 这个机型读不到媒体音量，跳过静音（不影响点击）")
        return None
    cur = got[0]
    if cur == 0:
        log("🔇 媒体音量本来就是 0，不用动")
        return {"level": 0, "flag": False}

    if volume_set(0):
        log(f"🔇 已静音：媒体音量 {cur} -> 0")
        state = {"level": cur, "flag": False}
        volume_state_save(state)
        return state

    # 系统不接受直接设值，改用按键：164 是静音键，25 是减音量
    log(f"🔇 静音（按键方式）：原音量 {cur}")
    volume_state_save({"level": cur, "flag": False})
    adb(["shell", "input", "keyevent", "164"])
    time.sleep(0.5)
    got = volume_get()
    if got and got[0] == cur:
        # 档位没动，说明是置了静音标志
        log(f"🔇 已静音（静音标志方式），档位仍是 {cur}")
        state = {"level": cur, "flag": True}
        volume_state_save(state)
        return state

    for _ in range(24):
        got = volume_get()
        if got and got[0] == 0:
            break
        adb(["shell", "input", "keyevent", "25"])
        time.sleep(0.35)
    got = volume_get()
    log(f"🔇 当前媒体音量 {got[0] if got else '?'}")
    return {"level": cur, "flag": False}


def unmute_ads(state):
    """
    把音量还原成开跑前的值。

    按键有延迟，回读可能拿到上一档的值，所以两个方向都收敛，
    并且每次按键后等它稳定再读，不然会一路冲过头。
    """
    if not state:
        return
    saved = state["level"]

    if state.get("flag"):
        adb(["shell", "input", "keyevent", "164"])
        time.sleep(0.4)

    got = volume_get()
    if got is None or got[0] == saved:
        if state.get("flag"):
            log(f"🔊 已解除静音（音量 {saved}）")
        volume_state_clear()
        return
    if volume_set(saved):
        log(f"🔊 音量已还原到 {saved}")
        volume_state_clear()
        return

    best = got[0]
    for _ in range(40):
        got = volume_get()
        if not got:
            break
        cur = got[0]
        if abs(cur - saved) < abs(best - saved):
            best = cur
        if cur == saved:
            break
        key = "24" if cur < saved else "25"
        adb(["shell", "input", "keyevent", key])
        time.sleep(0.35)
    log(f"🔊 音量已还原（当前 {best}，原本 {saved}）")
    volume_state_clear()


def install_volume_guard(state):
    """
    给关闭窗口、任务管理器结束这类“不走 finally”的退出方式兜底。

    Ctrl+C 走的是 finally，这里补的是 SIGTERM / SIGBREAK / atexit，
    加上磁盘上的状态文件，三重保险。
    """
    done = {"v": False}

    def restore(*_):
        if done["v"]:
            return
        done["v"] = True
        try:
            unmute_ads(state)
        except Exception:
            pass

    atexit.register(restore)
    for name in ("SIGTERM", "SIGBREAK", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, lambda s, f: (restore(), sys.exit(0)))
        except (ValueError, OSError, RuntimeError):
            pass
    return restore


# ---------------- 文字匹配 ----------------

def normalize_text(s):
    if not s:
        return ""
    s = s.strip().replace(" ", "").replace("\u3000", "")
    # 去掉 OCR 常见尾巴符号（如「领取成功×」）
    s = re.sub(r"[×✕✖✗╳xX·•\|丨\[\]【】()（）\d:：]+$", "", s)
    s = re.sub(r"^[×✕✖✗╳·•\|丨]+", "", s)
    # 常见 OCR 混淆字
    s = s.replace("领収", "领取").replace("领职", "领取").replace("领敢", "领取")
    s = s.replace("奨", "奖").replace("奬", "奖").replace("勵", "励")
    return s


def text_match(recognized, target):
    a = normalize_text(recognized)
    b = normalize_text(target)
    if not a:
        return False
    # 倒计时、解锁提示之类的文案
    if any(k in a for k in ["秒", "解锁", "后可领取", "第"]):
        return False
    # 按钮都是很短的标签：明显比目标长的一律当标题
    # 例：「完成互动，领取奖励福利」含「领取奖励」，但它是提示语，点了没用
    if len(a) > len(b) + 2:
        return False
    if any(k in a for k in PUNCT_BAN):
        return False
    if any(k in a for k in WORD_BAN):
        return False
    if a == b or b in a:
        return True
    if not FUZZY:
        return False
    return sum(1 for ch in b if ch in a) >= len(b)


def box_center(box):
    pts = np.array(box, dtype=np.float32)
    return float(pts[:, 0].mean()), float(pts[:, 1].mean())


def in_roi(cx, cy, sw, sh, target):
    roi = TARGET_ROI.get(target, {"x": (0.0, 1.0), "y": (0.0, 1.0)})
    return (
        roi["x"][0] * sw <= cx <= roi["x"][1] * sw
        and roi["y"][0] * sh <= cy <= roi["y"][1] * sh
    )


def pos_pct(cx, cy, sw, sh):
    return cx / sw * 100.0, cy / sh * 100.0


def run_ocr(screen):
    """返回 [(text, score, cx, cy, (x0, y0, x1, y1)), ...]，坐标已还原到原图像素。"""
    h, w = screen.shape[:2]
    target_w = max(OCR_MIN_WIDTH, min(OCR_MAX_WIDTH, w))
    scale = target_w / float(w)
    img = screen if abs(scale - 1.0) < 1e-3 else cv2.resize(
        screen, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA
    )

    result, _ = get_ocr()(img)
    if not result:
        return []

    inv = 1.0 / scale
    items = []
    for row in result:
        if not row or len(row) < 3:
            continue
        box, text, score = row[0], row[1], float(row[2])
        if score < OCR_SCORE:
            continue
        cx, cy = box_center(box)
        pts = np.array(box, dtype=np.float32) * inv
        items.append((
            str(text),
            score,
            cx * inv,
            cy * inv,
            (float(pts[:, 0].min()), float(pts[:, 1].min()),
             float(pts[:, 0].max()), float(pts[:, 1].max())),
        ))
    return items


# ---------------- 调试截图 ----------------

def save_click_debug(screen, x, y, target, text, score, seq, ts):
    if not SAVE_CLICK_DEBUG:
        return None
    os.makedirs(DEBUG_DIR, exist_ok=True)
    vis = screen.copy()
    cv2.drawMarker(vis, (int(x), int(y)), (0, 0, 255),
                   markerType=cv2.MARKER_CROSS, markerSize=60, thickness=3)
    cv2.circle(vis, (int(x), int(y)), 28, (0, 0, 255), 3)
    cv2.circle(vis, (int(x), int(y)), 6, (0, 255, 255), -1)

    sh, sw = screen.shape[:2]
    roi = TARGET_ROI.get(target, {"x": (0.0, 1.0), "y": (0.0, 1.0)})
    cv2.rectangle(
        vis,
        (int(roi["x"][0] * sw), int(roi["y"][0] * sh)),
        (int(roi["x"][1] * sw), int(roi["y"][1] * sh)),
        (0, 255, 0), 2,
    )
    # cv2 自带字体不支持中文，这里只画 ASCII，中文留在日志里
    label = f"#{seq} {score:.3f} ({int(x)},{int(y)})"
    cv2.rectangle(vis, (0, 0), (min(sw, 26 + 15 * len(label)), 48), (0, 0, 0), -1)
    cv2.putText(vis, label, (10, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)

    safe = re.sub(r"[^\w\u4e00-\u9fff]+", "_", target)
    path = os.path.join(DEBUG_DIR, f"{ts}_{seq:04d}_{safe}_{int(x)}_{int(y)}.png")
    return path if imwrite_cn(path, vis) else None


def log_click(screen, target, text, score, x, y, candidates):
    global click_seq
    click_seq += 1
    sh, sw = screen.shape[:2]
    px, py = pos_pct(x, y, sw, sh)
    roi = TARGET_ROI.get(target, {"x": (0.0, 1.0), "y": (0.0, 1.0)})
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    log("")
    log("=" * 58)
    log(f"  >>> 点击 #{click_seq}  [{datetime.now():%H:%M:%S}]  <<<")
    log("=" * 58)
    log(f"  目标关键字 : 「{target}」")
    log(f"  OCR 原文   : 「{text}」")
    log(f"  归一化文本 : 「{normalize_text(text)}」")
    log(f"  置信度     : {score:.3f}  (阈值>={OCR_SCORE})")
    log(f"  点击坐标   : ({x}, {y})   屏幕={sw}x{sh}")
    log(f"  相对位置   : 水平 {px:.1f}%  垂直 {py:.1f}%")
    log(f"  允许 ROI   : x={roi['x']}  y={roi['y']}")
    log(f"  候选数量   : {len(candidates)}")
    for i, cand in enumerate(candidates[:8], 1):
        sc, cx, cy, t = cand[0], cand[1], cand[2], cand[3]
        cpx, cpy = pos_pct(cx, cy, sw, sh)
        mark = " <-- 实际点击" if (int(round(cx)), int(round(cy))) == (int(x), int(y)) or i == 1 else ""
        log(f"    [{i}] 「{t}」 score={sc:.3f} @({int(cx)},{int(cy)}) ~({cpx:.1f}%,{cpy:.1f}%){mark}")
    path = save_click_debug(screen, x, y, target, text, score, click_seq, ts)
    if path:
        log(f"  调试截图   : {path}")
    log("=" * 58)
    log("")


def prune_debug_dir(keep=DEBUG_KEEP):
    if not os.path.isdir(DEBUG_DIR):
        return
    files = sorted(
        (os.path.join(DEBUG_DIR, f) for f in os.listdir(DEBUG_DIR) if f.lower().endswith(".png")),
        key=lambda p: os.path.getmtime(p),
    )
    removed = 0
    for p in files[:-keep]:
        try:
            os.remove(p)
            removed += 1
        except OSError:
            pass
    if removed:
        log(f"🧹 清理旧调试图 {removed} 张（保留最近 {keep} 张）")


# ---------------- 找按钮 ----------------

def find_close_button(items, sw, sh, near=None):
    """
    找右上角的关闭符号。

    near 给了「领取成功」的文字框时，只认同排、右侧、且距离很近的符号，
    并取最近的那个——广告画面里偶然出现的字母 X、或 OCR 认出的杂点，
    都离文字框很远，这样就不会误点。
    """
    best = None
    best_dist = None
    for text, score, cx, cy, bounds in items:
        t = text.strip()
        if not t or len(t) > 2 or t not in CLOSE_TOKENS:
            continue
        if near is not None:
            nx0, ny0, nx1, ny1 = near
            same_row = ny0 - 0.02 * sh <= cy <= ny1 + 0.02 * sh
            dist = cx - nx1
            # 距离限制在 9% 屏宽内，再远就不可能是胶囊里的那颗 ×
            if not (same_row and 0 <= dist <= 0.09 * sw):
                continue
            if best_dist is None or dist < best_dist:
                best, best_dist = (text, score, cx, cy), dist
            continue
        if in_close_roi(cx, cy, sw, sh):
            if best is None or cx > best[2]:
                best = (text, score, cx, cy)
    return best


def in_close_roi(cx, cy, sw, sh):
    return (
        CLOSE_ROI["x"][0] * sw <= cx <= CLOSE_ROI["x"][1] * sw
        and CLOSE_ROI["y"][0] * sh <= cy <= CLOSE_ROI["y"][1] * sh
    )


def find_and_click(screen, items, blocked):
    """找到该点的位置就点，返回 (目标名, 落点)；没点返回 (None, None)。"""
    sh, sw = screen.shape[:2]
    if not items:
        return None, None

    preview = [f"{t}({s:.2f})@({int(x)},{int(y)})"
               for t, s, x, y, _ in items if re.search(r"[\u4e00-\u9fff]", t)]
    if preview:
        log("· 识别: " + " | ".join(preview[:12]))

    # 1) 先看有没有能直接推进的按钮（领取奖励 / 继续观看 / 继续互动）
    #    有些广告是「领取成功胶囊」和「领取奖励弹窗」同时在场，这时点奖励更划算，
    #    不用先去关广告。
    for target in TARGETS:
        if target == "领取成功":
            continue  # 这个单独处理，见下面
        cands = []
        for text, score, cx, cy, bounds in items:
            if not text_match(text, target):
                continue
            if not in_roi(cx, cy, sw, sh, target):
                px, py = pos_pct(cx, cy, sw, sh)
                log(f"· 跳过非目标区域「{target}」: 「{text}」 ~({px:.1f}%,{py:.1f}%)")
                continue
            cands.append((score, cx, cy, text, bounds))
        if not cands:
            continue

        if target in CENTER_TARGETS:
            mid_x, mid_y = sw * 0.5, sh * 0.5
            cands.sort(key=lambda c: (-c[0], (c[1] - mid_x) ** 2 + (c[2] - mid_y) ** 2))
        else:
            cands.sort(key=lambda c: (-c[0], c[2], -c[1]))

        for cand in cands:
            score, cx, cy, text = cand[0], cand[1], cand[2], cand[3]
            x, y = int(round(cx)), int(round(cy))
            key = (target, x, y)
            if key in blocked:
                log(f"· 「{target}」({x},{y}) 本页点过没反应，换下一个候选")
                continue
            log_click(screen, target, text, score, x, y, cands)
            tap(x, y)
            return target, key

    # 2) 广告播完：右上角是「领取成功 ×」，点那颗 ×
    done_item = None
    for text, score, cx, cy, bounds in items:
        if text_match(text, "领取成功"):
            done_item = (text, score, cx, cy, bounds)
            break

    if done_item:
        text, score, cx, cy, bounds = done_item
        x0, y0, x1, y1 = bounds
        y = int(round((y0 + y1) / 2.0))

        # 实测：胶囊末端那颗 × 的可点区域紧贴文字右边，偏移大约 2% 屏宽。
        # 偏移大了会落到图标外面（点了没反应），小了会点到文字上。
        # 所以按候选表依次试，当前这个点被拉黑了就换下一个；成功过的偏移会被记住。
        order = [CLOSE_OFFSET_IDX] + [i for i in range(len(CLOSE_OFFSETS))
                                      if i != CLOSE_OFFSET_IDX]
        for i in order:
            x = int(min(sw - 6, max(2, x1 + CLOSE_OFFSETS[i] * sw)))
            if ("领取成功", x, y) in blocked:
                continue
            log(f"  · 点「领取成功」右侧 {CLOSE_OFFSETS[i]*100:.1f}% 屏宽处 ({x}, {y})")
            log_click(screen, "领取成功", text, score, x, y, [(score, cx, cy, text)])
            tap(x, y)
            return "领取成功", ("领取成功", x, y)

        # 候选偏移全被拉黑，最后试 OCR 认出来的那个符号
        hit = find_close_button(items, sw, sh, near=bounds)
        if hit:
            t2, s2, x2, y2 = hit
            x, y = int(round(x2)), int(round(y2))
            if ("关闭广告", x, y) not in blocked:
                log_click(screen, "关闭广告", t2, s2, x, y, [(s2, x2, y2, t2)])
                tap(x, y)
                return "关闭广告", ("关闭广告", x, y)

    log("· 未找到: " + " / ".join(TARGETS))
    return None, None


NO_COOLDOWN_TARGETS = {"领取成功", "关闭广告"}


def screen_signature(items):
    """
    画面指纹：只留文字骨架，去掉数字和符号。

    这样「18秒后可领取奖励」和「17秒后可领取奖励」算同一页，
    否则倒计时每秒变一次，永远判断不出「点了没反应」。
    """
    parts = []
    for text, score, cx, cy, bounds in items:
        t = re.sub(r"[0-9A-Za-z%:：.\-+/\\()（）\[\]【】]", "", text or "")
        t = re.sub(r"\s+", "", t)
        if t:
            parts.append(t)
    return "|".join(sorted(parts))


def screen_awake():
    """
    问系统：屏幕到底亮着没有。

    只看截图亮度会误判——转场、锁屏预览、投屏都可能突然吐一帧全黑。
    这时候要是当熄屏处理，就会发唤醒键加一记上滑，把当前页面直接滑走
    （实测把微信聊天划动了）。读不到状态就返回 None，由连续暗帧兜底。
    """
    r = adb(["shell", "dumpsys", "power"], text=True)
    if r is None or r.returncode != 0 or not r.stdout:
        return None
    m = re.search(r"mWakefulness=(\w+)", r.stdout)
    if not m:
        return None
    return m.group(1).lower() == "awake"


def ensure_screen_on(img):
    """画面偏暗时先问系统电源状态，确认真熄屏了才发唤醒键。True 表示这一帧可用。"""
    global dark_hits
    if img is None:
        return False
    if float(img.mean()) > DARK_MEAN:
        dark_hits = 0
        return True

    awake = screen_awake()
    if awake is True:
        log("· 这帧偏暗但系统说屏幕亮着（转场/动画），跳过，不乱滑")
        return False

    dark_hits += 1
    if awake is None and dark_hits < 2:
        log("· 读到暗帧，再确认一帧")
        return False

    dark_hits = 0
    h, w = img.shape[:2]
    log("💡 屏幕已熄，发唤醒键")
    adb(["shell", "input", "keyevent", "224"])   # KEYCODE_WAKEUP
    time.sleep(1.0)
    # 上滑解锁，坐标按实际分辨率算，换机型不会滑到屏幕外面
    adb(["shell", "input", "swipe",
         str(int(w * 0.5)), str(int(h * 0.80)),
         str(int(w * 0.5)), str(int(h * 0.35)), "200"])
    time.sleep(1.5)
    return False


def main():
    global SERIAL, DRY_RUN, CLOSE_OFFSET_IDX

    ap = argparse.ArgumentParser(description="汽水音乐自动看广告")
    ap.add_argument("--serial", default="", help="adb 设备序列号，多设备时指定")
    ap.add_argument("--dry-run", action="store_true", help="只识别不点击，换机型时先这么试")
    ap.add_argument("--minutes", type=float, default=0, help="跑多少分钟自动停，0=一直跑")
    ap.add_argument("--serial-list", action="store_true", help="只看设备列表")
    ap.add_argument("--no-mute", action="store_true", help="不静音，保留广告声音")
    ap.add_argument("--restore-volume", action="store_true",
                    help="只把上次没还原的音量还原回去，不跑脚本")
    args = ap.parse_args()

    if args.serial_list:
        for s, st in list_devices():
            print(f"{s}\t{st}")
        return 0

    DRY_RUN = args.dry_run
    SERIAL = args.serial

    if args.restore_volume:
        if not pick_device(args.serial):
            return 1
        if volume_state_load():
            recover_volume()
        else:
            got = volume_get()
            log(f"没有残留的音量记录，当前媒体音量 {got[0] if got else '?'}")
        return 0

    log("🚀 汽水音乐自动看广告脚本（OCR 版）")
    log(f"   adb    : {ADB or '未找到'}")
    log(f"   目标   : {TARGETS}")
    log(f"   轮询   : {POLL_INTERVAL}s   置信度>={OCR_SCORE}")
    if DRY_RUN:
        log("   ⚠️ dry-run 模式：只识别不点击")

    if not pick_device(args.serial):
        return 1

    log(f"   设备   : {SERIAL}")
    log(f"   日志   : {LOG_PATH}")

    prune_debug_dir()

    # 上次要是被强杀了，这里先把音量补还原，再开始接管
    recover_volume()

    saved_vol = None
    if MUTE_ADS and not args.no_mute:
        try:
            saved_vol = mute_ads()
            install_volume_guard(saved_vol)
        except Exception as e:
            log(f"⚠️ 静音失败（不影响继续跑）: {e}")

    try:
        return run_loop(args)
    finally:
        # 不管怎么退出（跑完/报错/Ctrl+C），都把音量还回去
        try:
            unmute_ads(saved_vol)
        except Exception:
            pass


def run_loop(args):
    """主循环。拆出来是为了让外面的 finally 一定能跑到。"""
    global CLOSE_OFFSET_IDX, click_seq

    ocr_ready = False
    miss_count = 0
    pending = None
    dead_fails = {}
    portrait_warned = False
    last_back_ts = 0.0
    back_count = 0
    last_pruned_seq = -1
    started = time.time()

    while True:
        if args.minutes and (time.time() - started) / 60.0 >= args.minutes:
            log(f"⏰ 已运行 {args.minutes} 分钟，按设定退出")
            return 0

        try:
            screen = screenshot()
            if screen is None:
                log("⚠️ 截图失败，检查数据线和 adb 连接（3 秒后重试）")
                time.sleep(3)
                continue

            if not ensure_screen_on(screen):
                continue

            h, w = screen.shape[:2]
            if w > h:
                if not portrait_warned:
                    log("⚠️ 检测到横屏，请把手机转回竖屏，否则点位会偏")
                    portrait_warned = True
                time.sleep(2)
                continue
            portrait_warned = False

            if not ocr_ready:
                get_ocr()
                ocr_ready = True

            items = run_ocr(screen)
            sig = screen_signature(items)

            # 直播间：顶部同时出现「关注」和「直播」字样才认定，避免普通页面误判
            top_limit = h * 0.25
            top_texts = [normalize_text(t) for t, s, cx, cy, b in items if cy < top_limit]
            is_live = ("关注" in top_texts) and any("直播" in t for t in top_texts)
            if is_live:
                log("⚡ 检测到直播间（顶部有[关注]+[直播]），退出")
                key_back()
                time.sleep(1.5)
                pending = None
                continue

            # 上一次点击有没有生效
            if pending is not None:
                p_sig, p_key, p_label = pending
                pending = None
                if sig == p_sig:
                    cnt = dead_fails.get((p_sig, p_key), 0) + 1
                    dead_fails[(p_sig, p_key)] = cnt
                    if cnt >= DEAD_LIMIT:
                        log(f"· 「{p_label}」连点 {cnt} 次画面没变，本页拉黑这个点")
                    else:
                        log(f"· 「{p_label}」点了没反应，先换别的点试（{cnt}/{DEAD_LIMIT}）")
                    # 「领取成功」那颗 × 的偏移量猜错了，换下一个候选，
                    # 下一次遇到同样的胶囊就会自动往对的位置挪
                    if p_label == "领取成功":
                        CLOSE_OFFSET_IDX = (CLOSE_OFFSET_IDX + 1) % len(CLOSE_OFFSETS)
                        log(f"· 下次改试偏移 {CLOSE_OFFSETS[CLOSE_OFFSET_IDX]*100:.1f}% 屏宽")

            blocked = {k for (s, k), v in dead_fails.items() if s == sig and v >= DEAD_LIMIT}

            clicked, key = find_and_click(screen, items, blocked)
            if clicked:
                miss_count = 0
                # dry-run 没真的点，画面当然不会变，这时候不能进“点没点到”的判定，
                # 否则会把落点一路推偏，看它想点哪就不准了
                pending = None if DRY_RUN else (sig, key, clicked)
                if clicked in NO_COOLDOWN_TARGETS:
                    log(f"⚡ 「{clicked}」已点，立刻继续识别")
                    time.sleep(0.8)
                else:
                    time.sleep(CLICK_COOLDOWN)
                # 集合定期瘦身，避免挂一夜持续膨胀
                if len(dead_fails) > 4000:
                    dead_fails.clear()
                continue

            if ENABLE_RANDOM_SWIPE and random.random() < SWIPE_PROB:
                x = w // 2
                y1, y2 = int(h * 0.55), int(h * 0.40)
                log(f"↕ 随机上滑 ({x},{y1}) -> ({x},{y2})")
                adb(["shell", "input", "swipe", str(x), str(y1), str(x), str(y2), "350"])

            time.sleep(POLL_INTERVAL)
            miss_count += 1
            # 返回键按时间限流：画面指纹一秒一变，按页限流是拦不住的，
            # 而在这个 App 里连按返回只会堆一串「坚持退出」弹窗。
            if miss_count >= IDLE_ROUNDS_BEFORE_BACK:
                miss_count = 0
                if back_count < BACK_LIMIT_TOTAL and time.time() - last_back_ts > BACK_INTERVAL:
                    back_count += 1
                    last_back_ts = time.time()
                    log(f"⚠️ 这页一直没目标，按一次返回（第 {back_count} 次）")
                    key_back()
                    time.sleep(2)
                else:
                    log("· 返回键暂时不用了，继续等画面变化")

            # 每点 40 次清一次旧调试图，同一个点击序号只清一次
            if click_seq and click_seq % 40 == 0 and click_seq != last_pruned_seq:
                last_pruned_seq = click_seq
                prune_debug_dir()

        except KeyboardInterrupt:
            log("\n已停止")
            return 0
        except Exception as e:
            log(f"⚠️ 出错: {type(e).__name__}: {e}")
            time.sleep(5)


if __name__ == "__main__":
    sys.exit(main() or 0)