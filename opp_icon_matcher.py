import base64
import io
import json
import re
import threading
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from vit_pokemon import LocalViTPokemonClassifier

# Exact 1920x1080 Pokemon Champions Team Preview slot coordinates (normalized [x0, y0, x1, y1])
# Calibrated directly from live Switch 2 1920x1080 capture.
SLOT_Y_RANGES = [
    (0.140, 0.250),
    (0.258, 0.366),
    (0.375, 0.483),
    (0.492, 0.600),
    (0.609, 0.717),
    (0.726, 0.834),
]

YOUR_SLOT_BOXES = [(0.044, y0, 0.328, y1) for (y0, y1) in SLOT_Y_RANGES]
OPP_SLOT_BOXES = [(0.804, y0, 0.967, y1) for (y0, y1) in SLOT_Y_RANGES]
OPP_ICON_SUB_X = (0.818, 0.910)  # Icon part inside opponent crimson card (excludes right type badges)

YOUR_TRAINER_BOX = (0.082, 0.080, 0.272, 0.134)
OPP_TRAINER_BOX = (0.798, 0.080, 0.967, 0.134)
MODE_BANNER_BOX = (0.395, 0.014, 0.605, 0.076)
BATTLE_MSG_BOX = (0.080, 0.780, 0.920, 0.960)


def _smart_center_square(card_rgb: np.ndarray) -> np.ndarray:
    """Center a tight ~1.15:1 square crop on the Pokémon foreground inside the left 66% of the crimson card."""
    H, W = card_rgb.shape[:2]
    if H < 16 or W < 16:
        return card_rgb
    search_w = max(16, int(W * 0.66))
    search = card_rgb[:, :search_w]
    r = search[:, :, 0].astype(np.int16)
    g = search[:, :, 1].astype(np.int16)
    b = search[:, :, 2].astype(np.int16)
    bg = (r > 95) & (g < 65) & ((r - g) > 55) & (b < 115)
    fg = ~bg
    xs = np.where(fg.sum(axis=0) >= max(3, int(H * 0.06)))[0]
    side = int(H * 1.15)
    if len(xs) >= 8:
        cx = int(round((int(xs.min()) + int(xs.max())) * 0.5))
    else:
        cx = int(W * 0.30)
    x0 = max(0, min(max(0, search_w - side), cx - side // 2))
    x1 = min(search_w, x0 + side)
    if x1 - x0 < 24:
        return card_rgb[:, :max(24, int(W * 0.56))]
    return card_rgb[:, x0:x1]


def _crop_norm(img_rgb: np.ndarray, box: tuple[float, float, float, float]) -> np.ndarray:
    H, W = img_rgb.shape[:2]
    x0 = max(0, min(W - 1, int(round(box[0] * W))))
    y0 = max(0, min(H - 1, int(round(box[1] * H))))
    x1 = max(x0 + 1, min(W, int(round(box[2] * W))))
    y1 = max(y0 + 1, min(H, int(round(box[3] * H))))
    return img_rgb[y0:y1, x0:x1]


def _find_dynamic_red_card_boxes(img_rgb: np.ndarray) -> list[tuple[float, float, float, float]]:
    """
    Dynamically locate the 6 crimson opponent cards on the right side (x: 0.76..0.98)
    so slight vertical capture offsets never catch the pink trainer name pill above Slot #1.
    """
    H, W = img_rgb.shape[:2]
    x_start = int(W * 0.76)
    x_end = int(W * 0.98)
    sub = img_rgb[:, x_start:x_end]
    r = sub[:, :, 0].astype(np.int16)
    g = sub[:, :, 1].astype(np.int16)
    b = sub[:, :, 2].astype(np.int16)
    # Crimson card body is darker saturated red/magenta (distinguishes from lighter pink trainer pill where g > 85)
    crimson = (r > 95) & (g < 65) & ((r - g) > 55) & (b < 115)

    # Horizontal projection to find vertical span of each card
    y_counts = crimson.sum(axis=1)
    min_w = int((x_end - x_start) * 0.25)
    raw_bands = []
    in_b = False
    s = 0
    for y in range(int(H * 0.12), int(H * 0.92)):
        if y_counts[y] >= min_w and not in_b:
            in_b = True
            s = y
        elif y_counts[y] < min_w and in_b:
            in_b = False
            raw_bands.append((s, y))
    if in_b:
        raw_bands.append((s, int(H * 0.92)))

    # Merge split bands ONLY if the combined height still fits inside a single card (<= 12.2% of H)
    merged = []
    for a, b_end in raw_bands:
        if merged and (a - merged[-1][1]) < int(H * 0.015) and (b_end - merged[-1][0]) <= int(H * 0.122):
            merged[-1] = (merged[-1][0], b_end)
        else:
            merged.append((a, b_end))

    # Keep bands whose height looks like a card (5%..14% of frame height)
    cards = [(a, b_end) for a, b_end in merged if int(H * 0.05) <= (b_end - a) <= int(H * 0.145)]
    if len(cards) < 4:
        return []

    # Compute tight x-bounds from crimson pixels across detected cards
    x_proj = np.zeros(x_end - x_start, dtype=np.int32)
    for a, b_end in cards:
        x_proj += crimson[a:b_end, :].sum(axis=0)
    xs = np.where(x_proj > max(10, int(x_proj.max() * 0.2)))[0]
    if len(xs) < 20:
        return []
    bx0 = (x_start + int(xs[0])) / float(W)
    bx1 = min(0.985, (x_start + int(xs[-1])) / float(W) + 0.03)

    # Fit regular 6-slot grid from the median card step if we found 4..6 cards
    if len(cards) == 6:
        return [(bx0, a / H, bx1, b_end / H) for a, b_end in cards]
    # Extrapolate 6 evenly spaced slots from the first detected card & typical card pitch (~0.117)
    heights = [b_end - a for a, b_end in cards]
    card_h = float(np.median(heights)) / H
    diffs = [(cards[i + 1][0] - cards[i][0]) / H for i in range(len(cards) - 1)]
    valid_diffs = [d for d in diffs if 0.095 <= d <= 0.14]
    step = float(np.median(valid_diffs)) if valid_diffs else 0.117
    top_y = cards[0][0] / H
    # If first detected card is below 0.23, anchor top_y back to slot 1
    while top_y - step >= 0.135 and len(cards) < 6:
        top_y -= step
    out = []
    for i in range(6):
        y0 = max(0.12, top_y + i * step)
        y1 = min(0.90, y0 + card_h)
        out.append((bx0, y0, bx1, y1))
    return out


def detect_opponent_red_cards(img_rgb: np.ndarray) -> int:
    """Count how many right-side crimson Champions preview cards are present."""
    boxes = _find_dynamic_red_card_boxes(img_rgb)
    if not boxes:
        return 0
    count = 0
    for box in boxes:
        crop = _crop_norm(img_rgb, box)
        if crop.size == 0:
            continue
        r = crop[:, :, 0].astype(np.int16)
        g = crop[:, :, 1].astype(np.int16)
        b = crop[:, :, 2].astype(np.int16)
        crimson = (r > 95) & (g < 65) & ((r - g) > 55) & (b < 115)
        if float(crimson.mean()) >= 0.25:
            count += 1
    return count


def crop_opponent_nameplate(img_rgb: np.ndarray) -> np.ndarray | None:
    """Dynamically crop the pink opponent trainer nameplate directly above Slot #1's crimson card."""
    boxes = _find_dynamic_red_card_boxes(img_rgb)
    if boxes:
        bx0, y0, bx1, _y1 = boxes[0]
        # Pink trainer pill sits immediately above Slot #1 (height ~0.048, gap ~0.008)
        ny0 = max(0.02, y0 - 0.054)
        ny1 = max(ny0 + 0.02, y0 - 0.008)
        # Slightly inset horizontally to skip rounded pink pill ends
        nx0 = max(0.72, bx0 + 0.006)
        nx1 = min(0.985, bx1 - 0.006)
        return _crop_norm(img_rgb, (nx0, ny0, nx1, ny1))
    return _crop_norm(img_rgb, OPP_TRAINER_BOX)


def _card_template_vector(rgb_crop: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Compact normalized Lab spatial vector + HSV histogram for Champions crimson-card template matching."""
    sz = 64
    small = cv2.resize(rgb_crop, (sz, sz), interpolation=cv2.INTER_AREA)
    # Mask out crimson background so foreground silhouette & colors dominate
    r = small[:, :, 0].astype(np.int16)
    g = small[:, :, 1].astype(np.int16)
    b = small[:, :, 2].astype(np.int16)
    bg = (r > 100) & (g < 65) & ((r - g) > 55) & (b < 115)
    fg_mask = (~bg).astype(np.uint8) * 255

    lab = cv2.cvtColor(small, cv2.COLOR_RGB2LAB).astype(np.float32)
    lab[fg_mask == 0] = 0.0
    spatial = cv2.resize(lab, (16, 16), interpolation=cv2.INTER_AREA).flatten()
    spatial = spatial / (np.linalg.norm(spatial) + 1e-6)

    hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
    hist = cv2.calcHist([hsv], [0, 1, 2], fg_mask, [12, 6, 4], [0, 180, 0, 256, 0, 256]).flatten()
    hist = hist / (np.linalg.norm(hist) + 1e-6)
    return spatial, hist


def _sprite_vector(rgba: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    alpha = rgba[:, :, 3]
    mask = alpha > 40
    ys, xs = np.where(mask)
    if len(xs) < 20:
        return None
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    sub_rgb = rgba[y0:y1, x0:x1, :3]
    sub_mask = (mask[y0:y1, x0:x1].astype(np.uint8)) * 255
    sz = 64
    r_rgb = cv2.resize(sub_rgb, (sz, sz), interpolation=cv2.INTER_AREA)
    r_mask = cv2.resize(sub_mask, (sz, sz), interpolation=cv2.INTER_NEAREST)

    lab = cv2.cvtColor(r_rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    lab[r_mask == 0] = 0.0
    spatial = cv2.resize(lab, (16, 16), interpolation=cv2.INTER_AREA).flatten()
    spatial = spatial / (np.linalg.norm(spatial) + 1e-6)

    hsv = cv2.cvtColor(r_rgb, cv2.COLOR_RGB2HSV)
    hist = cv2.calcHist([hsv], [0, 1, 2], r_mask, [12, 6, 4], [0, 180, 0, 256, 0, 256]).flatten()
    hist = hist / (np.linalg.norm(hist) + 1e-6)
    return spatial, hist


def encode_thumb_b64(rgb_crop: np.ndarray, max_w: int = 160) -> str:
    pil = Image.fromarray(rgb_crop)
    if pil.width > max_w:
        pil = pil.resize((max_w, max(1, int(pil.height * max_w / pil.width))), Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    pil.save(buf, format="JPEG", quality=82)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class OpponentIconMatcher:
    """
    Matches the 6 right-side opponent Pokémon cards in Pokémon Champions Team Preview:
      Tier 1: Self-learned Champions 1080p red-card templates (compared via ViT 768-dim deep embeddings when available)
      Tier 2: User's local ViT-Base-Patch16-224 1025-class classifier (model/model.safetensors -> ONNXRuntime)
      Tier 3: Local Pokémon sprite library fallback (only if ViT model unavailable)
    """

    def __init__(
        self,
        templates_dir: Path,
        pokedex_path: Path,
        icons_dir: Path,
        model_dir: Path | None = None,
        dex_1025_path: Path | None = None,
    ):
        self.templates_dir = templates_dir
        self.pokedex_path = pokedex_path
        self.icons_dir = icons_dir
        self.templates_dir.mkdir(parents=True, exist_ok=True)
        self._meta_path = self.templates_dir / "index.json"

        m_dir = model_dir or (pokedex_path.parent.parent / "model")
        d1025 = dex_1025_path or (pokedex_path.parent / "dex_1025.json")
        self.vit = LocalViTPokemonClassifier(model_dir=m_dir, dex_1025_path=d1025)

        self._lock = threading.Lock()
        self._learned: list[dict] = []  # [{"id", "species", "spatial", "hist", "emb"}]
        self._sprites_loaded = False
        self._sprites: list[dict] = []

        self._load_learned_templates()

    def model_status(self) -> dict:
        return self.vit.status()

    def _load_learned_templates(self):
        if not self._meta_path.exists():
            return
        try:
            meta = json.loads(self._meta_path.read_text(encoding="utf-8"))
        except Exception:
            return
        loaded = []
        crops_for_vit = []
        for entry in meta:
            fp = self.templates_dir / entry["file"]
            if not fp.exists():
                continue
            try:
                rgb = np.asarray(Image.open(fp).convert("RGB"))
                sp, hi = _card_template_vector(rgb)
                item = {"id": entry["file"], "species": entry["species"], "spatial": sp, "hist": hi, "emb": None}
                loaded.append(item)
                crops_for_vit.append((item, rgb))
            except Exception:
                continue
        if crops_for_vit and self.vit.is_available():
            try:
                preds = self.vit.predict_batch([rgb for _, rgb in crops_for_vit], top_k=1)
                for (item, _), pr in zip(crops_for_vit, preds):
                    item["emb"] = pr["embedding"]
            except Exception:
                pass
        with self._lock:
            self._learned = loaded

    def _ensure_sprites_loaded(self):
        if self._sprites_loaded:
            return
        with self._lock:
            if self._sprites_loaded:
                return
            self._sprites_loaded = True
            if not self.pokedex_path.exists() or not self.icons_dir.exists():
                return
            try:
                dex = json.loads(self.pokedex_path.read_text(encoding="utf-8"))
            except Exception:
                return
            seen = set()
            out = []
            for p in dex.get("pokemon") or []:
                ic = (p.get("icon") or "").replace("/icons/", "")
                if not ic or ic in seen:
                    continue
                fp = self.icons_dir / ic
                if not fp.exists():
                    continue
                seen.add(ic)
                try:
                    rgba = np.asarray(Image.open(fp).convert("RGBA"))
                    vec = _sprite_vector(rgba)
                    if vec is not None:
                        out.append({"species": p.get("nameZh") or p.get("name"), "spatial": vec[0], "hist": vec[1]})
                except Exception:
                    continue
            self._sprites = out

    def learn_template(self, species: str, rgb_icon_crop: np.ndarray) -> dict:
        """Save a confirmed 1080p Champions opponent icon crop as a reusable high-accuracy template."""
        sp_clean = (species or "").strip()
        if not sp_clean or rgb_icon_crop is None or rgb_icon_crop.size == 0:
            raise ValueError("无效的宝可梦名或裁剪图")

        safe_stem = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]", "_", sp_clean)
        # Keep up to 3 samples per species to cover lighting/animation variations
        meta = []
        if self._meta_path.exists():
            try:
                meta = json.loads(self._meta_path.read_text(encoding="utf-8"))
            except Exception:
                meta = []
        same_cnt = sum(1 for m in meta if m.get("species") == sp_clean)
        slot_num = (same_cnt % 3) + 1
        fname = f"tpl_{safe_stem}_{slot_num}.png"
        fpath = self.templates_dir / fname

        Image.fromarray(rgb_icon_crop).save(fpath, format="PNG")
        meta = [m for m in meta if m.get("file") != fname]
        meta.append({"file": fname, "species": sp_clean})
        self._meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

        sp_vec, hi_vec = _card_template_vector(rgb_icon_crop)
        emb_vec = None
        if self.vit.is_available():
            try:
                preds = self.vit.predict_batch([rgb_icon_crop], top_k=1)
                if preds:
                    emb_vec = preds[0]["embedding"]
            except Exception:
                pass
        with self._lock:
            self._learned = [x for x in self._learned if x["id"] != fname]
            self._learned.append({"id": fname, "species": sp_clean, "spatial": sp_vec, "hist": hi_vec, "emb": emb_vec})
            total = len(self._learned)

        return {"ok": True, "species": sp_clean, "file": fname, "learned_count": total}

    def learned_count(self) -> int:
        with self._lock:
            return len(self._learned)

    def match_slot_crop(self, rgb_icon_crop: np.ndarray) -> dict:
        """
        Match a single opponent card icon crop.
        Returns {"species": str (auto-accepted if high confidence), "score": float, "source": "learned"|"sprite"|"none", "candidates": [...]}
        """
        self._ensure_sprites_loaded()
        q_sp, q_hi = _card_template_vector(rgb_icon_crop)

        best_learned = []
        with self._lock:
            learned_snap = list(self._learned)
            sprites_snap = list(self._sprites)

        for item in learned_snap:
            sc = 0.65 * float(np.dot(q_sp, item["spatial"])) + 0.35 * float(np.dot(q_hi, item["hist"]))
            best_learned.append((sc, item["species"], "learned"))
        best_learned.sort(reverse=True)

        # If a self-learned Champions card template matches strongly (>= 0.84), auto-accept immediately!
        if best_learned and best_learned[0][0] >= 0.84:
            seen_sp = set()
            cands = []
            for sc, sp, src in best_learned:
                if sp not in seen_sp:
                    seen_sp.add(sp)
                    cands.append({"species": sp, "score": round(sc, 3), "source": src})
                if len(cands) >= 4:
                    break
            return {
                "species": cands[0]["species"],
                "score": cands[0]["score"],
                "source": "learned",
                "candidates": cands,
            }

        # Fallback: score against local sprite library to offer helpful top candidates
        sprite_scores = []
        for item in sprites_snap:
            sc = 0.45 * float(np.dot(q_sp, item["spatial"])) + 0.55 * float(np.dot(q_hi, item["hist"]))
            sprite_scores.append((sc, item["species"], "sprite"))
        sprite_scores.sort(reverse=True)

        merged = (best_learned[:2] + sprite_scores[:5])
        merged.sort(reverse=True)
        seen_sp = set()
        cands = []
        for sc, sp, src in merged:
            if sp not in seen_sp:
                seen_sp.add(sp)
                cands.append({"species": sp, "score": round(sc, 3), "source": src})
            if len(cands) >= 4:
                break

        # Only auto-fill from Tier-2 sprites if confidence is high (>= 0.62)
        auto_sp = cands[0]["species"] if (cands and cands[0]["score"] >= 0.62) else ""
        return {
            "species": auto_sp,
            "score": cands[0]["score"] if cands else 0.0,
            "source": cands[0]["source"] if auto_sp else "none",
            "candidates": cands,
        }

    def analyze_opponent_cards(self, img_rgb: np.ndarray) -> list[dict]:
        """Dynamically crop and classify all 6 right-side opponent crimson cards using the user's local ViT model."""
        boxes = _find_dynamic_red_card_boxes(img_rgb) or OPP_SLOT_BOXES
        full_cards = []
        icon_crops = []
        for idx, (bx0, y0, bx1, y1) in enumerate(boxes[:6]):
            full_card = _crop_norm(img_rgb, (bx0, y0, bx1, y1))
            # Keep the FULL icon area (0.04..0.64 of card width, excluding right type badges)
            # so wide Pokémon like 西狮海壬/快龙/猫鼬斩 never have tails/wings sliced off!
            icon_x0 = bx0 + (bx1 - bx0) * 0.04
            icon_x1 = bx0 + (bx1 - bx0) * 0.64
            icon_crop = _crop_norm(img_rgb, (icon_x0, y0 + 0.003, icon_x1, y1 - 0.003))
            full_cards.append(full_card)
            icon_crops.append(icon_crop)

        vit_preds = None
        if self.vit.is_available() and icon_crops:
            try:
                vit_preds = self.vit.predict_batch(icon_crops, top_k=4)
            except Exception:
                vit_preds = None

        with self._lock:
            learned_snap = list(self._learned)

        results = []
        for idx, (full_card, icon_crop) in enumerate(zip(full_cards, icon_crops)):
            vp = vit_preds[idx] if vit_preds else None
            chosen_sp = ""
            chosen_score = 0.0
            chosen_source = "none"
            cands = []

            # Tier 1: Self-learned Champions template match (prefer ViT 768-dim cosine similarity)
            best_learned = []
            if learned_snap:
                q_sp, q_hi = _card_template_vector(icon_crop)
                q_emb = vp["embedding"] if vp is not None else None
                for item in learned_snap:
                    if q_emb is not None and item.get("emb") is not None:
                        sc = float(np.dot(q_emb, item["emb"]))
                    else:
                        sc = 0.65 * float(np.dot(q_sp, item["spatial"])) + 0.35 * float(np.dot(q_hi, item["hist"]))
                    best_learned.append((sc, item["species"]))
                best_learned.sort(reverse=True)

            if best_learned and best_learned[0][0] >= 0.86:
                chosen_sp = best_learned[0][1]
                chosen_score = round(best_learned[0][0], 3)
                chosen_source = "learned"
                cands.append({"species": chosen_sp, "score": chosen_score, "source": "learned"})
                if vp:
                    for vc in vp["candidates"]:
                        if vc["species"] != chosen_sp and len(cands) < 4:
                            cands.append(vc)
            elif vp and vp["candidates"]:
                # Tier 2: Direct prediction from user's model/model.safetensors ViT-Base 1025-class classifier!
                cands = list(vp["candidates"])
                top1 = cands[0]
                top2_sc = cands[1]["score"] if len(cands) > 1 else 0.0
                # Auto-accept when confidence >= 0.10 OR clearly dominant (>= 0.08 and >= 2.2x runner-up)
                if top1["score"] >= 0.10 or (top1["score"] >= 0.08 and top1["score"] >= top2_sc * 2.2):
                    chosen_sp = top1["species"]
                    chosen_score = top1["score"]
                    chosen_source = "vit_model"
                else:
                    chosen_score = top1["score"]
                    chosen_source = "vit_low"
            else:
                # Tier 3: Fallback sprite matcher if ViT model is unavailable
                m = self.match_slot_crop(icon_crop)
                chosen_sp = m["species"]
                chosen_score = m["score"]
                chosen_source = m["source"]
                cands = m["candidates"]

            results.append({
                "slot": idx + 1,
                "species": chosen_sp,
                "score": chosen_score,
                "source": chosen_source,
                "candidates": cands,
                "thumb": encode_thumb_b64(full_card, max_w=170),
                "icon_crop": icon_crop,
            })
        return results
