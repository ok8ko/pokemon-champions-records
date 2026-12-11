import io
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import Image

from capture_ocr import (
    FrameGrabber,
    LocalOcrEngine,
    PokemonBattleParser,
    render_preview_jpeg,
)
from opp_icon_matcher import OpponentIconMatcher, crop_opponent_nameplate, detect_opponent_red_cards

STATE_LABELS_ZH = {
    "IDLE": "未启动",
    "WAITING_FOR_MATCH": "等待匹配 / 侦测战前分数",
    "TEAM_PREVIEW": "选人预览（正在锁定双方 6 只阵容）",
    "IN_BATTLE": "实时对战中（追踪出战与暴露配招）",
    "BATTLE_ENDING": "检测到结算画面（确认胜负中）",
    "COMMITTED": "已自动写入数据库",
}


class LiveBattleTracker:
    """
    6-state real-time OCR battle tracker:
      IDLE -> WAITING_FOR_MATCH -> TEAM_PREVIEW -> IN_BATTLE -> BATTLE_ENDING -> COMMITTED
    """

    def __init__(
        self,
        pokedex_path: Path,
        commit_callback: Callable[[dict], dict],
        match_callback: Callable[[list[str], str], dict],
        templates_dir: Path | None = None,
        icons_dir: Path | None = None,
    ):
        self.grabber = FrameGrabber()
        self.ocr = LocalOcrEngine()
        self.parser = PokemonBattleParser(pokedex_path)
        self.icon_matcher = OpponentIconMatcher(
            templates_dir=templates_dir or (pokedex_path.parent / "opp_templates"),
            pokedex_path=pokedex_path,
            icons_dir=icons_dir or (pokedex_path.parent.parent.parent / "宝可梦冠军助手V6" / "web" / "icons"),
            model_dir=pokedex_path.parent.parent / "model",
            dex_1025_path=pokedex_path.parent / "dex_1025.json",
        )
        self.commit_callback = commit_callback
        self.match_callback = match_callback

        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop_evt = threading.Event()

        # Config
        self.running = False
        self.source_type = "monitor"  # 'window' | 'monitor' | 'camera'
        self.source_id = 1
        self.battle_format = "single"
        self.interval_sec = 1.0 / 30.0  # Default 30 FPS (0.0333s)
        self.layout_split_x = 0.5
        self.capture_width = 1920
        self.capture_height = 1080
        self.force_resize = True
        self.roi: list[float] | None = None  # [x, y, w, h] normalized
        self.auto_commit = True
        self.auto_save_opponent_db = True

        # Live runtime state
        self.state = "IDLE"
        self.last_error = ""
        self.frame_count = 0
        self.last_ocr_ms = 0
        self.last_frame_size = [1920, 1080]
        self.last_frame_at = ""
        self.last_preview_jpeg: bytes = b""
        self.last_ocr_items: list[dict] = []
        self.last_scene_hint = "unknown"
        self.last_committed: dict | None = None

        # Current battle accumulator
        self._reset_session_locked(keep_state=True)

    def _reset_session_locked(self, keep_state: bool = False):
        if not keep_state:
            self.state = "WAITING_FOR_MATCH" if self.running else "IDLE"
        self.your_votes: Counter = Counter()
        self.opp_votes: Counter = Counter()
        self.your_team: list[str] = []
        self.your_items: dict[str, str] = {}
        self.opp_team: list[str] = []
        self.opp_slots: list[dict] = []  # 6 cropped crimson cards from Team Preview
        self._opp_slot_crops: dict[int, np.ndarray] = {}  # slot(1..6) -> raw RGB icon crop for 1-click learning
        self._opp_slot_votes: dict[int, dict[str, float]] = {}  # Multi-frame cumulative ViT score per slot
        self.your_selected: list[str] = []
        self.opp_selected: list[str] = []
        self.your_active = ""
        self.opp_active = ""
        self.your_fainted: set[str] = set()
        self.opp_fainted: set[str] = set()
        self.opp_revealed: dict[str, dict] = {}
        self.your_name = ""
        self.opponent_name = ""
        self.start_rating: float | None = None
        self.end_rating: float | None = None
        self.opponent_rating: float | None = None
        self.win_or_lose = "unknown"
        self.turns: list[dict] = []
        self.seen_messages: set[str] = set()
        self.live_log: list[dict] = []
        self.intel_match: dict = {"saved_matches": [], "past_battles": []}
        self._last_intel_key = ""
        self._result_confirm_count = 0
        self._pending_result = ""

    def _push_log_locked(self, level: str, text: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self.live_log.insert(0, {"time": ts, "level": level, "text": text})
        if len(self.live_log) > 60:
            self.live_log = self.live_log[:60]

    # ---------- Control API ----------

    def start(self, cfg: dict) -> dict:
        with self._lock:
            self.source_type = cfg.get("source_type") or self.source_type
            self.source_id = int(cfg.get("source_id", self.source_id))
            self.battle_format = cfg.get("battle_format") or self.battle_format
            self.interval_sec = max(1.0 / 30.0, min(5.0, float(cfg.get("interval_sec", self.interval_sec))))
            self.layout_split_x = max(0.2, min(0.8, float(cfg.get("layout_split_x", self.layout_split_x))))
            self.capture_width = int(cfg.get("capture_width", self.capture_width) or 1920)
            self.capture_height = int(cfg.get("capture_height", self.capture_height) or 1080)
            self.force_resize = bool(cfg.get("force_resize", self.force_resize))
            roi = cfg.get("roi")
            self.roi = [float(x) for x in roi] if isinstance(roi, list) and len(roi) == 4 else None
            self.auto_commit = bool(cfg.get("auto_commit", self.auto_commit))
            self.auto_save_opponent_db = bool(cfg.get("auto_save_opponent_db", self.auto_save_opponent_db))
            self.last_error = ""

            if not self.running:
                self.running = True
                self._stop_evt.clear()
                self._reset_session_locked(keep_state=True)
                self.state = "WAITING_FOR_MATCH"
                fps_txt = f"{round(1.0 / self.interval_sec)} 帧/秒" if self.interval_sec <= 0.25 else f"{self.interval_sec:.1f} 秒/帧"
                self._push_log_locked("info", f"已开启实时 OCR 监控（源：{self.source_type} #{self.source_id}，目标 {fps_txt}）")
                self._thread = threading.Thread(target=self._loop, daemon=True, name="LiveOcrLoop")
                self._thread.start()
            else:
                self._push_log_locked("info", "已更新实时采集配置")
        return self.get_status()

    def stop(self) -> dict:
        self._stop_evt.set()
        t = None
        with self._lock:
            self.running = False
            self.state = "IDLE"
            t = self._thread
            self._thread = None
            self._push_log_locked("info", "已停止实时监控")
        if t and t.is_alive():
            t.join(timeout=2.0)
        self.grabber.release_camera()
        return self.get_status()

    def reset_battle(self) -> dict:
        with self._lock:
            self._reset_session_locked(keep_state=False)
            self._push_log_locked("info", "已重置当前实时对局缓存，准备记录下一场")
        return self.get_status()

    def force_stage(self, stage: str) -> dict:
        if stage not in STATE_LABELS_ZH:
            raise ValueError(f"非法状态: {stage}")
        with self._lock:
            self.state = stage
            self._push_log_locked("info", f"手动切换阶段 → {STATE_LABELS_ZH[stage]}")
        return self.get_status()

    def update_config(self, cfg: dict) -> dict:
        with self._lock:
            if "roi" in cfg:
                roi = cfg["roi"]
                self.roi = [float(x) for x in roi] if isinstance(roi, list) and len(roi) == 4 else None
            if "layout_split_x" in cfg:
                self.layout_split_x = max(0.2, min(0.8, float(cfg["layout_split_x"])))
            if "auto_commit" in cfg:
                self.auto_commit = bool(cfg["auto_commit"])
            if "auto_save_opponent_db" in cfg:
                self.auto_save_opponent_db = bool(cfg["auto_save_opponent_db"])
            if "battle_format" in cfg:
                self.battle_format = cfg["battle_format"]
            if "interval_sec" in cfg:
                self.interval_sec = max(1.0 / 30.0, min(5.0, float(cfg["interval_sec"])))
            if "capture_width" in cfg:
                self.capture_width = int(cfg["capture_width"] or 1920)
            if "capture_height" in cfg:
                self.capture_height = int(cfg["capture_height"] or 1080)
            if "force_resize" in cfg:
                self.force_resize = bool(cfg["force_resize"])
        return self.get_status()

    def capture_once(self, cfg: dict | None = None) -> dict:
        """Grab a single frame right now and feed it into the OCR parser + state machine."""
        with self._lock:
            st = (cfg or {}).get("source_type", self.source_type)
            sid = int((cfg or {}).get("source_id", self.source_id))
            roi = (cfg or {}).get("roi", self.roi)
            split_x = float((cfg or {}).get("layout_split_x", self.layout_split_x))
            tw = int((cfg or {}).get("capture_width", self.capture_width) or 1920)
            th = int((cfg or {}).get("capture_height", self.capture_height) or 1080)
            fr = bool((cfg or {}).get("force_resize", self.force_resize))
        img_rgb = self.grabber.grab(st, sid, roi=roi, target_width=tw, target_height=th, force_resize=fr)
        if img_rgb is None:
            raise RuntimeError("未能捕获到画面")
        return self.process_rgb_frame(img_rgb, split_x=split_x)

    def process_image_bytes(self, raw_bytes: bytes, split_x: float | None = None) -> dict:
        """Analyze an uploaded/pasted screenshot (PNG/JPG/BMP/WebP) through the exact same OCR state machine."""
        pil = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
        img_rgb = np.asarray(pil)
        with self._lock:
            sx = split_x if split_x is not None else self.layout_split_x
            if self.state == "IDLE":
                self.state = "WAITING_FOR_MATCH"
        return self.process_rgb_frame(img_rgb, split_x=sx)

    def commit_now(self, override: dict | None = None) -> dict:
        """Commit currently captured live battle into SQLite (and Opponent Team DB if enabled)."""
        with self._lock:
            payload = self._build_commit_payload_locked(override or {})
            if not payload["your_team"] and not payload["opponent_team"]:
                raise RuntimeError("当前尚未识别到任何宝可梦，无法保存对局")
        saved = self.commit_callback(payload)
        with self._lock:
            self.last_committed = {
                "battle_id": saved.get("id"),
                "opponent_team_id": saved.get("saved_opponent_team_id"),
                "opponent_name": saved.get("opponent_name"),
                "win_or_lose": saved.get("win_or_lose"),
                "committed_at": datetime.now().strftime("%H:%M:%S"),
            }
            self.state = "COMMITTED"
            self._push_log_locked(
                "ok",
                f"已自动入库！对战 #{saved.get('id')}"
                + (f"，对手队伍已存入库 #{saved.get('saved_opponent_team_id')}" if saved.get("saved_opponent_team_id") else ""),
            )
            # Prepare clean slate for next match while keeping last_committed visible
            self._reset_session_locked(keep_state=True)
            self.state = "WAITING_FOR_MATCH" if self.running else "IDLE"
        return saved

    # ---------- Background Loop ----------

    def _loop(self):
        while not self._stop_evt.is_set():
            t0 = time.monotonic()
            try:
                with self._lock:
                    st = self.source_type
                    sid = self.source_id
                    roi = self.roi
                    sx = self.layout_split_x
                    interval = self.interval_sec
                    tw = self.capture_width
                    th = self.capture_height
                    fr = self.force_resize
                img_rgb = self.grabber.grab(st, sid, roi=roi, target_width=tw, target_height=th, force_resize=fr)
                if img_rgb is not None:
                    self.process_rgb_frame(img_rgb, split_x=sx)
            except Exception as exc:
                with self._lock:
                    self.last_error = str(exc)
                    self._push_log_locked("err", f"捕捉异常：{exc}")
            elapsed = time.monotonic() - t0
            wait_s = max(0.005, interval - elapsed)
            self._stop_evt.wait(wait_s)

    def grab_live_preview_jpeg(self, max_width: int = 1280) -> bytes:
        """Grab the latest raw frame directly for smooth 30 FPS MJPEG live preview without blocking on OCR."""
        with self._lock:
            if not self.running:
                return self.last_preview_jpeg
            st = self.source_type
            sid = self.source_id
            roi = self.roi
            tw = self.capture_width
            th = self.capture_height
            fr = self.force_resize
        try:
            img_rgb = self.grabber.grab(st, sid, roi=roi, target_width=tw, target_height=th, force_resize=fr)
            if img_rgb is not None:
                return render_preview_jpeg(img_rgb, [], max_width=max_width, draw_boxes=False)
        except Exception:
            pass
        with self._lock:
            return self.last_preview_jpeg

    def learn_opponent_slot(self, slot_num: int, species: str) -> dict:
        """Confirm/correct an opponent preview slot (1..6), save its 1080p red-card template, and refresh Intel Radar."""
        sp = (species or "").strip()
        if not (1 <= slot_num <= 6) or not sp:
            raise ValueError("槽位必须在 1~6 之间且宝可梦名不能为空")
        crop = None
        intel_mons: list[str] = []
        intel_fmt = "single"
        with self._lock:
            crop = self._opp_slot_crops.get(slot_num)
            # Ensure opp_team has at least slot_num entries or replace the slot cleanly
            while len(self.opp_slots) < 6:
                self.opp_slots.append({"slot": len(self.opp_slots) + 1, "species": "", "score": 0.0, "source": "manual", "candidates": [], "thumb": ""})
            self.opp_slots[slot_num - 1]["species"] = sp
            self.opp_slots[slot_num - 1]["score"] = 1.0
            self.opp_slots[slot_num - 1]["source"] = "manual"
            # Rebuild opp_team preserving slot order
            ordered = [s["species"] for s in self.opp_slots if s.get("species")]
            for extra in self.opp_team:
                if extra not in ordered and len(ordered) < 6:
                    ordered.append(extra)
            self.opp_team = ordered[:6]
            intel_mons = list(self.opp_team)
            intel_fmt = self.battle_format
            self._last_intel_key = "|".join(sorted(self.opp_team))
            self._push_log_locked("accent", f"已确认对手槽位 #{slot_num}：{sp}" + ("（已自动记忆红卡模板）" if crop is not None else ""))

        learn_res = {"learned_count": self.icon_matcher.learned_count()}
        if crop is not None:
            learn_res = self.icon_matcher.learn_template(sp, crop)

        if intel_mons:
            try:
                intel = self.match_callback(intel_mons, intel_fmt)
                with self._lock:
                    self.intel_match = intel
            except Exception:
                pass
        return {"ok": True, "learn": learn_res, "status": self.get_status()}

    # ---------- Core Frame -> State Machine Transition ----------

    def process_rgb_frame(self, img_rgb: np.ndarray, split_x: float = 0.5) -> dict:
        t0 = time.monotonic()
        fH, fW = img_rgb.shape[:2]
        red_cards = detect_opponent_red_cards(img_rgb)
        ocr_items = self.ocr.recognize(img_rgb, max_width=max(1920, self.capture_width))
        ocr_ms = int((time.monotonic() - t0) * 1000)
        with self._lock:
            yn = self.your_name
            on = self.opponent_name
        parsed = self.parser.analyze_frame(
            ocr_items,
            layout_split_x=split_x,
            red_card_count=red_cards,
            your_name=yn,
            opp_name_known=on,
        )

        # If we are in Team Preview and detect the 6 crimson opponent cards on the right:
        # 1) Run ViT-1025 batch classification on the 6 cards
        # 2) Run bilingual (Japanese PP-OCRv4 + Chinese PP-OCRv4) nameplate reader on the pink opponent trainer bar!
        opp_card_results = None
        ja_opp_name = ""
        ja_opp_lang = ""
        if parsed["scene_hint"] == "team_preview" and red_cards >= 4:
            opp_card_results = self.icon_matcher.analyze_opponent_cards(img_rgb)
            if not on:
                pill = crop_opponent_nameplate(img_rgb)
                if pill is not None and pill.size > 0:
                    nm, sc, lg = self.ocr.recognize_nameplate(pill)
                    if nm and len(nm) >= 2 and sc >= 0.58:
                        bad = ("vp", "%", ":", "：", "hp", "0/3", "0/4", "对战", "选择", "正在等待", "command")
                        if not any(b in nm.lower() for b in bad) and not self.parser.match_pokemon(nm, allow_fuzzy=False):
                            ja_opp_name = nm
                            ja_opp_lang = lg

        should_refresh_intel = False
        intel_mons: list[str] = []
        intel_fmt = "single"
        should_auto_commit = False

        with self._lock:
            self.frame_count += 1
            self.last_ocr_ms = ocr_ms
            self.last_frame_size = [int(fW), int(fH)]
            self.last_frame_at = datetime.now().strftime("%H:%M:%S")
            self.last_ocr_items = ocr_items
            self.last_scene_hint = parsed["scene_hint"]
            self.last_error = ""

            if parsed.get("detected_format") and parsed["detected_format"] != self.battle_format:
                self.battle_format = parsed["detected_format"]
                self._push_log_locked("info", f"自动识别对战规则：{'双打 6选4' if self.battle_format == 'double' else '单打 6选3'}")

            if parsed.get("your_name") and not self.your_name:
                self.your_name = parsed["your_name"]
            if ja_opp_name and not self.opponent_name:
                self.opponent_name = ja_opp_name
                lang_tag = "日文" if ja_opp_lang == "ja" else "中文/英文"
                self._push_log_locked("info", f"识别到对手昵称（{lang_tag}）：{self.opponent_name}")
            elif parsed["opponent_name"] and not self.opponent_name:
                self.opponent_name = parsed["opponent_name"]
                self._push_log_locked("info", f"识别到对手昵称：{self.opponent_name}")

            # Rating updates
            for r in parsed["ratings"]:
                val = r["value"]
                if r["cx"] >= split_x and self.state in ("TEAM_PREVIEW", "IN_BATTLE") and self.opponent_rating is None:
                    self.opponent_rating = val
                elif self.state in ("IDLE", "WAITING_FOR_MATCH", "TEAM_PREVIEW") and self.start_rating is None:
                    self.start_rating = val
                    self._push_log_locked("info", f"识别到战前 Rating：{val}")
                elif self.state in ("IN_BATTLE", "BATTLE_ENDING"):
                    if self.start_rating is None or abs(val - self.start_rating) >= 0.5:
                        self.end_rating = val

            scene = parsed["scene_hint"]

            # Store left-side held items detected in Team Preview
            for sp, it_name in (parsed.get("your_items") or {}).items():
                self.your_items[sp] = it_name

            # Vote & accumulate rosters ONLY when inside a real battle scene (prevents Box/Lobby pollution!)
            if scene in ("team_preview", "in_battle"):
                for cand in parsed["your_candidates"]:
                    sp = cand["species"]
                    self.your_votes[sp] += 1
                    if sp not in self.your_team and len(self.your_team) < 6:
                        self.your_team.append(sp)
                        item_note = f" @ {self.your_items[sp]}" if sp in self.your_items else ""
                        self._push_log_locked("info", f"识别我方宝可梦：{sp}{item_note}")

                for cand in parsed["opp_candidates"]:
                    sp = cand["species"]
                    self.opp_votes[sp] += 1
                    if sp not in self.opp_team and len(self.opp_team) < 6:
                        self.opp_team.append(sp)
                        self._push_log_locked("accent", f"识别对手宝可梦：{sp}")

            # Update 6 cropped crimson opponent cards with multi-frame ViT probability voting
            if opp_card_results:
                prev_manual = {s["slot"]: s for s in self.opp_slots if s.get("source") == "manual" and s.get("species")}
                new_slots = []
                for card in opp_card_results:
                    slot_no = card["slot"]
                    self._opp_slot_crops[slot_no] = card["icon_crop"]
                    if slot_no in prev_manual:
                        # Keep user's confirmed choice for this battle
                        kept = dict(prev_manual[slot_no])
                        kept["thumb"] = card["thumb"]
                        new_slots.append(kept)
                    else:
                        # Accumulate ViT / learned scores across preview frames to suppress 3D idle animation jitter
                        votes = self._opp_slot_votes.setdefault(slot_no, {})
                        for cand in card.get("candidates") or []:
                            sp_c = cand.get("species")
                            sc_c = float(cand.get("score") or 0.0)
                            if sp_c and sc_c >= 0.04:
                                w = 2.0 if cand.get("source") == "learned" else 1.0
                                votes[sp_c] = votes.get(sp_c, 0.0) + sc_c * w

                        best_sp = card["species"]
                        best_src = card["source"]
                        best_sc = card["score"]
                        if votes and card["source"] != "learned":
                            ranked = sorted(votes.items(), key=lambda kv: kv[1], reverse=True)
                            top_sp, top_sum = ranked[0]
                            # Accept multi-frame consensus once accumulated probability >= 0.14 (or single-frame auto-accept)
                            if top_sum >= 0.14 or best_sp:
                                best_sp = top_sp
                                if best_src in ("vit_low", "none"):
                                    best_src = "vit_model"

                        new_slots.append({
                            "slot": slot_no,
                            "species": best_sp,
                            "score": best_sc,
                            "source": best_src,
                            "candidates": card["candidates"],
                            "thumb": card["thumb"],
                        })
                self.opp_slots = new_slots

                # Sync opp_team cleanly from the 6 slot consensus (keeps slot order & allows multi-frame self-correction!)
                slot_species = [s["species"] for s in self.opp_slots if s.get("species")]
                if slot_species:
                    updated_team = list(dict.fromkeys(slot_species))
                    for extra in self.opp_team:
                        if extra not in updated_team and len(updated_team) < 6 and self.state == "IN_BATTLE":
                            updated_team.append(extra)
                    if updated_team != self.opp_team:
                        self.opp_team = updated_team[:6]
                        self._push_log_locked("accent", f"红卡多帧识别对手阵容：{' / '.join(self.opp_team)}")

            # State transitions
            if scene == "team_preview":
                if self.state in ("IDLE", "WAITING_FOR_MATCH"):
                    self.state = "TEAM_PREVIEW"
                    self._push_log_locked("info", f"进入【选人预览】阶段（检测到右侧 {red_cards} 张对手红卡），正在锁定双方 6 只阵容...")

            elif scene == "in_battle":
                if self.state in ("IDLE", "WAITING_FOR_MATCH", "TEAM_PREVIEW"):
                    self.state = "IN_BATTLE"
                    self._push_log_locked("info", "进入【实时对战中】阶段，开始追踪出战与暴露配招")

                # Track active & selected from HUD nameplates (when <=2 per side visible)
                max_pick = 4 if self.battle_format == "double" else 3
                if 1 <= len(parsed["your_candidates"]) <= 2:
                    for c in parsed["your_candidates"]:
                        sp = c["species"]
                        self.your_active = sp
                        if sp not in self.your_selected and len(self.your_selected) < max_pick:
                            self.your_selected.append(sp)
                if 1 <= len(parsed["opp_candidates"]) <= 2:
                    for c in parsed["opp_candidates"]:
                        sp = c["species"]
                        self.opp_active = sp
                        if sp not in self.opp_selected and len(self.opp_selected) < max_pick:
                            self.opp_selected.append(sp)

            # Parse battle log messages (moves, items, abilities, tera, faints)
            for ev in parsed["battle_events"]:
                raw_msg = ev["raw"]
                if raw_msg in self.seen_messages:
                    continue
                self.seen_messages.add(raw_msg)
                if self.state in ("IDLE", "WAITING_FOR_MATCH", "TEAM_PREVIEW"):
                    self.state = "IN_BATTLE"

                sp = ev["species"]
                side = ev["side"]
                if side == "unknown" and sp:
                    if sp in self.opp_team and sp not in self.your_team:
                        side = "opp"
                    elif sp in self.your_team and sp not in self.opp_team:
                        side = "your"
                    elif sp == self.opp_active:
                        side = "opp"

                if side == "opp":
                    target_sp = sp or self.opp_active
                    if target_sp:
                        self.opp_active = target_sp
                        if target_sp not in self.opp_team and len(self.opp_team) < 6:
                            self.opp_team.append(target_sp)
                        max_pick = 4 if self.battle_format == "double" else 3
                        if target_sp not in self.opp_selected and len(self.opp_selected) < max_pick:
                            self.opp_selected.append(target_sp)
                        if ev["fainted"]:
                            self.opp_fainted.add(target_sp)
                        rev = self.opp_revealed.setdefault(target_sp, {"item": "", "ability": "", "tera_type": "", "moves": []})
                        if ev["move"] and ev["move"] not in rev["moves"] and len(rev["moves"]) < 4:
                            rev["moves"].append(ev["move"])
                            self._push_log_locked("accent", f"记录对手配招：{target_sp} → {ev['move']}")
                        if ev["item"] and not rev["item"]:
                            rev["item"] = ev["item"]
                            self._push_log_locked("accent", f"记录对手道具：{target_sp} @ {ev['item']}")
                        if ev["ability"] and not rev["ability"]:
                            rev["ability"] = ev["ability"]
                            self._push_log_locked("accent", f"记录对手特性：{target_sp} ({ev['ability']})")
                        if ev["tera_type"] and not rev["tera_type"]:
                            rev["tera_type"] = ev["tera_type"]
                            self._push_log_locked("accent", f"记录对手太晶：{target_sp} 太晶·{ev['tera_type']}")
                elif side == "your" and sp:
                    self.your_active = sp
                    if ev["fainted"]:
                        self.your_fainted.add(sp)
                    max_pick = 4 if self.battle_format == "double" else 3
                    if sp not in self.your_selected and len(self.your_selected) < max_pick:
                        self.your_selected.append(sp)

                # Append to turns timeline
                self.turns.append({
                    "turn": len(self.turns) + 1,
                    "your_active": self.your_active,
                    "opp_active": self.opp_active,
                    "action": raw_msg,
                    "fainted": ("对手" if side == "opp" else "己方") if ev["fainted"] else "",
                })

            # Handle Win/Lose/Draw detection OR Post-Battle Menu ("结束对战 / 组建队伍 / 继续对战")
            has_roster = bool(self.your_team or self.opp_team)
            if parsed["result_hint"]:
                res = parsed["result_hint"]
                if self._pending_result == res:
                    self._result_confirm_count += 1
                else:
                    self._pending_result = res
                    self._result_confirm_count = 1
                self.win_or_lose = res
                self.state = "BATTLE_ENDING"
                self._push_log_locked("ok", f"检测到对局胜负：{res.upper()}（进入结算状态）")

                # Commit immediately on win/lose banner once we have battle roster (no longer misses brief 1-frame banners!)
                if self.auto_commit and has_roster:
                    should_auto_commit = True

            elif parsed.get("is_post_battle_menu") and self.state in ("IN_BATTLE", "BATTLE_ENDING") and has_roster:
                # Reached post-battle lobby ("结束对战 / 组建队伍 / 继续对战") after an active battle!
                if self.win_or_lose == "unknown":
                    inferred = self._infer_win_or_lose_locked()
                    if inferred != "unknown":
                        self.win_or_lose = inferred
                        self._push_log_locked("ok", f"根据击倒/分数变化自动推断胜负：{inferred.upper()}")
                self.state = "BATTLE_ENDING"
                self._push_log_locked("ok", "检测到战后界面（结束对战 / 继续对战），自动进入结算状态！")
                if self.auto_commit:
                    should_auto_commit = True

            # Check whether opponent team changed -> trigger live intelligence lookup
            intel_key = "|".join(sorted(self.opp_team))
            if self.opp_team and intel_key != self._last_intel_key:
                self._last_intel_key = intel_key
                should_refresh_intel = True
                intel_mons = list(self.opp_team)
                intel_fmt = self.battle_format

            # Render clean preview JPEG (no partition overlay boxes)
            self.last_preview_jpeg = render_preview_jpeg(
                img_rgb,
                ocr_items,
                state_label=self.state,
                layout_split_x=split_x,
                scene_hint=scene,
                draw_boxes=False,
            )

        if should_refresh_intel:
            try:
                intel = self.match_callback(intel_mons, intel_fmt)
                with self._lock:
                    self.intel_match = intel
                    sm_cnt = len(intel.get("saved_matches") or [])
                    pb_cnt = len(intel.get("past_battles") or [])
                    if sm_cnt or pb_cnt:
                        self._push_log_locked("accent", f"情报命中！匹配到 {sm_cnt} 套已存对手队伍、{pb_cnt} 场历史交手")
            except Exception:
                pass

        if should_auto_commit:
            try:
                self.commit_now()
            except Exception as exc:
                with self._lock:
                    self._push_log_locked("err", f"自动入库失败：{exc}")

        return self.get_status()

    def _infer_win_or_lose_locked(self) -> str:
        """Fallback win/lose inference from Rating delta or distinct fainted counts when banner flashed too briefly."""
        if self.start_rating is not None and self.end_rating is not None:
            if self.end_rating > self.start_rating + 0.1:
                return "win"
            if self.end_rating < self.start_rating - 0.1:
                return "lose"
        target_ko = 4 if self.battle_format == "double" else 3
        opp_ko = len(self.opp_fainted)
        your_ko = len(self.your_fainted)
        if opp_ko >= target_ko and your_ko < target_ko:
            return "win"
        if your_ko >= target_ko and opp_ko < target_ko:
            return "lose"
        if opp_ko > your_ko and opp_ko >= 2:
            return "win"
        if your_ko > opp_ko and your_ko >= 2:
            return "lose"
        return "unknown"

    def _build_commit_payload_locked(self, override: dict) -> dict:
        return {
            "battle_format": override.get("battle_format") or self.battle_format,
            "season": override.get("season") or "Season 9",
            "regulation": override.get("regulation") or "Regulation M-C",
            "win_or_lose": override.get("win_or_lose") or (self.win_or_lose if self.win_or_lose != "unknown" else "unknown"),
            "player_start_rating": override.get("player_start_rating", self.start_rating),
            "player_end_rating": override.get("player_end_rating", self.end_rating),
            "opponent_name": override.get("opponent_name") or self.opponent_name,
            "opponent_rating": override.get("opponent_rating", self.opponent_rating),
            "your_team": override.get("your_team") or list(self.your_team),
            "your_selected": override.get("your_selected") or list(self.your_selected),
            "opponent_team": override.get("opponent_team") or list(self.opp_team),
            "opponent_selected": override.get("opponent_selected") or list(self.opp_selected),
            "opponent_revealed": override.get("opponent_revealed") or dict(self.opp_revealed),
            "turns": override.get("turns") or list(self.turns),
            "tags": override.get("tags") or ["实时OCR捕捉"],
            "memo": override.get("memo") or f"由实时 OCR 状态机自动捕捉（共识别 {self.frame_count} 帧，记录 {len(self.turns)} 条战斗日志）。",
            "source_type": "live_ocr",
            "archetype": override.get("archetype") or "平衡",
            "save_opponent_to_db": override.get("save_opponent_to_db", self.auto_save_opponent_db),
        }

    def get_preview_jpeg(self) -> bytes:
        with self._lock:
            return self.last_preview_jpeg

    def get_status(self) -> dict:
        with self._lock:
            return {
                "running": self.running,
                "state": self.state,
                "state_label": STATE_LABELS_ZH.get(self.state, self.state),
                "source_type": self.source_type,
                "source_id": self.source_id,
                "battle_format": self.battle_format,
                "interval_sec": self.interval_sec,
                "layout_split_x": self.layout_split_x,
                "capture_width": self.capture_width,
                "capture_height": self.capture_height,
                "force_resize": self.force_resize,
                "last_frame_size": list(self.last_frame_size),
                "roi": self.roi,
                "auto_commit": self.auto_commit,
                "auto_save_opponent_db": self.auto_save_opponent_db,
                "engine": {**self.ocr.status(), "vit_model": self.icon_matcher.model_status()},
                "frame_count": self.frame_count,
                "last_ocr_ms": self.last_ocr_ms,
                "last_frame_at": self.last_frame_at,
                "last_scene_hint": self.last_scene_hint,
                "last_error": self.last_error,
                "has_preview": bool(self.last_preview_jpeg),
                "learned_templates": self.icon_matcher.learned_count(),
                "current": {
                    "opponent_name": self.opponent_name,
                    "start_rating": self.start_rating,
                    "end_rating": self.end_rating,
                    "opponent_rating": self.opponent_rating,
                    "win_or_lose": self.win_or_lose,
                    "your_team": list(self.your_team),
                    "your_items": dict(self.your_items),
                    "your_selected": list(self.your_selected),
                    "your_active": self.your_active,
                    "opponent_team": list(self.opp_team),
                    "opponent_slots": list(self.opp_slots),
                    "opponent_selected": list(self.opp_selected),
                    "opponent_active": self.opp_active,
                    "opponent_revealed": dict(self.opp_revealed),
                    "turns": list(self.turns[-20:]),
                },
                "ocr_items": list(self.last_ocr_items[:30]),
                "intel_match": self.intel_match,
                "live_log": list(self.live_log[:25]),
                "last_committed": self.last_committed,
            }
