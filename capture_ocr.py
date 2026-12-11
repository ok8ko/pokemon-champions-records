import ctypes
import io
import json
import os
import re
import threading
import time
from ctypes import wintypes
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

try:
    import cv2
except ImportError:
    cv2 = None

try:
    from cv2_enumerate_cameras import enumerate_cameras as _enum_cams
except ImportError:
    _enum_cams = None

try:
    import mss
except ImportError:
    mss = None

try:
    from rapidocr_onnxruntime import RapidOCR
except ImportError:
    RapidOCR = None


from opp_icon_matcher import (
    BATTLE_MSG_BOX,
    MODE_BANNER_BOX,
    OPP_SLOT_BOXES,
    OPP_TRAINER_BOX,
    YOUR_SLOT_BOXES,
    YOUR_TRAINER_BOX,
    detect_opponent_red_cards,
)


TYPE_ZH_MAP = {
    "normal": "一般", "fire": "火", "water": "水", "electric": "电", "grass": "草",
    "ice": "冰", "fighting": "格斗", "poison": "毒", "ground": "地面", "flying": "飞行",
    "psychic": "超能", "bug": "虫", "rock": "岩石", "ghost": "幽灵", "dragon": "龙",
    "dark": "恶", "steel": "钢", "fairy": "妖精",
    "一般": "一般", "火": "火", "水": "水", "电": "电", "草": "草", "冰": "冰",
    "格斗": "格斗", "毒": "毒", "地面": "地面", "飞行": "飞行", "超能": "超能",
    "虫": "虫", "岩石": "岩石", "幽灵": "幽灵", "龙": "龙", "恶": "恶",
    "钢": "钢", "妖精": "妖精",
}


def normalize_text(s: str) -> str:
    if not s:
        return ""
    # Full-width to half-width for ASCII chars
    out = []
    for ch in s.strip().lower():
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            ch = chr(code - 0xFEE0)
        elif code == 0x3000:
            ch = " "
        out.append(ch)
    s2 = "".join(out)
    return re.sub(r"[^a-z0-9\u4e00-\u9fff\u3040-\u30ff]", "", s2)


# ---------- Windows Window & Monitor Discovery ----------

def list_windows() -> list[dict]:
    """Enumerate visible top-level Windows windows with valid dimensions."""
    if os.name != "nt":
        return []
    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

    results: list[dict] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def enum_cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w < 120 or h < 90:
            return True
        # Skip invisible cloaked windows or tiny overlays
        results.append({
            "hwnd": int(hwnd),
            "title": title,
            "left": int(rect.left),
            "top": int(rect.top),
            "width": int(w),
            "height": int(h),
        })
        return True

    user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
    results.sort(key=lambda x: x["title"].lower())
    return results


def get_window_rect(hwnd: int) -> dict | None:
    if os.name != "nt" or not hwnd:
        return None
    user32 = ctypes.windll.user32
    if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
        return None
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    if w < 60 or h < 60:
        return None
    return {"left": int(rect.left), "top": int(rect.top), "width": int(w), "height": int(h)}


def list_monitors() -> list[dict]:
    if mss is None:
        return []
    out = []
    with mss.mss() as sct:
        for idx, mon in enumerate(sct.monitors):
            if idx == 0:
                label = f"全部显示器拼接 ({mon['width']}×{mon['height']})"
            else:
                label = f"显示器 #{idx} ({mon['width']}×{mon['height']} @ {mon['left']},{mon['top']})"
            out.append({
                "index": idx,
                "label": label,
                "left": int(mon["left"]),
                "top": int(mon["top"]),
                "width": int(mon["width"]),
                "height": int(mon["height"]),
            })
    return out


VIRTUAL_CAM_KEYWORDS = (
    "virtual", "obs", "vcam", "droidcam", "iriun", "unity", "manycam",
    "broadcast", "splitcam", "prism", "snap", "epoccam", "camo", "虚拟",
)


def _is_virtual_cam(name: str, path: str) -> bool:
    nl = (name or "").lower()
    if any(k in nl for k in VIRTUAL_CAM_KEYWORDS):
        return True
    # DirectShow software/virtual cameras typically have an empty USB/PnP device path
    if not (path or "").strip():
        return True
    return False


def list_cameras(max_index: int = 8, active_camera: tuple[int, int, int] | None = None) -> list[dict]:
    """Enumerate all physical capture cards AND virtual cameras (e.g. OBS Virtual Camera) with real Windows friendly names."""
    if cv2 is None:
        return []
    cams: list[dict] = []
    active_idx = active_camera[0] if active_camera else None
    seen_indices: set[int] = set()

    if _enum_cams is not None and os.name == "nt":
        try:
            for cam in _enum_cams(cv2.CAP_DSHOW):
                idx = int(cam.index)
                if idx in seen_indices:
                    continue
                seen_indices.add(idx)
                name = (cam.name or f"视频设备 #{idx}").strip()
                is_virt = _is_virtual_cam(name, getattr(cam, "path", "") or "")
                prefix = "[虚拟设备]" if is_virt else "[硬件采集卡]"
                extra = ""
                w, h = 0, 0
                if active_idx is not None and idx == active_idx:
                    _, w, h = active_camera
                    extra = f" ({w}×{h} · 使用中)"
                cams.append({
                    "index": idx,
                    "name": name,
                    "is_virtual": is_virt,
                    "backend": "dshow",
                    "label": f"{prefix} #{idx} · {name}{extra}",
                    "width": w,
                    "height": h,
                })
        except Exception:
            pass

        # Also detect any MSMF-only virtual cameras not exposed via DirectShow
        try:
            dshow_names = {c["name"].lower() for c in cams}
            for cam in _enum_cams(cv2.CAP_MSMF):
                name = (cam.name or "").strip()
                if not name or name.lower() in dshow_names:
                    continue
                idx = int(cam.index)
                is_virt = _is_virtual_cam(name, getattr(cam, "path", "") or "")
                prefix = "[虚拟设备·MSMF]" if is_virt else "[硬件设备·MSMF]"
                cams.append({
                    "index": idx,
                    "name": name,
                    "is_virtual": is_virt,
                    "backend": "msmf",
                    "label": f"{prefix} #{idx} · {name}",
                    "width": 0,
                    "height": 0,
                })
        except Exception:
            pass

    if cams:
        # Sort: virtual devices & physical devices in clean index order
        cams.sort(key=lambda c: (0 if c["backend"] == "dshow" else 1, c["index"]))
        return cams

    # Fallback probing if cv2_enumerate_cameras is unavailable
    for idx in range(max_index):
        if active_idx is not None and idx == active_idx:
            _, w, h = active_camera
            cams.append({
                "index": idx,
                "name": f"视频设备 #{idx}",
                "is_virtual": False,
                "backend": "dshow",
                "label": f"视频设备 / 采集卡 #{idx} ({w}×{h} · 使用中)",
                "width": w,
                "height": h,
            })
            continue
        cap = cv2.VideoCapture(idx, cv2.CAP_DSHOW) if os.name == "nt" else cv2.VideoCapture(idx)
        if cap is not None and cap.isOpened():
            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            cams.append({
                "index": idx,
                "name": f"视频设备 #{idx}",
                "is_virtual": False,
                "backend": "dshow",
                "label": f"视频设备 / OBS 虚拟摄像头 #{idx} ({w}×{h})" if w else f"视频设备 / 采集卡 #{idx}",
                "width": w,
                "height": h,
            })
            cap.release()
    return cams


# ---------- Frame Capture ----------

DEFAULT_CAPTURE_WIDTH = 1920
DEFAULT_CAPTURE_HEIGHT = 1080


class FrameGrabber:
    """
    Captures RGB numpy arrays from a Window, Monitor, or Camera/Capture Card/OBS VirtualCam.
    Uses a continuous background reader thread for camera/capture cards to prevent DirectShow
    buffer stalls, keep latency near zero, and auto-reconnect on HDMI mode switches (e.g. Switch).
    """

    def __init__(self):
        self._cam_idx: int | None = None
        self._cam_size: tuple[int, int] = (DEFAULT_CAPTURE_WIDTH, DEFAULT_CAPTURE_HEIGHT)
        self._cam_thread: threading.Thread | None = None
        self._cam_stop = threading.Event()
        self._cam_frame_bgr: np.ndarray | None = None
        self._cam_frame_ts: float = 0.0
        self._cam_actual_size: tuple[int, int] = (0, 0)
        self._cam_error: str = ""
        self._lock = threading.Lock()

    def active_camera_info(self) -> tuple[int, int, int] | None:
        with self._lock:
            if self._cam_idx is not None and self._cam_thread is not None and self._cam_thread.is_alive():
                w, h = self._cam_actual_size
                return (self._cam_idx, w or self._cam_size[0], h or self._cam_size[1])
            return None

    def release_camera(self):
        t = None
        with self._lock:
            self._cam_stop.set()
            t = self._cam_thread
            self._cam_thread = None
            self._cam_idx = None
            self._cam_frame_bgr = None
            self._cam_frame_ts = 0.0
            self._cam_actual_size = (0, 0)
            self._cam_error = ""
        if t and t.is_alive():
            t.join(timeout=2.5)

    def _open_camera_capture(self, idx: int, req_w: int, req_h: int):
        """Try DirectShow + MJPG 1080p first, then DirectShow default, then MSMF fallback."""
        attempts = [
            (cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY, True),
            (cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY, False),
            (cv2.CAP_MSMF if os.name == "nt" else cv2.CAP_ANY, False),
        ]
        for backend, use_mjpg in attempts:
            cap = cv2.VideoCapture(idx, backend)
            if cap is None or not cap.isOpened():
                if cap is not None:
                    cap.release()
                continue
            try:
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                if use_mjpg:
                    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, req_w)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, req_h)
                cap.set(cv2.CAP_PROP_FPS, 30)
            except Exception:
                pass
            # Warm up & confirm at least one valid frame
            ok = False
            frame = None
            for _ in range(8):
                ok, frame = cap.read()
                if ok and frame is not None and frame.size > 0:
                    break
                time.sleep(0.05)
            if ok and frame is not None and frame.size > 0:
                return cap, frame
            cap.release()
        return None, None

    def _ensure_camera_pump(self, idx: int, req_size: tuple[int, int]):
        need_restart = False
        with self._lock:
            if (
                self._cam_thread is None
                or not self._cam_thread.is_alive()
                or self._cam_idx != idx
                or self._cam_size != req_size
            ):
                need_restart = True
        if not need_restart:
            return
        self.release_camera()
        with self._lock:
            self._cam_idx = idx
            self._cam_size = req_size
            self._cam_stop.clear()
            self._cam_error = ""
            self._cam_thread = threading.Thread(
                target=self._camera_pump_loop,
                args=(idx, req_size[0], req_size[1]),
                daemon=True,
                name=f"CamPump-{idx}",
            )
            self._cam_thread.start()

    def _camera_pump_loop(self, idx: int, req_w: int, req_h: int):
        cap = None
        fail_streak = 0
        try:
            while not self._cam_stop.is_set():
                if cap is None:
                    cap, first_frame = self._open_camera_capture(idx, req_w, req_h)
                    if cap is None:
                        with self._lock:
                            self._cam_error = f"无法打开视频设备 #{idx}（请确认未被其他软件独占，或尝试切换到其他编号）"
                        self._cam_stop.wait(1.0)
                        continue
                    fail_streak = 0
                    h, w = first_frame.shape[:2]
                    with self._lock:
                        self._cam_frame_bgr = first_frame
                        self._cam_frame_ts = time.monotonic()
                        self._cam_actual_size = (w, h)
                        self._cam_error = ""

                ok, frame = cap.read()
                if ok and frame is not None and frame.size > 0:
                    fail_streak = 0
                    h, w = frame.shape[:2]
                    with self._lock:
                        self._cam_frame_bgr = frame
                        self._cam_frame_ts = time.monotonic()
                        self._cam_actual_size = (w, h)
                        self._cam_error = ""
                    # Keep pace with 30-60 FPS capture cards without spinning CPU
                    time.sleep(0.002)
                else:
                    fail_streak += 1
                    if fail_streak >= 10:
                        # Auto-reconnect (handles Switch HDMI resolution/mode switch cleanly)
                        try:
                            cap.release()
                        except Exception:
                            pass
                        cap = None
                        with self._lock:
                            self._cam_error = f"视频设备 #{idx} 信号短暂中断，正在自动重连..."
                        self._cam_stop.wait(0.6)
                    else:
                        time.sleep(0.04)
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass

    def grab(
        self,
        source_type: str,
        source_id: int = 1,
        roi: list[float] | None = None,
        target_width: int = DEFAULT_CAPTURE_WIDTH,
        target_height: int = DEFAULT_CAPTURE_HEIGHT,
        force_resize: bool = True,
    ) -> np.ndarray | None:
        """Return an RGB uint8 numpy image (standardized to 1920x1080 by default), optionally cropped by normalized roi."""
        img_rgb: np.ndarray | None = None

        if source_type == "window":
            if mss is None:
                raise RuntimeError("未安装 mss，无法抓取窗口画面")
            rect = get_window_rect(int(source_id))
            if not rect:
                raise RuntimeError("目标窗口已关闭或最小化，请重新选择窗口")
            with mss.mss() as sct:
                raw = sct.grab(rect)
                arr = np.asarray(raw)  # BGRA
                img_rgb = arr[:, :, [2, 1, 0]].copy()

        elif source_type == "monitor":
            if mss is None:
                raise RuntimeError("未安装 mss，无法抓取屏幕画面")
            with mss.mss() as sct:
                idx = int(source_id)
                if idx < 0 or idx >= len(sct.monitors):
                    idx = 1 if len(sct.monitors) > 1 else 0
                raw = sct.grab(sct.monitors[idx])
                arr = np.asarray(raw)
                img_rgb = arr[:, :, [2, 1, 0]].copy()

        elif source_type == "camera":
            if cv2 is None:
                raise RuntimeError("未安装 opencv-python，无法读取采集卡/摄像头")
            idx = int(source_id)
            req_size = (int(target_width or DEFAULT_CAPTURE_WIDTH), int(target_height or DEFAULT_CAPTURE_HEIGHT))
            self._ensure_camera_pump(idx, req_size)

            # Wait up to 2.5s on initial open for first frame
            deadline = time.monotonic() + 2.5
            frame_bgr = None
            err = ""
            while time.monotonic() < deadline:
                with self._lock:
                    if self._cam_frame_bgr is not None and (time.monotonic() - self._cam_frame_ts) < 4.0:
                        frame_bgr = self._cam_frame_bgr.copy()
                        break
                    err = self._cam_error
                time.sleep(0.06)

            if frame_bgr is None:
                raise RuntimeError(err or f"无法从视频设备 #{idx} 读取画面（若已在 OBS 中打开采集卡，请改选 OBS 虚拟摄像头或 OBS 窗口）")
            img_rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        else:
            return None

        if img_rgb is not None and roi and len(roi) == 4:
            x, y, w, h = [float(v) for v in roi]
            if 0.0 <= x < 1.0 and 0.0 <= y < 1.0 and w > 0.05 and h > 0.05:
                H, W = img_rgb.shape[:2]
                x0 = max(0, min(W - 2, int(round(x * W))))
                y0 = max(0, min(H - 2, int(round(y * H))))
                x1 = max(x0 + 2, min(W, int(round((x + w) * W))))
                y1 = max(y0 + 2, min(H, int(round((y + h) * H))))
                img_rgb = img_rgb[y0:y1, x0:x1].copy()

        # Standardize full capture frame to 1920x1080 when force_resize is enabled
        if img_rgb is not None and force_resize and target_width > 0 and target_height > 0:
            H, W = img_rgb.shape[:2]
            if (W != target_width or H != target_height) and cv2 is not None:
                interp = cv2.INTER_AREA if W > target_width else cv2.INTER_LINEAR
                img_rgb = cv2.resize(img_rgb, (int(target_width), int(target_height)), interpolation=interp)

        return img_rgb


# ---------- Local OCR Engine ----------

class LocalOcrEngine:
    """
    Thread-safe wrapper around RapidOCR:
      - Primary Chinese+English engine (PP-OCRv4) for full battle frames
      - Dedicated Japanese+Kanji+ASCII engine (model/ocr_ja/japan_PP-OCRv4_rec_infer.onnx)
        for reading Japanese opponent trainer names (e.g. おーきど♀, おサルさる) and Japanese text!
    """

    def __init__(self, model_dir: Path | None = None):
        self._engine = None
        self._ja_engine = None
        self._lock = threading.Lock()
        self._init_error = ""
        self._ja_error = ""
        base_model = model_dir or (Path(__file__).resolve().parent / "model")
        self._ja_model_path = base_model / "ocr_ja" / "japan_PP-OCRv4_rec_infer.onnx"
        self._ja_dict_path = base_model / "ocr_ja" / "japan_dict.txt"

    def status(self) -> dict:
        return {
            "rapidocr_available": RapidOCR is not None,
            "japanese_ocr_available": self._ja_model_path.exists() and self._ja_dict_path.exists(),
            "opencv_available": cv2 is not None,
            "mss_available": mss is not None,
            "initialized": self._engine is not None,
            "ja_initialized": self._ja_engine is not None,
            "error": self._init_error,
        }

    def _ensure_loaded(self):
        if self._engine is not None:
            return self._engine
        with self._lock:
            if self._engine is not None:
                return self._engine
            if RapidOCR is None:
                self._init_error = "rapidocr-onnxruntime 未安装"
                raise RuntimeError(self._init_error)
            self._engine = RapidOCR()
            return self._engine

    def _ensure_ja_loaded(self):
        if self._ja_engine is not None:
            return self._ja_engine
        if not (self._ja_model_path.exists() and self._ja_dict_path.exists()):
            return None
        with self._lock:
            if self._ja_engine is not None:
                return self._ja_engine
            if RapidOCR is None:
                return None
            try:
                self._ja_engine = RapidOCR(
                    rec_model_path=str(self._ja_model_path),
                    rec_keys_path=str(self._ja_dict_path),
                )
            except Exception as exc:
                self._ja_error = str(exc)
                return None
            return self._ja_engine

    def recognize_nameplate(self, crop_rgb: np.ndarray) -> tuple[str, float, str]:
        """
        Read a single-line trainer nameplate (supporting Japanese Hiragana/Katakana/Kanji + Chinese + English).
        Runs both Chinese PP-OCRv4 and Japanese PP-OCRv4 rec-only (~12ms) and picks the best result.
        Returns (text, score, lang).
        """
        if crop_rgb is None or crop_rgb.size == 0:
            return "", 0.0, ""
        # Tightly crop around bright white nameplate text so blank left/right pink margins don't cause phantom chars
        r = crop_rgb[:, :, 0].astype(np.int16)
        g = crop_rgb[:, :, 1].astype(np.int16)
        b = crop_rgb[:, :, 2].astype(np.int16)
        white_fg = (r > 185) & (g > 165) & (b > 170)
        ys, xs = np.where(white_fg)
        work = crop_rgb
        if len(xs) >= 12:
            h0, w0 = crop_rgb.shape[:2]
            pad_x = max(6, int(w0 * 0.03))
            pad_y = max(4, int(h0 * 0.10))
            x0 = max(0, int(xs.min()) - pad_x)
            x1 = min(w0, int(xs.max()) + 1 + pad_x)
            y0 = max(0, int(ys.min()) - pad_y)
            y1 = min(h0, int(ys.max()) + 1 + pad_y)
            if (x1 - x0) >= 16 and (y1 - y0) >= 8:
                work = crop_rgb[y0:y1, x0:x1]
        # Upscale tightly-cropped nameplate cleanly for sharp kana dakuten/handakuten recognition
        h, w = work.shape[:2]
        if h < 48 and cv2 is not None:
            scale = max(2.0, 56.0 / max(1, h))
            work = cv2.resize(work, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_CUBIC)
        bgr = work[:, :, ::-1]

        ja_text, ja_score = "", 0.0
        ch_text, ch_score = "", 0.0

        ja_eng = self._ensure_ja_loaded()
        if ja_eng is not None:
            try:
                res, _ = ja_eng(bgr, use_det=False, use_cls=False, use_rec=True)
                if res and res[0]:
                    ja_text = str(res[0][0] or "").strip()
                    ja_score = float(res[0][1] or 0.0)
            except Exception:
                pass

        try:
            ch_eng = self._ensure_loaded()
            res, _ = ch_eng(bgr, use_det=False, use_cls=False, use_rec=True)
            if res and res[0]:
                ch_text = str(res[0][0] or "").strip()
                ch_score = float(res[0][1] or 0.0)
        except Exception:
            pass

        # If Japanese recognizer detected Hiragana/Katakana (ぁ-ん / ァ-ヶ / ー) with decent confidence, prefer Japanese!
        has_kana = bool(re.search(r"[\u3040-\u30ff]", ja_text))
        if has_kana and ja_score >= 0.58:
            return ja_text, round(ja_score, 3), "ja"
        if ja_text and ja_score >= ch_score + 0.08 and ja_score >= 0.65:
            return ja_text, round(ja_score, 3), "ja"
        if ch_text and ch_score >= 0.65:
            return ch_text, round(ch_score, 3), "zh"
        if ja_text and ja_score >= 0.60:
            return ja_text, round(ja_score, 3), "ja"
        return "", 0.0, ""

    def recognize(self, img_rgb: np.ndarray, max_width: int = DEFAULT_CAPTURE_WIDTH) -> list[dict]:
        """Run OCR on RGB image and return boxes normalized to [0, 1]."""
        engine = self._ensure_loaded()
        H, W = img_rgb.shape[:2]
        work = img_rgb
        if W > max_width and cv2 is not None:
            scale = max_width / float(W)
            work = cv2.resize(img_rgb, (max_width, max(1, int(H * scale))), interpolation=cv2.INTER_LINEAR)
        wH, wW = work.shape[:2]

        # RapidOCR accepts BGR or RGB numpy arrays; convert to BGR for consistency with cv2
        inp = work[:, :, ::-1] if work.ndim == 3 else work
        result, _elapse = engine(inp)
        if not result:
            return []

        items = []
        for entry in result:
            if not entry or len(entry) < 3:
                continue
            box, text, score = entry[0], str(entry[1] or "").strip(), float(entry[2] or 0.0)
            if not text or score < 0.45:
                continue
            xs = [float(pt[0]) / wW for pt in box]
            ys = [float(pt[1]) / wH for pt in box]
            x0, x1 = max(0.0, min(xs)), min(1.0, max(xs))
            y0, y1 = max(0.0, min(ys)), min(1.0, max(ys))
            items.append({
                "text": text,
                "score": round(score, 3),
                "bbox": [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)],
                "cx": round((x0 + x1) * 0.5, 4),
                "cy": round((y0 + y1) * 0.5, 4),
            })
        items.sort(key=lambda it: (round(it["cy"], 2), it["cx"]))
        return items


# ---------- Pokémon Battle Text & Layout Parser ----------

class PokemonBattleParser:
    """Maps noisy OCR detections into structured Pokémon names, moves, items, abilities, ratings, and battle events."""

    def __init__(self, pokedex_path: Path):
        self.pokemon_list: list[dict] = []
        self.moves_list: list[dict] = []
        self.abilities_list: list[dict] = []
        self.items_list: list[dict] = []

        # Normalized key -> canonical Zh name
        self.poke_exact: dict[str, str] = {}
        self.move_exact: dict[str, str] = {}
        self.ability_exact: dict[str, str] = {}
        self.item_exact: dict[str, str] = {}

        # Substring search lists sorted longest-first to prefer Mega / regional forms over base names
        self.poke_terms: list[tuple[str, str]] = []
        self.move_terms: list[tuple[str, str]] = []
        self.ability_terms: list[tuple[str, str]] = []
        self.item_terms: list[tuple[str, str]] = []

        self._load(pokedex_path)

    def _load(self, path: Path):
        if not path.exists():
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        self.pokemon_list = data.get("pokemon") or []
        self.moves_list = data.get("moves") or []
        self.abilities_list = data.get("abilities") or []
        self.items_list = data.get("items") or []

        def index_group(entries, exact_map, term_list, min_len=2):
            seen = set()
            for item in entries:
                zh = (item.get("nameZh") or item.get("name") or "").strip()
                if not zh:
                    continue
                aliases = [zh, item.get("name") or "", item.get("nameJa") or ""]
                # Add stripped form aliases e.g. "超级喷火龙Y" for "超级喷火龙Ｙ"
                for a in list(aliases):
                    if "(" in a:
                        aliases.append(a.split("(", 1)[0].strip())
                    if "（" in a:
                        aliases.append(a.split("（", 1)[0].strip())
                for alias in aliases:
                    nk = normalize_text(alias)
                    if len(nk) < min_len:
                        continue
                    if nk not in exact_map:
                        exact_map[nk] = zh
                    if nk not in seen:
                        seen.add(nk)
                        term_list.append((nk, zh))
            term_list.sort(key=lambda kv: len(kv[0]), reverse=True)

        index_group(self.pokemon_list, self.poke_exact, self.poke_terms, min_len=2)
        index_group(self.moves_list, self.move_exact, self.move_terms, min_len=2)
        index_group(self.abilities_list, self.ability_exact, self.ability_terms, min_len=2)
        index_group(self.items_list, self.item_exact, self.item_terms, min_len=2)

    def match_pokemon(self, raw_text: str, allow_fuzzy: bool = True) -> str | None:
        nk = normalize_text(raw_text)
        if len(nk) < 2:
            return None
        if nk in self.poke_exact:
            return self.poke_exact[nk]
        # Substring match (prefer longest term e.g. 超级喷火龙Y over 喷火龙)
        for term, zh in self.poke_terms:
            if len(term) >= 2 and term in nk:
                # Guard against 2-char ascii accidental matches inside long English words
                if term.isascii() and len(term) < 4:
                    continue
                return zh
        if not allow_fuzzy or len(nk) > 16:
            return None
        # Fuzzy match for short nameplate strings (handles 1-char OCR typo like 烈咬陆沙 -> 烈咬陆鲨)
        best_zh = None
        best_ratio = 0.0
        for term, zh in self.poke_terms:
            if abs(len(term) - len(nk)) > 2:
                continue
            if term.isascii() != nk.isascii():
                continue
            r = SequenceMatcher(None, nk, term).ratio()
            if r > best_ratio:
                best_ratio = r
                best_zh = zh
        threshold = 0.72 if len(nk) >= 3 else 0.85
        return best_zh if best_ratio >= threshold else None

    def find_all_in_text(self, raw_text: str, term_list: list[tuple[str, str]]) -> list[str]:
        nk = normalize_text(raw_text)
        if len(nk) < 2:
            return []
        found = []
        masked = nk
        for term, zh in term_list:
            if term.isascii() and len(term) < 4:
                continue
            if term in masked:
                if zh not in found:
                    found.append(zh)
                masked = masked.replace(term, " " * len(term))
        return found

    def analyze_frame(
        self,
        ocr_items: list[dict],
        layout_split_x: float = 0.5,
        red_card_count: int = 0,
        your_name: str = "",
        opp_name_known: str = "",
    ) -> dict:
        """
        Interpret OCR detections from a 1920x1080 Pokémon Champions frame into structured battle signals:
        - scene_hint: 'team_preview' | 'in_battle' | 'result_win' | 'result_lose' | 'result_draw' | 'post_battle' | 'rating' | 'unknown'
        - detected_format: 'single' | 'double' | ''
        - your_name / opponent_name
        - your_candidates / your_items / opp_candidates
        - messages (joined multi-line subtitle box + side ability banners)
        - ratings
        """
        all_text = " ".join(it["text"] for it in ocr_items)
        all_lower = all_text.lower()
        # Compact joined text without spaces for reliable Chinese phrase matching across 2-line banners
        compact_text = "".join(it["text"].strip() for it in ocr_items)
        compact_lower = compact_text.lower()

        # 1. Detect Battle Format from top mode banner / prompt
        detected_format = ""
        if any(k in all_lower for k in ["双打对战", "请选出4只", "选出4只", "double battle", "doubles"]):
            detected_format = "double"
        elif any(k in all_lower for k in ["单打对战", "请选出3只", "选出3只", "single battle", "singles"]):
            detected_format = "single"

        # 2. Subject-aware Win / Lose / Draw detection (check LOSE & surrender FIRST so "对方获得了胜利" NEVER triggers win!)
        result_hint = None
        yn_low = (your_name or "").strip().lower()
        on_low = (opp_name_known or "").strip().lower()

        opp_surrender_kw = [
            "对手选择了投降", "对方选择了投降", "对手投降", "对方投降", "对手已投降", "对方已投降",
            "对手放弃了", "对方放弃了", "opponent forfeited", "opponent surrendered",
        ]
        opp_won_kw = [
            "对手获得了胜利", "对方获得了胜利", "对手取得了胜利", "对方取得了胜利",
            "对手获得胜利", "对方获得胜利", "对手取得胜利", "对方取得胜利",
            "对手获胜", "对方获胜", "对手胜利", "对方胜利", "对手胜出", "对方胜出",
        ]
        your_lose_kw = [
            "输给了", "败给了", "眼前一黑", "败北", "你输了", "我方败北", "输了", "败阵", "失败", "战败",
            "你选择了投降", "已选择了投降", "选择了投降", "放弃了这场对战", "你放弃了",
            "defeat", "you lose", "lose!", "はいぼく", "負け", "まけ",
        ]
        your_win_kw = [
            "你获得了胜利", "你取得了胜利", "我方获得了胜利", "我方取得了胜利", "我方获胜", "我方胜利",
            "战胜了", "打败了", "赢得了", "你赢了", "赢了",
            "victory", "you win", "win!", "しょうり", "勝ち", "かち",
        ]
        draw_kw = ["平局", "打成平手", "draw", "ひきわけ"]

        # Check explicit subject-matched phrases first
        if any(k in compact_lower for k in opp_surrender_kw):
            result_hint = "win"
        elif any(k in compact_lower for k in opp_won_kw):
            result_hint = "lose"
        elif on_low and len(on_low) >= 2 and any(f"{on_low}{s}" in compact_lower for s in ["获得了胜利", "取得了胜利", "获得胜利", "获胜", "胜出", "胜利"]):
            result_hint = "lose"
        elif yn_low and len(yn_low) >= 2 and any(f"{yn_low}{s}" in compact_lower for s in ["选择了投降", "投降", "放弃"]):
            result_hint = "lose"
        elif yn_low and len(yn_low) >= 2 and any(f"{yn_low}{s}" in compact_lower for s in ["获得了胜利", "取得了胜利", "获得胜利", "获胜", "胜出", "胜利"]):
            result_hint = "win"
        elif any(k in compact_lower for k in your_lose_kw):
            result_hint = "lose"
        elif any(k in compact_lower for k in your_win_kw):
            result_hint = "win"
        elif any(k in compact_lower for k in draw_kw):
            result_hint = "draw"
        else:
            # Handle standalone big banner "胜利" / "胜利！" / "获胜" ONLY when no "对手/对方/投降" appears on screen
            if not any(b in compact_lower for b in ["对手", "对方", "投降", "放弃"]):
                for it in ocr_items:
                    t_clean = it["text"].strip().rstrip("！!。.")
                    if t_clean in ("胜利", "获胜", "胜出", "WIN", "VICTORY"):
                        result_hint = "win"
                        break
                    if t_clean in ("失败", "败北", "战败", "LOSE", "DEFEAT"):
                        result_hint = "lose"
                        break

        # Post-battle lobby screen in Pokémon Champions: "结束对战" + "继续对战" / "组建队伍"
        post_battle_hits = sum(
            1 for k in ["结束对战", "继续对战", "组建队伍", "退出对战", "返回大厅", "对战结果", "下一场对战", "end battle", "continue battle", "rematch"]
            if k in all_lower
        )
        is_post_battle_menu = (post_battle_hits >= 2) or ("结束对战" in all_lower and "继续对战" in all_lower)

        # 3. Detect Rating numbers
        ratings = []
        for it in ocr_items:
            txt = it["text"]
            for m in re.finditer(r"(?:rating|rate|评分|积分|分数|段位|レート|r[:：\s])\s*[:：]?\s*(\d{3,4}(?:\.\d{1,2})?)", txt, re.I):
                val = float(m.group(1))
                if 800 <= val <= 3500:
                    ratings.append({"value": val, "cx": it["cx"], "cy": it["cy"], "text": txt})
            if any(k in all_lower for k in ["rating", "积分", "评分", "レート", "rank", "级别对战"]):
                for m in re.finditer(r"\b(1\d{3}(?:\.\d{1,2})?|2\d{3}(?:\.\d{1,2})?)\b", txt):
                    val = float(m.group(1))
                    if 1000 <= val <= 2800 and not any(abs(r["value"] - val) < 0.01 for r in ratings):
                        ratings.append({"value": val, "cx": it["cx"], "cy": it["cy"], "text": txt})

        # 4. Determine scene type FIRST before assigning Pokémon boxes
        # NOTE: Do NOT include "自由对战"/"单打对战"/"双打对战" in preview_kw because those stay on post-battle & lobby screens!
        preview_kw = [
            "请选出", "要上场战斗", "选择完毕", "显示能力", "队伍预览", "team preview",
            "バトルチーム", "選出", "正在等待",
        ]
        battle_msg_kw = [
            "使出了", "使用了", "used", "倒下了", "fainted", "收回了", "去吧", "发动了",
            "效果拔群", "效果不好", "触发", "派出了", "换上了", "太晶", "超级进化",
            "mega evolved", "sent out", "withdrew",
        ]
        battle_hud_kw = ["回合", "turn", "hp"]

        is_preview_scene = (not is_post_battle_menu) and ((red_card_count >= 4) or any(k in all_lower for k in preview_kw))
        has_battle_msg_kw = any(k in all_lower for k in battle_msg_kw)
        is_battle_scene = (not is_post_battle_menu) and (not is_preview_scene) and (has_battle_msg_kw or any(k in all_lower for k in battle_hud_kw))

        # 5. Detect Your Trainer Name & Opponent Name (strictly ignore UI words, VP currency, HP %, timers, pure numbers)
        def is_valid_trainer_name(cand: str) -> bool:
            c = cand.strip()
            if len(c) < 2 or len(c) > 20:
                return False
            cl = c.lower()
            bad_words = [
                "vp", "%", ":", "：", "hp", "lv", "0/3", "0/4", "对战", "选择", "正在等待", "显示能力",
                "command", "fight", "battle", "menu", "status", "info", "pokemon", "champions", "single", "double",
            ]
            if any(bad in cl for bad in bad_words):
                return False
            # Reject mostly-numeric strings like "7,902" or "1750.5"
            digits = sum(ch.isdigit() for ch in c)
            if digits >= max(2, len(c) - 1):
                return False
            if self.match_pokemon(c, allow_fuzzy=False):
                return False
            return True

        detected_your_name = ""
        opp_name = ""
        for it in ocr_items:
            t = it["text"].strip()
            cx, cy = it["cx"], it["cy"]
            if is_preview_scene and YOUR_TRAINER_BOX[0] - 0.03 <= cx <= YOUR_TRAINER_BOX[2] + 0.03 and YOUR_TRAINER_BOX[1] - 0.02 <= cy <= YOUR_TRAINER_BOX[3] + 0.02:
                if not detected_your_name and is_valid_trainer_name(t):
                    detected_your_name = t
            if is_preview_scene and red_card_count >= 4 and OPP_TRAINER_BOX[0] - 0.03 <= cx <= OPP_TRAINER_BOX[2] + 0.03 and OPP_TRAINER_BOX[1] - 0.02 <= cy <= OPP_TRAINER_BOX[3] + 0.02:
                if not opp_name and is_valid_trainer_name(t):
                    opp_name = t
            if not opp_name:
                m = re.search(r"(?:vs\.?|对手[:：]?)\s*([A-Za-z0-9_\-\u4e00-\u9fff\u3040-\u30ff]{2,20})", t, re.I)
                if m and is_valid_trainer_name(m.group(1)):
                    opp_name = m.group(1).strip()

        your_candidates: list[dict] = []
        your_items: dict[str, str] = {}
        opp_candidates: list[dict] = []
        message_lines: list[dict] = []
        battle_events: list[dict] = []

        if is_preview_scene:
            # Exact 1920x1080 Champions Team Preview extraction:
            # Left 6 slots [0.045..0.340]: read ALL 6 Pokémon names & held items cleanly (even slots 5 & 6 below y=0.66!)
            slot_names: dict[int, dict] = {}
            slot_items: dict[int, str] = {}

            for it in ocr_items:
                txt = it["text"]
                cx, cy = it["cx"], it["cy"]

                # Left 6 Your Team slots
                if 0.02 <= cx <= 0.36:
                    for idx, (x0, y0, x1, y1) in enumerate(YOUR_SLOT_BOXES):
                        if (y0 - 0.015) <= cy <= (y1 + 0.015):
                            sp = self.match_pokemon(txt, allow_fuzzy=True)
                            if sp and idx not in slot_names:
                                slot_names[idx] = {"slot": idx + 1, "species": sp, "cx": cx, "cy": cy, "score": it["score"], "raw": txt}
                            else:
                                found_its = self.find_all_in_text(txt, self.item_terms)
                                if found_its and idx not in slot_items:
                                    slot_items[idx] = found_its[0]
                            break
                # Right 6 Opponent slots (in case opponent text names exist, e.g. Showdown / synthetic)
                elif cx >= max(0.62, layout_split_x):
                    for idx, (x0, y0, x1, y1) in enumerate(OPP_SLOT_BOXES):
                        if (y0 - 0.015) <= cy <= (y1 + 0.015):
                            sp = self.match_pokemon(txt, allow_fuzzy=True)
                            if sp and not any(x["species"] == sp for x in opp_candidates):
                                opp_candidates.append({"slot": idx + 1, "species": sp, "cx": cx, "cy": cy, "score": it["score"], "raw": txt})
                            break

            for idx in sorted(slot_names.keys()):
                entry = slot_names[idx]
                your_candidates.append(entry)
                if idx in slot_items:
                    your_items[entry["species"]] = slot_items[idx]

        elif is_battle_scene:
            # Exact 1920x1080 In-Battle extraction:
            # 1) Collect all lines inside the bottom subtitle box (y >= 0.72) and JOIN them into a complete sentence!
            #    In Pokémon Champions, messages split across 2 lines: e.g. "对手的烈箭鹰使出了" + "过热！"
            subtitle_boxes = []
            hud_items = []
            for it in ocr_items:
                txt = it["text"].strip()
                tl = txt.lower()
                cx, cy = it["cx"], it["cy"]
                has_line_msg_kw = any(k in tl for k in battle_msg_kw)
                in_sub_box = (cy >= 0.72) and (0.06 <= cx <= 0.94)
                # Filter out bare move-selection menu buttons (right-side move buttons lack punctuation & action verbs)
                is_bare_move_button = (
                    not has_line_msg_kw
                    and not any(p in txt for p in ["！", "!", "。", "的", "了", "因为", "通过", "恢复", "撑住"])
                    and cx >= 0.52
                    and cy >= 0.62
                )
                if (has_line_msg_kw or in_sub_box) and not is_bare_move_button:
                    subtitle_boxes.append(it)
                else:
                    hud_items.append(it)

            if subtitle_boxes:
                subtitle_boxes.sort(key=lambda x: (round(x["cy"], 2), x["cx"]))
                message_lines = subtitle_boxes
                # Join lines into one full battle message sentence so subject ("对手的烈箭鹰使出了") & move ("过热！") combine!
                joined_msg = "".join(it["text"].strip() for it in subtitle_boxes)
                ev_joined = self._parse_battle_message(joined_msg)
                if ev_joined:
                    battle_events.append(ev_joined)
                else:
                    # Fallback: parse individual lines if joined text contained unrelated UI fragments
                    for it in subtitle_boxes:
                        ev = self._parse_battle_message(it["text"])
                        if ev:
                            battle_events.append(ev)

            # 2) Inspect HUD items for active Pokémon nameplates AND side Ability activation banners!
            for it in hud_items:
                txt = it["text"].strip()
                cx, cy = it["cx"], it["cy"]
                nk = normalize_text(txt)
                # Exact Ability popup banner on right side (opponent) or left side (yours) during battle
                if nk in self.ability_exact and 0.12 <= cy <= 0.68:
                    ab_zh = self.ability_exact[nk]
                    ab_side = "opp" if cx >= layout_split_x else "your"
                    battle_events.append({
                        "raw": f"{'对手' if ab_side == 'opp' else '己方'}特性发动：{ab_zh}",
                        "side": ab_side,
                        "species": "",
                        "move": "",
                        "item": "",
                        "ability": ab_zh,
                        "tera_type": "",
                        "fainted": False,
                        "switched": False,
                    })
                    continue

                sp = self.match_pokemon(txt, allow_fuzzy=True)
                if sp:
                    entry = {"species": sp, "cx": cx, "cy": cy, "score": it["score"], "raw": txt}
                    if cx < layout_split_x:
                        if not any(x["species"] == sp for x in your_candidates):
                            your_candidates.append(entry)
                    else:
                        if not any(x["species"] == sp for x in opp_candidates):
                            opp_candidates.append(entry)

        # 6. Final scene classification
        if result_hint:
            scene_hint = f"result_{result_hint}"
        elif is_post_battle_menu:
            scene_hint = "post_battle"
        elif is_preview_scene:
            scene_hint = "team_preview"
        elif is_battle_scene:
            scene_hint = "in_battle"
        elif ratings:
            scene_hint = "rating"
        else:
            scene_hint = "unknown"

        return {
            "scene_hint": scene_hint,
            "detected_format": detected_format,
            "result_hint": result_hint,
            "is_post_battle_menu": is_post_battle_menu,
            "your_candidates": your_candidates,
            "your_items": your_items,
            "opp_candidates": opp_candidates,
            "red_card_count": red_card_count,
            "ratings": ratings,
            "your_name": detected_your_name,
            "opponent_name": opp_name,
            "message_lines": [m["text"] for m in message_lines],
            "battle_events": battle_events,
        }

    def _parse_battle_message(self, text: str) -> dict | None:
        t = text.strip()
        if len(t) < 2:
            return None
        tl = t.lower()

        side = "unknown"
        if any(k in tl for k in ["对手的", "对方的", "敌方", "对手派出", "对方派出", "opposing", "foe", "相手の"]):
            side = "opp"
        elif any(k in tl for k in ["我方的", "己方", "去吧", "回来吧", "收回了", "go!", "come back"]):
            side = "your"
        elif "派出了" in tl:
            # In Chinese Pokémon, "XXX派出了YYY！" is always opponent sending out; player says "去吧！YYY！"
            side = "opp"

        pokes = self.find_all_in_text(t, self.poke_terms)
        species = pokes[0] if pokes else ""

        # Strip matched species name(s) before scanning moves/items/abilities so e.g. "超级喷火龙Y" won't match move "喷火"
        rest_text = t
        if species:
            sp_nk = normalize_text(species)
            for term, zh in self.poke_terms:
                if zh == species and term in normalize_text(rest_text):
                    # Remove case/width-insensitively on normalized copy
                    pass
            # Also extract clause after "使出了"/"使用了"/"used" for high-precision move matching
        move_clause = ""
        m_used = re.search(r"(?:使出了|使用了|used)\s*([^\n，。！!,.]+)", t, re.I)
        if m_used:
            move_clause = m_used.group(1)

        # Build stripped normalized text with species names masked out
        nk_full = normalize_text(t)
        nk_no_poke = nk_full
        for p_zh in pokes:
            for term, zh in self.poke_terms:
                if zh == p_zh and term in nk_no_poke:
                    nk_no_poke = nk_no_poke.replace(term, " ")

        moves = self.find_all_in_text(move_clause, self.move_terms) if move_clause else []
        if not moves:
            moves = self.find_all_in_text(nk_no_poke, self.move_terms)
        items = self.find_all_in_text(nk_no_poke, self.item_terms)
        abilities = self.find_all_in_text(nk_no_poke, self.ability_terms)

        move = moves[0] if moves else ""
        item = items[0] if items else ""
        ability = abilities[0] if abilities else ""

        tera_type = ""
        if any(k in tl for k in ["太晶", "terastall", "テラスタル"]):
            for k, zh in TYPE_ZH_MAP.items():
                if k in tl:
                    tera_type = zh
                    break

        fainted = any(k in tl for k in ["倒下了", "fainted", "失去战斗能力", "たおれた"])
        switched = any(k in tl for k in ["派出了", "换上了", "去吧", "收回了", "sent out", "withdrew", "くりだした"])
        used_move = bool(move) and any(k in tl for k in ["使出了", "使用了", "used", "の"])

        if not (move or item or ability or tera_type or fainted or switched):
            return None

        return {
            "raw": t,
            "side": side,
            "species": species,
            "move": move if (used_move or move) else "",
            "item": item,
            "ability": ability,
            "tera_type": tera_type,
            "fainted": fainted,
            "switched": switched,
        }


# ---------- Overlay Drawing for Live Preview ----------

def render_preview_jpeg(
    img_rgb: np.ndarray,
    ocr_items: list[dict],
    state_label: str = "",
    layout_split_x: float = 0.5,
    max_width: int = 1280,
    scene_hint: str = "unknown",
    opp_card_labels: list[str] | None = None,
    draw_boxes: bool = False,
) -> bytes:
    """Encode clean live preview JPEG (no intrusive partition frames; optional OCR text boxes when requested)."""
    H, W = img_rgb.shape[:2]
    if W > max_width:
        scale = max_width / float(W)
        pil_img = Image.fromarray(img_rgb).resize((max_width, max(1, int(H * scale))), Image.Resampling.BILINEAR)
    else:
        pil_img = Image.fromarray(img_rgb)

    if draw_boxes and ocr_items:
        draw = ImageDraw.Draw(pil_img)
        pW, pH = pil_img.size
        for it in ocr_items:
            b = it["bbox"]
            draw.rectangle([int(b[0] * pW), int(b[1] * pH), int(b[2] * pW), int(b[3] * pH)], outline=(56, 189, 248), width=1)

    buf = io.BytesIO()
    pil_img.save(buf, format="JPEG", quality=82)
    return buf.getvalue()
