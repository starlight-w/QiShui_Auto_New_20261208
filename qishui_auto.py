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
WORD_BAN = ["完成", "福利", "条件", "要求", "说明", "提示", "规则", "任务", "活动", "倒计时",
            # 勿扰系统的提示横幅（「免打扰已开启」右边那颗「关闭免打扰」一点就把勿扰关掉了）
            "免打扰", "勿扰"]

# 纯挡路的弹窗按钮（"悬浮窗播放"之类）。只在卡住时点，正常流程不碰它们。
DISMISS_TEXTS = ["暂不使用", "暂不", "以后再说", "我知道了"]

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
# 开跑时打开「插电时保持屏幕常亮」，从根上避免中途熄屏锁屏；退出还原
KEEP_AWAKE = True
# 开跑时打开勿扰模式，避免通知横幅弹出来挡住广告、把点击带到别处；退出还原
DND_ON_RUN = True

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
# 启动时如果手机还锁着，最多等主人手动解锁多少秒
WAIT_UNLOCK_SEC = 180
# 运行中每隔多少秒打一次“我还在跑”的心跳提示
HEARTBEAT_SEC = 60
# 开勿扰后系统会弹一条「免打扰已开启」的横幅（右边带「关闭免打扰」按钮），
# 等它自己消失再开始点，避免点到那颗按钮把勿扰关掉
BANNER_SETTLE_SEC = 7
# App 被切到后台/崩了时，自动把它拉回前台（最多几次）
AUTO_LAUNCH = True
LAUNCH_MAX = 3
# 汽水音乐包名
PKG = "com.luna.music"
# ===========================================

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEBUG_DIR = os.path.join(SCRIPT_DIR, "debug_clicks")
LOG_PATH = os.path.join(SCRIPT_DIR, "qishui_auto.log")
# 开跑前改过的音量、常亮设置记在这里。脚本被强杀（关窗口、任务管理器、断电）时 finally 跑不到，
# 下次启动靠这个文件补还原，不会让手机一直静着或一直亮着。
STATE_PATH = os.path.join(SCRIPT_DIR, ".run_state.json")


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
KEEP_ADB = False     # --keep-adb：退出时不动 adb 后台服务
_adb_killed = False  # 收尾只关一次，重复调用直接返回
ocr_engine = None
click_seq = 0
dark_hits = 0    # 连续暗帧计数，用来区分“真熄屏”和“偶尔一帧黑”
unlock_warned_at = 0.0   # 锁屏解不开的提示限流，别一秒刷一遍
unlock_retry_after = 0.0 # 解锁失败后的冷却时间戳，避免在密码框上反复滑
unlock_swipe_stopped = False  # 上滑确认无效过一次后，本次运行不再滑（密码锁机器滑了也没用）
app_launch_count = 0     # 自动拉起 App 的次数
stay_on_prev = None      # 「插电保持唤醒」的原值，退出还原用
zen_prev = None          # 「勿扰」的原值，退出还原用


def log(msg=""):
    """同时打到控制台和日志文件，挂机出问题能回溯。"""
    # 控制台被关闭/管道断掉时 print 会抛异常，这里必须吞掉：
    # 否则异常会从收尾函数里窜出去，跳过“把设置还原干净”的收尾动作。
    try:
        print(msg)
    except Exception:
        try:
            sys.__stdout__.write(str(msg).encode("utf-8", "replace").decode("utf-8") + "\n")
        except Exception:
            pass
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


def adb_kill_server():
    """退出时把 adb 后台服务也关掉，别让 adb.exe 留在内存里吃资源。

    说明：adb 服务是全局的。如果你同一时刻还在用 Android Studio、手机助手、
    投屏软件连着同一台手机，关掉会连带影响它们；不过它们下次一调用就会自动
    把服务再拉起来，不影响正常使用。真需要保留就加 --keep-adb。
    """
    global _adb_killed
    if _adb_killed or KEEP_ADB or not ADB:
        return
    _adb_killed = True
    try:
        subprocess.run([ADB, "kill-server"], capture_output=True, timeout=15)
    except Exception:
        pass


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


def state_load():
    """读回上次没收拾干净的现场（音量 / 常亮设置）。"""
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def state_update(**kv):
    st = state_load()
    st.update(kv)
    try:
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(st, f)
    except OSError:
        pass


def state_drop(*keys):
    """还原完就把对应记录删掉；全空了连文件一起删。"""
    st = state_load()
    for k in keys:
        st.pop(k, None)
    try:
        if st:
            with open(STATE_PATH, "w", encoding="utf-8") as f:
                json.dump(st, f)
        elif os.path.exists(STATE_PATH):
            os.remove(STATE_PATH)
    except OSError:
        pass


def recover_state():
    """
    启动时先补上次没还原的东西。

    脚本被关窗口、任务管理器结束、断电时 finally 跑不到，
    手机就会一直静着、或者一直亮着。有残留记录就说明上次没收拾干净，这里补上。
    """
    st = state_load()
    if not st:
        return

    if "stay_on" in st:
        prev = st["stay_on"]
        log(f"🔆 发现上次没还原的常亮设置（原值 {prev}），先补还原")
        adb(["shell", "settings", "put", "global", "stay_on_while_plugged_in", str(prev)])
        state_drop("stay_on")

    if "zen" in st:
        log("🔕 发现上次没还原的勿扰设置，先补还原（关掉勿扰）")
        adb(["shell", "cmd", "notification", "set_dnd", "off"])
        state_drop("zen")

    if "level" in st:
        got = volume_get()
        if got is None:
            state_drop("level", "flag")
        else:
            log(f"🔊 发现上次没还原的音量记录（原音量 {st.get('level')}，当前 {got[0]}），先补还原")
            unmute_ads({"level": st.get("level"), "flag": st.get("flag", False)})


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
        state_update(level=cur, flag=False)
        return state

    # 系统不接受直接设值，改用按键：164 是静音键，25 是减音量
    log(f"🔇 静音（按键方式）：原音量 {cur}")
    state_update(level=cur, flag=False)
    adb(["shell", "input", "keyevent", "164"])
    time.sleep(0.5)
    got = volume_get()
    if got and got[0] == cur:
        # 档位没动，说明是置了静音标志
        log(f"🔇 已静音（静音标志方式），档位仍是 {cur}")
        state = {"level": cur, "flag": True}
        state_update(level=cur, flag=True)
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
        state_drop("level", "flag")
        return
    if volume_set(saved):
        log(f"🔊 音量已还原到 {saved}")
        state_drop("level", "flag")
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
    state_drop("level", "flag")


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
        try:
            stay_awake_restore()
        except Exception:
            pass
        try:
            dnd_restore()
        except Exception:
            pass
        # 手机设置还原完再把 adb 服务关掉：顺序反了的话最后的还原命令就发不出去了
        try:
            adb_kill_server()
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


def try_dismiss(items):
    """
    卡在挡路弹窗上时，点掉「暂不使用 / 以后再说 / 我知道了」。

    为什么需要：实测直播间弹了个"悬浮窗播放"弹窗，返回键被弹窗吃掉，
    什么都不点的话脚本会一直空转（而且看起来像"点了没反应"）。
    """
    for text, score, cx, cy, bounds in items:
        t = normalize_text(text)
        if not t or len(t) > 8:
            continue
        for w in DISMISS_TEXTS:
            if w in t:
                log(f"· 弹窗挡路，点「{text}」")
                tap(cx, cy)
                return True
    return False


def find_and_click(screen, items, blocked, skip_targets=()):
    """找到该点的位置就点，返回 (目标名, 落点)；没点返回 (None, None)。

    skip_targets 里的目标名本次跳过（dry-run 用来做冷却，避免同一颗按钮反复预演）。
    """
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
        if target in skip_targets:
            continue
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
    if "领取成功" in skip_targets:
        log("· 未找到: " + " / ".join(TARGETS))
        return None, None
    done_item = None
    for text, score, cx, cy, bounds in items:
        if text_match(text, "领取成功"):
            done_item = (text, score, cx, cy, bounds)
            break

    if done_item:
        text, score, cx, cy, bounds = done_item
        x0, y0, x1, y1 = bounds
        y = int(round((y0 + y1) / 2.0))

        # 情况 A：OCR 把「领取成功×」整串认成一格，那颗 × 就在文字框的最右端。
        # 这时再往右加 2% 就点过头了（实测从 1154 漂到 1213，点空）。
        # 直接点“最后一个字符的中心”，位置由识别框自己决定，换机型也不用改比例。
        tail = text.strip()[-1:] if text.strip() else ""
        if tail in CLOSE_TOKENS:
            ch_w = max(1.0, (x1 - x0)) / max(1, len(text.strip()))
            x = int(min(sw - 2, max(2, x1 - ch_w * 0.5)))
            if ("领取成功", x, y) not in blocked:
                log(f"  · 「{text}」的 × 在框末端，点最后一个字符中心 ({x}, {y})")
                log_click(screen, "领取成功", text, score, x, y, [(score, cx, cy, text)])
                tap(x, y)
                return "领取成功", ("领取成功", x, y)

        # 情况 B：只认出了「领取成功」四个字，× 在框右侧外面。
        # 实测胶囊末端那颗 × 的可点区域紧贴文字右边，偏移大约 2% 屏宽。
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


def keyguard_showing():
    """锁屏是不是还在。读不到就返回 None（当成“不知道”，不硬解）。"""
    r = adb(["shell", "dumpsys", "window"], text=True)
    if r is None or r.returncode != 0 or not r.stdout:
        return None
    txt = r.stdout
    locked = ("isKeyguardShowing=true" in txt
              or "mDreamingLockscreen=true" in txt
              or "mKeyguardShowing=true" in txt)   # 部分 ROM 是这个名字
    unlocked = ("isKeyguardShowing=false" in txt
                or "mDreamingLockscreen=false" in txt
                or "mKeyguardShowing=false" in txt)
    if locked:
        # 广告 Activity 盖在锁屏上面时（occluded），画面本来就能用，不用去解
        if "mKeyguardOccluded=true" in txt:
            return False
        return True
    if unlocked:
        return False
    return None


def wait_unlocked(timeout=4.0):
    """
    上滑之后等一会儿再判锁屏。

    解锁有动画，1.6 秒就看一眼容易判「还没解开」——实测两个手势其实都滑开了，
    但因为窗口状态没刷新，脚本误报“解不开”。

    注意：只有明确读到“没锁屏”才算成功。读到 None（读不到状态）不能算解开，
    否则会在密码框上一直当成已解锁往下走。
    """
    end = time.time() + timeout
    while time.time() < end:
        if keyguard_showing() is False:
            return True
        time.sleep(0.8)
    return keyguard_showing() is False


def wake_and_unlock(img):
    """
    唤醒 + 上滑解锁。返回 True 表示这一帧应该能用了。

    上滑只能过“滑动解锁”。要是机主设了密码/图案/指纹，滑完会停在密码框，
    adb 没有权限替你输（也不该绕过）。所以：
      · 只滑一次，而且滑过确认无效后，本次运行就不再滑（免得反复把密码框调出来）；
      · 之后只每 60 秒提示一次“请手动解锁”，等你自己解，解完自动接着跑；
      · 绝对不在密码框上乱点乱按——那只会把密码输错并锁更久。
    """
    global unlock_warned_at, unlock_retry_after, unlock_swipe_stopped

    h, w = img.shape[:2]

    # 已经确认滑不开（密码锁）：只补唤醒键把屏幕点亮，方便你过来解，
    # 不再滑屏、也不再每 7 秒刷一遍日志。
    if unlock_swipe_stopped:
        adb(["shell", "input", "keyevent", "224"])
        time.sleep(1.2)
        if keyguard_showing() is False:
            unlock_swipe_stopped = False
            log("✅ 锁屏已解开，继续")
            return True
        now = time.time()
        if now - unlock_warned_at > 60:
            unlock_warned_at = now
            log("🔒 还等着你手动解锁（这台手机有密码锁，adb 解不了）")
        return False

    log("💡 屏幕已熄，发唤醒键")
    adb(["shell", "input", "keyevent", "224"])   # KEYCODE_WAKEUP
    time.sleep(1.0)

    if keyguard_showing() is False:
        return True   # 没有锁屏，唤醒就够

    # 设了密码的机器，上滑只会把密码框拉出来，滑了也解不开，直接不再滑
    if not unlock_swipe_stopped:
        # 两套上滑手势：常规的一记，再加一记更长更快的。
        # 实测锁屏上压着音乐小组件时，第一套偶尔滑不动。
        for y1, y2, dur in ((0.80, 0.35, 200), (0.90, 0.15, 120)):
            adb(["shell", "input", "swipe",
                 str(int(w * 0.5)), str(int(h * y1)),
                 str(int(w * 0.5)), str(int(h * y2)), str(dur)])
            if wait_unlocked():
                log("✅ 锁屏已解开，继续")
                return True
        unlock_swipe_stopped = True
        unlock_retry_after = time.time() + 60

    now = time.time()
    if now - unlock_warned_at > 60:
        unlock_warned_at = now
        log("🔒 这台手机有密码/图案/指纹锁，adb 解不了，也不该绕过。")
        log("   👉 请手动解锁一次，脚本会自己接着跑。")
        log("   👉 想全程不用管：插着线跑，并让「插电保持唤醒」生效（脚本会自动打开）。")
    return False


def ensure_screen_on(img):
    """画面偏暗时先问系统电源状态；确认真熄屏才唤醒+解锁。True 表示这一帧可用。"""
    global dark_hits
    if img is None:
        return False
    if float(img.mean()) > DARK_MEAN:
        dark_hits = 0
        return True

    awake = screen_awake()
    if awake is True:
        # 亮着但画面全黑：可能是转场、也可能“系统说醒着、屏其实被关了”（口袋模式/防误触）。
        # 锁屏就直接走唤醒+解锁；没锁只补一记唤醒键，绝不滑屏。
        locked = keyguard_showing()
        if locked:
            if not wake_and_unlock(img):
                time.sleep(3)   # 锁着解不开，别一秒一帧地空转
            return False
        log("· 这帧偏暗但系统说屏幕亮着（转场/被遮挡），补一记唤醒键，不滑屏")
        adb(["shell", "input", "keyevent", "224"])
        time.sleep(1.2)
        return False

    dark_hits += 1
    if awake is None and dark_hits < 2:
        log("· 读到暗帧，再确认一帧")
        time.sleep(0.5)
        return False

    dark_hits = 0
    if not wake_and_unlock(img):
        time.sleep(5)   # 密码锁解不开，别一秒一次地刷日志、更别乱点密码框
    return False


def is_charging():
    """手机是不是在充电（USB/AC 都算）。读不到返回 None。"""
    r = adb(["shell", "dumpsys", "battery"], text=True)
    if r is None or not r.stdout:
        return None
    txt = r.stdout
    if re.search(r"(USB|AC|Wireless) powered:\s*true", txt):
        return True
    if re.search(r"(USB|AC|Wireless) powered:\s*false", txt):
        return False
    return None


def current_focus():
    """当前前台包名，用来判断脚本盯着的 App 还在不在前台。"""
    r = adb(["shell", "dumpsys", "window"], text=True)
    if r is None or not r.stdout:
        return None
    m = re.search(r"mCurrentFocus=.*?\s([\w.]+)/", r.stdout)
    if m:
        return m.group(1)
    m = re.search(r"mFocusedApp=.*?\s([\w.]+)/", r.stdout)
    return m.group(1) if m else None


def launch_app():
    """把汽水音乐拉回前台（App 被切走或崩掉时用）。"""
    global app_launch_count
    if app_launch_count >= LAUNCH_MAX:
        return False
    app_launch_count += 1
    log(f"📱 前台不是汽水音乐，拉起 App（第 {app_launch_count}/{LAUNCH_MAX} 次）")
    adb(["shell", "monkey", "-p", PKG, "-c", "android.intent.category.LAUNCHER", "1"])
    time.sleep(4)
    return True


def stay_awake_enable():
    """
    开跑时临时打开「插电时保持屏幕常亮」，跑完还原。

    stay_on_while_plugged_in 是系统设置，只在插着线时生效（拔线就不管了），
    所以就算万一没还原，也不会让你的手机以后一直亮着。
    原值先写进状态文件：万一进程被强杀，下次启动或 --restore 也能补还原。
    """
    global stay_on_prev
    r = adb(["shell", "settings", "get", "global", "stay_on_while_plugged_in"], text=True)
    if r is None or r.returncode != 0:
        log("⚠️ 读不到「插电保持唤醒」设置，跳过（不影响点击）")
        return False
    cur = (r.stdout or "").strip()
    if not cur.isdigit():
        cur = "0"
    stay_on_prev = int(cur)
    want = stay_on_prev | 2          # bit1 = USB 插电
    if want == stay_on_prev:
        log("🔆 「插电时保持唤醒」本来就是开的，不用改")
        stay_on_prev = None
        return True

    state_update(stay_on=stay_on_prev)      # 先记账，再改设置
    adb(["shell", "settings", "put", "global", "stay_on_while_plugged_in", str(want)])
    time.sleep(0.3)
    chk = adb(["shell", "settings", "get", "global", "stay_on_while_plugged_in"], text=True)
    now = (chk.stdout or "").strip() if chk else ""
    if now == str(want):
        log(f"🔆 已临时打开「插电保持唤醒」（原值 {stay_on_prev}），退出会还原")
    else:
        log(f"⚠️ 这个 ROM 不接受修改常亮设置（读回 {now or '?'}），可能中途会熄屏")

    # 这个设置只在插电时生效。没插线的话等于白开，得跟用户说清楚，
    # 否则一趟挂机中途熄屏、遇上密码锁就再也起不来了。
    if is_charging() is False:
        log("⚠️ 手机现在没在充电，「插电保持唤醒」不会生效，中途熄屏就锁死了。")
        log("   👉 建议插上充电线再跑。")
    return True


def stay_awake_restore():
    global stay_on_prev
    if stay_on_prev is None:
        state_drop("stay_on")   # 没改过就只清掉可能残留的记录
        return
    try:
        adb(["shell", "settings", "put", "global", "stay_on_while_plugged_in", str(stay_on_prev)])
        log(f"🔆 已把「插电时保持唤醒」还原为 {stay_on_prev}")
    finally:
        stay_on_prev = None
        state_drop("stay_on")


def zen_get():
    """读勿扰状态（0=关，1=仅重要，2=完全静音，3=仅闹钟）。读不到返回 None。"""
    r = adb(["shell", "settings", "get", "global", "zen_mode"], text=True)
    if r is None or not r.stdout:
        return None
    v = r.stdout.strip()
    return int(v) if v.isdigit() else None


def dnd_enable():
    """
    开跑时临时打开勿扰，跑完还原。

    为什么需要：通知横幅会压在广告上面，一秒钟就把「领取成功」那颗 × 盖住，
    脚本照着旧坐标点下去就是误触（可能点到通知、把广告 App 切走）。
    勿扰一开，横幅不弹，屏幕就干净了。
    """
    global zen_prev
    cur = zen_get()
    if cur is None:
        log("⚠️ 读不到勿扰状态，跳过（不影响点击）")
        return False
    if cur != 0:
        log(f"🔕 勿扰本来就是开的（zen_mode={cur}），不动它")
        zen_prev = None
        return True

    zen_prev = cur
    state_update(zen=cur)      # 先记账，再改
    adb(["shell", "cmd", "notification", "set_dnd", "on"])
    time.sleep(1.0)
    now = zen_get()
    if now:
        log("🔕 已临时打开勿扰（通知不会弹出来挡广告），退出会还原")
        # ColorOS 会弹一条「免打扰已开启」的横幅，右边那颗「关闭免打扰」一点就把勿扰关了。
        # 这里先把话说清楚，再等横幅自己消失才开始点。
        log(f"   ⚠️ 系统刚弹的「免打扰已开启」横幅别去点，正在等它消失（{BANNER_SETTLE_SEC} 秒）")
        time.sleep(BANNER_SETTLE_SEC)
        log("   ✅ 横幅应该已经消失，开始识别")
    else:
        log("⚠️ 这个 ROM 不接受 adb 改勿扰，建议手动开一下勿扰，否则通知会误触")
    return True


def dnd_restore():
    global zen_prev
    if zen_prev is None:
        state_drop("zen")      # 没改过就只清残留记录
        return
    try:
        adb(["shell", "cmd", "notification", "set_dnd", "off"])
        log("🔕 已把勿扰还原（关闭）")
    finally:
        zen_prev = None
        state_drop("zen")


def usage_brief():
    """开跑前把“要人做的那几件事”说清楚，别让人对着滚动日志猜。"""
    log("")
    log("─" * 60)
    log("  开跑前请确认这三件事：")
    log("   1) 手机插着充电线。「插电保持唤醒」只在充电时生效；")
    log("      不插线又中途熄屏的话，带密码的锁屏 adb 解不开。")
    log("   2) 手动解锁手机，打开汽水音乐，进到「看广告领时长」页面。")
    log("   3) 跑起来之后别碰手机、别点屏幕。脚本自己在点，")
    log("      你手一碰它就会认错页面，反而卡住。")
    log("")
    log("  脚本会临时改三个系统设置，退出时自动还原：")
    log("   · 媒体音量压到 0（广告静音）；从不主动调高，只往下压")
    log("   · 打开「插电时保持唤醒」")
    log("   · 打开勿扰模式（防止通知横幅盖住按钮，点成误触）")
    log("  一个都不想让它改：--no-mute --no-keep-awake --no-dnd")
    log("─" * 60)
    log("")


def preflight(args):
    """
    开跑前的体检：把“能不能跑”当场判给用户看。

    返回 True 表示可以开始；False 表示条件不满足，原因已经打在屏幕上。
    """
    screen = screenshot()
    if screen is None:
        log("❌ 截不到屏。请确认数据线支持传输、手机上点了「允许 USB 调试」。")
        return False
    h, w = screen.shape[:2]
    if w > h:
        log(f"❌ 现在是横屏（{w}x{h}）。请把手机转回竖屏——横屏下点位会偏。")
        return False
    log(f"✅ 画面 {w}x{h}，竖屏，截图正常")

    ch = is_charging()
    if ch is True:
        log("✅ 正在充电，「插电保持唤醒」会生效，中途不会熄屏")
    elif ch is False:
        log("⚠️ 手机没在充电：「插电保持唤醒」不生效，中途熄屏就锁死（有密码解不开）")
        log("   👉 建议插上线；现在先继续跑，但别走开太久")
    else:
        log("⚠️ 读不到充电状态，按“没充电”对待：长跑前建议插线")

    if keyguard_showing():
        log("🔒 手机现在锁着。带密码的锁屏 adb 解不了，也不该绕过。")
        log(f"   👉 请在手机上解锁（输密码/图案），我等你，最多 {WAIT_UNLOCK_SEC} 秒……")
        end = time.time() + WAIT_UNLOCK_SEC
        unlocked = False
        while time.time() < end:
            time.sleep(5)
            if keyguard_showing() is False:
                unlocked = True
                break
            left = int(end - time.time())
            if 0 < left and left % 30 < 5:
                log(f"   还在等解锁……还剩 {left} 秒")
        if not unlocked:
            log("❌ 等不到解锁。先手动解开屏幕再重跑这个脚本吧。")
            return False
        log("✅ 已解锁，继续")

    fg = current_focus()
    if fg and PKG not in fg:
        log(f"⚠️ 前台是 {fg}，不是汽水音乐")
        log("   👉 请打开汽水音乐并进到「看广告领时长」页面（我先替你拉一下）")
        launch_app()

    got = volume_get()
    stay = adb(["shell", "settings", "get", "global", "stay_on_while_plugged_in"], text=True)
    stay_v = (stay.stdout or "").strip() if stay else "?"
    log(f"ℹ️ 当前状态：媒体音量 {got[0] if got else '?'}"
        f"，插电保持唤醒 {stay_v}（0=关），勿扰 zen_mode={zen_get()}（0=关）")

    log("")
    log("▶️ 3 秒后开始。从这里起请别碰手机。")
    time.sleep(3)
    return True


def main():
    global SERIAL, DRY_RUN

    ap = argparse.ArgumentParser(description="汽水音乐自动看广告")
    ap.add_argument("--serial", default="", help="adb 设备序列号，多设备时指定")
    ap.add_argument("--dry-run", action="store_true", help="只识别不点击，换机型时先这么试")
    ap.add_argument("--minutes", type=float, default=0, help="跑多少分钟自动停，0=一直跑")
    ap.add_argument("--serial-list", action="store_true", help="只看设备列表")
    ap.add_argument("--no-mute", action="store_true", help="不静音，保留广告声音")
    ap.add_argument("--no-keep-awake", action="store_true",
                    help="不改「插电保持唤醒」这个系统设置")
    ap.add_argument("--no-launch", action="store_true",
                    help="App 被切到后台时不自动拉回前台")
    ap.add_argument("--no-dnd", action="store_true",
                    help="不自动打开勿扰模式")
    ap.add_argument("--restore", "--restore-volume", dest="restore", action="store_true",
                    help="只把上次没还原的音量/常亮设置还原回去，不跑脚本")
    ap.add_argument("--keep-adb", action="store_true",
                    help="退出时保留 adb 后台服务（默认会关掉，别让它一直占内存）")
    args = ap.parse_args()

    global KEEP_ADB
    KEEP_ADB = bool(args.keep_adb)

    if args.serial_list:
        for s, st in list_devices():
            print(f"{s}\t{st}")
        adb_kill_server()
        return 0

    DRY_RUN = args.dry_run
    SERIAL = args.serial

    if args.restore:
        if not pick_device(args.serial):
            adb_kill_server()
            return 1
        if state_load():
            recover_state()
        else:
            got = volume_get()
            stay = adb(["shell", "settings", "get", "global", "stay_on_while_plugged_in"], text=True)
            stay_v = (stay.stdout or "").strip() if stay else "?"
            log(f"没有残留记录。当前媒体音量 {got[0] if got else '?'}，"
                f"插电保持唤醒 {stay_v}（0 = 关闭），勿扰 zen_mode={zen_get()}（0 = 关闭）")
        adb_kill_server()
        return 0

    log("🚀 汽水音乐自动看广告脚本（OCR 版）")
    log(f"   adb    : {ADB or '未找到'}")
    log(f"   目标   : {TARGETS}")
    log(f"   轮询   : {POLL_INTERVAL}s   置信度>={OCR_SCORE}")
    if DRY_RUN:
        log("   ⚠️ dry-run 模式：只识别不点击（换机型先这么试）")

    if not pick_device(args.serial):
        return 1

    log(f"   设备   : {SERIAL}")
    log(f"   日志   : {LOG_PATH}")

    usage_brief()

    try:
        ready = preflight(args)
    except KeyboardInterrupt:
        log("👋 已取消，手机没被改过，可以直接走。")
        return 1
    if not ready:
        return 1

    prune_debug_dir()

    # 上次要是被强杀了，这里先把音量和常亮设置补还原，再开始接管
    recover_state()

    saved_vol = None
    if MUTE_ADS and not args.no_mute:
        try:
            saved_vol = mute_ads()
        except Exception as e:
            log(f"⚠️ 静音失败（不影响继续跑）: {e}")
    # 不管静音有没有开，都要装上收尾钩子：常亮设置也得还原
    install_volume_guard(saved_vol)

    if KEEP_AWAKE and not args.no_keep_awake:
        try:
            stay_awake_enable()
        except Exception as e:
            log(f"⚠️ 打开常亮失败（不影响继续跑）: {e}")

    if DND_ON_RUN and not args.no_dnd:
        try:
            dnd_enable()
        except Exception as e:
            log(f"⚠️ 打开勿扰失败（不影响继续跑）: {e}")

    started_at = time.time()
    try:
        return run_loop(args)
    finally:
        # 不管怎么退出（跑完/报错/Ctrl+C），都把音量还回去、把常亮和勿扰还原
        try:
            unmute_ads(saved_vol)
        except Exception:
            pass
        try:
            stay_awake_restore()
        except Exception:
            pass
        try:
            dnd_restore()
        except Exception:
            pass
        # 最后一步：把 adb 后台服务关掉，别留个 adb.exe 在内存里
        try:
            adb_kill_server()
        except Exception:
            pass

        mins = (time.time() - started_at) / 60.0
        log("")
        log("─" * 60)
        log(f"  收工：跑了 {mins:.1f} 分钟，累计点击 {click_seq} 次")
        log("  已还原：媒体音量 / 插电保持唤醒 / 勿扰模式")
        log("  adb 后台服务已关闭（想保留就加 --keep-adb）" if not KEEP_ADB else "  adb 后台服务按 --keep-adb 保留着")
        log("  手机现在是原样，不用管了，可以直接拔线。")
        log(f"  日志：{LOG_PATH}")
        log(f"  调试图：{DEBUG_DIR}（只留最近 {DEBUG_KEEP} 张）")
        log("─" * 60)


def run_loop(args):
    """主循环。拆出来是为了让外面的 finally 一定能跑到。"""
    global CLOSE_OFFSET_IDX

    ocr_ready = False
    miss_count = 0
    pending = None
    dead_fails = {}
    dry_hold = {}         # dry-run 里每个目标的冷却截止时间，避免同一颗按钮反复预演
    portrait_warned = False
    banner_warned = False
    last_back_ts = 0.0
    back_count = 0
    last_pruned_seq = -1
    last_kg_check = 0.0
    last_beat = 0.0
    started = time.time()

    log("👀 开始盯屏幕：广告在播的时候会一直显示「未找到」，那是正常等待，不是卡住。")
    log("   （想停下来就按 Ctrl+C，脚本会把手机设置还原干净再退）")
    log("")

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

            # 勿扰横幅还挂在屏幕上（系统提示，右边那颗「关闭免打扰」一点就把勿扰关了）：
            # 这一帧什么都不点，等它自己走。
            if any("免打扰" in normalize_text(t) or "勿扰" in normalize_text(t)
                   for t, s, x, y, b in items):
                if not banner_warned:
                    banner_warned = True
                    log("· 屏幕上还有勿扰提示横幅，先不动，等它消失")
                time.sleep(2)
                continue

            # 直播间：顶部同时出现「关注」和「直播」字样才认定，避免普通页面误判。
            # 但广告落地页也常有「进入直播」按钮，那种页面上有可点的目标，
            # 必须先让目标优先（否则会守着「领取成功×」不点，一直去退直播间）。
            top_limit = h * 0.25
            top_texts = [normalize_text(t) for t, s, cx, cy, b in items if cy < top_limit]
            is_live = ("关注" in top_texts) and any("直播" in t for t in top_texts)
            has_target = any(text_match(t, tg) for t, s, cx, cy, b in items for tg in TARGETS)
            if is_live and not has_target:
                # 先看有没有正式的退出按钮：直播间按返回会弹「为你精选以下直播 / 退出不看了」
                exit_btn = None
                for text, score, cx, cy, bounds in items:
                    if "退出不看" in normalize_text(text):
                        exit_btn = (cx, cy)
                        break
                if exit_btn:
                    log("⚡ 直播间：点「退出不看了」直接退出")
                    tap(exit_btn[0], exit_btn[1])
                elif try_dismiss(items):
                    pass   # 弹窗先关掉，返回键才有效
                elif back_count < BACK_LIMIT_TOTAL and time.time() - last_back_ts > BACK_INTERVAL:
                    back_count += 1
                    last_back_ts = time.time()
                    log(f"⚡ 检测到直播间，按一次返回（第 {back_count}/{BACK_LIMIT_TOTAL} 次）")
                    key_back()
                else:
                    # 这个 App 里连按返回只会堆「坚持退出」，按不动就别按了
                    log("· 直播间退不掉、返回次数也用完了，先等画面变化，不再硬按")
                time.sleep(2)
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
            # dry-run 下画面不会变，靠“目标冷却”去重：OCR 每帧都有噪声，
            # 用画面指纹去重靠不住（实测同一颗按钮会被预演几十次）
            skip_now = tuple(t for t, until in dry_hold.items() if until > time.time()) if DRY_RUN else ()

            clicked, key = find_and_click(screen, items, blocked, skip_now)
            if clicked:
                miss_count = 0
                # dry-run 没真的点，画面当然不会变，这时候不能进“点没点到”的判定，
                # 否则会把落点一路推偏，看它想点哪就不准了
                pending = None if DRY_RUN else (sig, key, clicked)
                if DRY_RUN:
                    dry_hold[clicked] = time.time() + 25
                    if len(dry_hold) > 50:
                        dry_hold.clear()
                if clicked in NO_COOLDOWN_TARGETS:
                    log(f"⚡ 「{clicked}」已点，立刻继续识别")
                    time.sleep(0.8)
                else:
                    time.sleep(CLICK_COOLDOWN)
                # 集合定期瘦身，避免挂一夜持续膨胀
                if len(dead_fails) > 4000:
                    dead_fails.clear()
                continue

            # 卡在挡路弹窗上时顺手点掉；不常做，每 10 轮最多一次
            if miss_count and miss_count % 10 == 0 and try_dismiss(items):
                miss_count = 0
                continue

            if ENABLE_RANDOM_SWIPE and random.random() < SWIPE_PROB:
                x = w // 2
                y1, y2 = int(h * 0.55), int(h * 0.40)
                log(f"↕ 随机上滑 ({x},{y1}) -> ({x},{y2})")
                adb(["shell", "input", "swipe", str(x), str(y1), str(x), str(y2), "350"])

            # 没找到目标时顺手看一眼是不是锁屏（每 10 秒最多查一次，dumpsys 不算便宜）。
            # 亮着的锁屏上本来就没有按钮，不处理只会空转 + 白按返回。
            if time.time() - last_kg_check > 10:
                last_kg_check = time.time()
                if keyguard_showing():
                    log("🔒 现在停在锁屏上，尝试唤醒/解锁")
                    wake_and_unlock(screen)
                    miss_count = 0
                    continue

            time.sleep(POLL_INTERVAL)
            miss_count += 1

            # 心跳：一分钟说一句“我还在跑，现在在等什么”，挂机时看着不心慌
            if time.time() - last_beat >= HEARTBEAT_SEC:
                last_beat = time.time()
                hint = ""
                for t, s, x, y, b in items:
                    if "秒后" in t:
                        hint = f"（广告倒计时：{normalize_text(t)}）"
                        break
                log(f"⏱ 已跑 {(time.time() - started) / 60.0:.1f} 分钟"
                    f" · 累计点击 {click_seq} 次"
                    f" · 这一页没找到按钮{hint}，等着就行")

            # 前台不是汽水音乐（被切走、崩了、误触进了别的 App）就把它拉回来。
            # 只在长时间没命中时做，避免跟你抢手机。
            if (AUTO_LAUNCH and not args.no_launch and miss_count
                    and miss_count % 25 == 0 and app_launch_count < LAUNCH_MAX):
                fg = current_focus()
                if fg and PKG not in fg:
                    launch_app()
                    miss_count = 0
                    continue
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
            log("")
            log("👋 收到 Ctrl+C，正在把手机设置还原……")
            return 0
        except Exception as e:
            log(f"⚠️ 出错（不影响已还原的设置）: {type(e).__name__}: {e}")
            log("   5 秒后重试；一直报这个就把日志发出来")
            time.sleep(5)


if __name__ == "__main__":
    # 任何退出路径（跑完 / 报错 / Ctrl+C / 关窗口）都兜一层：别把 adb 服务留在后台
    try:
        _code = main() or 0
    finally:
        adb_kill_server()
    sys.exit(_code)