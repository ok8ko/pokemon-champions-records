import json
import math
import struct
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

try:
    import onnx
    from onnx import TensorProto, helper, numpy_helper
except ImportError:
    onnx = None

try:
    import onnxruntime as ort
except ImportError:
    ort = None


def _read_safetensors(path: Path) -> dict[str, np.ndarray]:
    with open(path, "rb") as f:
        hlen = struct.unpack("<Q", f.read(8))[0]
        hdr = json.loads(f.read(hlen).decode("utf-8"))
        data_offset = 8 + hlen
        raw = f.read()
    tensors: dict[str, np.ndarray] = {}
    for k, meta in hdr.items():
        if k == "__metadata__":
            continue
        s, e = meta["data_offsets"]
        arr = np.frombuffer(raw[s:e], dtype=np.float32).reshape(meta["shape"]).copy()
        tensors[k] = arr
    return tensors


def build_vit_onnx(safetensors_path: Path, onnx_path: Path) -> Path:
    """
    Convert HuggingFace ViTForImageClassification model.safetensors directly into an
    optimized ONNX graph (outputs: logits [B, num_labels], embedding [B, hidden_size])
    using external weight storage (zero PyTorch dependency).
    """
    if onnx is None:
        raise RuntimeError("onnx 未安装，无法编译 ViT ONNX 模型")

    T = _read_safetensors(safetensors_path)
    num_labels, hidden = T["classifier.weight"].shape
    num_heads = 12
    head_dim = hidden // num_heads
    inv_sqrt_d = np.float32(1.0 / math.sqrt(head_dim))

    nodes = []
    inits = []

    def add_init(name: str, arr: np.ndarray):
        inits.append(numpy_helper.from_array(np.ascontiguousarray(arr), name=name))

    # Constants
    add_init("cls_token", T["vit.embeddings.cls_token"])  # [1, 1, 768]
    add_init("pos_emb", T["vit.embeddings.position_embeddings"])  # [1, 197, 768]
    add_init("patch_w", T["vit.embeddings.patch_embeddings.projection.weight"])  # [768, 3, 16, 16]
    add_init("patch_b", T["vit.embeddings.patch_embeddings.projection.bias"])  # [768]
    add_init("shape_b_768_196", np.array([0, hidden, 196], dtype=np.int64))
    add_init("shape_qkv", np.array([0, 197, num_heads, head_dim], dtype=np.int64))
    add_init("shape_ctx", np.array([0, 197, hidden], dtype=np.int64))
    add_init("scale_const", np.array(inv_sqrt_d, dtype=np.float32))
    add_init("ones_b_shape", np.array([1, 1], dtype=np.int64))
    add_init("idx_0", np.array([0], dtype=np.int64))

    # Patch embedding via Conv2d stride=16 kernel=16 -> [B, 768, 14, 14] -> Reshape [B, 768, 196] -> Transpose [B, 196, 768]
    nodes.append(helper.make_node("Conv", ["pixel_values", "patch_w", "patch_b"], ["patch_conv"], kernel_shape=[16, 16], strides=[16, 16]))
    nodes.append(helper.make_node("Reshape", ["patch_conv", "shape_b_768_196"], ["patch_flat"]))
    nodes.append(helper.make_node("Transpose", ["patch_flat"], ["patch_seq"], perm=[0, 2, 1]))

    # Expand cls_token to [B, 1, 768]
    nodes.append(helper.make_node("Shape", ["pixel_values"], ["pv_shape"]))
    nodes.append(helper.make_node("Gather", ["pv_shape", "idx_0"], ["batch_dim"], axis=0))
    nodes.append(helper.make_node("Concat", ["batch_dim", "ones_b_shape"], ["cls_target_shape"], axis=0))
    nodes.append(helper.make_node("Expand", ["cls_token", "cls_target_shape"], ["cls_exp"]))

    # Concat [cls, patches] + pos_emb -> [B, 197, 768]
    nodes.append(helper.make_node("Concat", ["cls_exp", "patch_seq"], ["emb_cat"], axis=1))
    nodes.append(helper.make_node("Add", ["emb_cat", "pos_emb"], ["x_0"]))

    x_name = "x_0"
    for i in range(12):
        p = f"vit.encoder.layer.{i}"
        ln1_w, ln1_b = f"l{i}_ln1_w", f"l{i}_ln1_b"
        add_init(ln1_w, T[f"{p}.layernorm_before.weight"])
        add_init(ln1_b, T[f"{p}.layernorm_before.bias"])
        h1 = f"l{i}_h1"
        nodes.append(helper.make_node("LayerNormalization", [x_name, ln1_w, ln1_b], [h1], axis=-1, epsilon=1e-12))

        for tag, key in [("q", "query"), ("k", "key"), ("v", "value")]:
            w_n, b_n = f"l{i}_{tag}_w", f"l{i}_{tag}_b"
            add_init(w_n, T[f"{p}.attention.attention.{key}.weight"].T)
            add_init(b_n, T[f"{p}.attention.attention.{key}.bias"])
            nodes.append(helper.make_node("MatMul", [h1, w_n], [f"l{i}_{tag}_mm"]))
            nodes.append(helper.make_node("Add", [f"l{i}_{tag}_mm", b_n], [f"l{i}_{tag}_lin"]))
            nodes.append(helper.make_node("Reshape", [f"l{i}_{tag}_lin", "shape_qkv"], [f"l{i}_{tag}_r"]))
            perm = [0, 2, 3, 1] if tag == "k" else [0, 2, 1, 3]
            nodes.append(helper.make_node("Transpose", [f"l{i}_{tag}_r"], [f"l{i}_{tag}"], perm=perm))

        nodes.append(helper.make_node("MatMul", [f"l{i}_q", f"l{i}_k"], [f"l{i}_scores"]))
        nodes.append(helper.make_node("Mul", [f"l{i}_scores", "scale_const"], [f"l{i}_scaled"]))
        nodes.append(helper.make_node("Softmax", [f"l{i}_scaled"], [f"l{i}_attn"], axis=-1))
        nodes.append(helper.make_node("MatMul", [f"l{i}_attn", f"l{i}_v"], [f"l{i}_ctx_t"]))
        nodes.append(helper.make_node("Transpose", [f"l{i}_ctx_t"], [f"l{i}_ctx_r"], perm=[0, 2, 1, 3]))
        nodes.append(helper.make_node("Reshape", [f"l{i}_ctx_r", "shape_ctx"], [f"l{i}_ctx"]))

        ow_n, ob_n = f"l{i}_out_w", f"l{i}_out_b"
        add_init(ow_n, T[f"{p}.attention.output.dense.weight"].T)
        add_init(ob_n, T[f"{p}.attention.output.dense.bias"])
        nodes.append(helper.make_node("MatMul", [f"l{i}_ctx", ow_n], [f"l{i}_out_mm"]))
        nodes.append(helper.make_node("Add", [f"l{i}_out_mm", ob_n], [f"l{i}_out"]))
        nodes.append(helper.make_node("Add", [x_name, f"l{i}_out"], [f"l{i}_res1"]))

        ln2_w, ln2_b = f"l{i}_ln2_w", f"l{i}_ln2_b"
        add_init(ln2_w, T[f"{p}.layernorm_after.weight"])
        add_init(ln2_b, T[f"{p}.layernorm_after.bias"])
        nodes.append(helper.make_node("LayerNormalization", [f"l{i}_res1", ln2_w, ln2_b], [f"l{i}_h2"], axis=-1, epsilon=1e-12))

        fw1, fb1 = f"l{i}_fc1_w", f"l{i}_fc1_b"
        add_init(fw1, T[f"{p}.intermediate.dense.weight"].T)
        add_init(fb1, T[f"{p}.intermediate.dense.bias"])
        nodes.append(helper.make_node("MatMul", [f"l{i}_h2", fw1], [f"l{i}_fc1_mm"]))
        nodes.append(helper.make_node("Add", [f"l{i}_fc1_mm", fb1], [f"l{i}_fc1"]))
        nodes.append(helper.make_node("Gelu", [f"l{i}_fc1"], [f"l{i}_gelu"]))

        fw2, fb2 = f"l{i}_fc2_w", f"l{i}_fc2_b"
        add_init(fw2, T[f"{p}.output.dense.weight"].T)
        add_init(fb2, T[f"{p}.output.dense.bias"])
        nodes.append(helper.make_node("MatMul", [f"l{i}_gelu", fw2], [f"l{i}_fc2_mm"]))
        nodes.append(helper.make_node("Add", [f"l{i}_fc2_mm", fb2], [f"l{i}_fc2"]))

        next_x = f"x_{i + 1}"
        nodes.append(helper.make_node("Add", [f"l{i}_res1", f"l{i}_fc2"], [next_x]))
        x_name = next_x

    # Final LayerNorm + Gather CLS token [B, 768] + Classifier [B, 1025]
    add_init("final_ln_w", T["vit.layernorm.weight"])
    add_init("final_ln_b", T["vit.layernorm.bias"])
    add_init("axis_1", np.array([1], dtype=np.int64))
    nodes.append(helper.make_node("LayerNormalization", [x_name, "final_ln_w", "final_ln_b"], ["x_norm"], axis=-1, epsilon=1e-12))
    nodes.append(helper.make_node("Gather", ["x_norm", "idx_0"], ["emb_3d"], axis=1))
    nodes.append(helper.make_node("Squeeze", ["emb_3d", "axis_1"], ["embedding"]))

    add_init("cls_w", T["classifier.weight"].T)
    add_init("cls_b", T["classifier.bias"])
    nodes.append(helper.make_node("MatMul", ["embedding", "cls_w"], ["logits_mm"]))
    nodes.append(helper.make_node("Add", ["logits_mm", "cls_b"], ["logits"]))

    graph = helper.make_graph(
        nodes,
        "ViTPokemonClassifier",
        [helper.make_tensor_value_info("pixel_values", TensorProto.FLOAT, ["batch", 3, 224, 224])],
        [
            helper.make_tensor_value_info("logits", TensorProto.FLOAT, ["batch", num_labels]),
            helper.make_tensor_value_info("embedding", TensorProto.FLOAT, ["batch", hidden]),
        ],
        initializer=inits,
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 20)])
    onnx_path.parent.mkdir(parents=True, exist_ok=True)
    onnx.save(model, str(onnx_path))
    return onnx_path


class LocalViTPokemonClassifier:
    """
    Runs the user's local model/model.safetensors (ViT-Base-Patch16-224, 1025 Pokémon classes)
    via ONNXRuntime for fast CPU batch inference, mapping class_id -> National Dex #1..1025 Chinese name.
    """

    def __init__(self, model_dir: Path, dex_1025_path: Path):
        self.model_dir = model_dir
        self.safetensors_path = model_dir / "model.safetensors"
        self.onnx_path = model_dir / "vit_pokemon.onnx"
        self.dex_1025_path = dex_1025_path

        self._lock = threading.Lock()
        self._session = None
        self._error = ""
        self._dex_map: dict[int, dict] = {}
        self._load_dex_map()

    def _load_dex_map(self):
        if not self.dex_1025_path.exists():
            return
        try:
            items = json.loads(self.dex_1025_path.read_text(encoding="utf-8"))
            self._dex_map = {int(x["dex"]): x for x in items}
        except Exception:
            self._dex_map = {}

    def is_available(self) -> bool:
        return (self.safetensors_path.exists() or self.onnx_path.exists()) and (ort is not None)

    def status(self) -> dict:
        return {
            "model_dir": str(self.model_dir),
            "safetensors_exists": self.safetensors_path.exists(),
            "onnx_ready": self.onnx_path.exists(),
            "loaded": self._session is not None,
            "num_classes": len(self._dex_map) or 1025,
            "error": self._error,
        }

    def _ensure_session(self):
        if self._session is not None:
            return self._session
        with self._lock:
            if self._session is not None:
                return self._session
            if ort is None:
                self._error = "onnxruntime 未安装"
                raise RuntimeError(self._error)
            if not self.onnx_path.exists():
                if not self.safetensors_path.exists():
                    self._error = f"未找到模型文件：{self.safetensors_path}"
                    raise RuntimeError(self._error)
                build_vit_onnx(self.safetensors_path, self.onnx_path)
            opts = ort.SessionOptions()
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            self._session = ort.InferenceSession(str(self.onnx_path), sess_options=opts, providers=["CPUExecutionProvider"])
            return self._session

    @staticmethod
    def preprocess_batch(rgb_crops: list[np.ndarray]) -> np.ndarray:
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(1, 1, 3)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(1, 1, 3)
        batch = []
        for crop in rgb_crops:
            im = Image.fromarray(crop).convert("RGB").resize((224, 224), Image.Resampling.BILINEAR)
            arr = (np.asarray(im, dtype=np.float32) / 255.0 - mean) / std
            batch.append(arr.transpose(2, 0, 1))
        return np.ascontiguousarray(np.stack(batch, axis=0), dtype=np.float32)

    @staticmethod
    def _softmax(x: np.ndarray) -> np.ndarray:
        m = x.max(axis=-1, keepdims=True)
        e = np.exp(x - m)
        return e / e.sum(axis=-1, keepdims=True)

    def predict_batch(self, rgb_crops: list[np.ndarray], top_k: int = 4) -> list[dict]:
        """Classify a batch of RGB Pokémon crops and return top_k Chinese predictions + L2-normalized 768-dim embedding."""
        if not rgb_crops:
            return []
        sess = self._ensure_session()
        px = self.preprocess_batch(rgb_crops)
        logits, embs = sess.run(["logits", "embedding"], {"pixel_values": px})
        logits = logits.reshape(len(rgb_crops), -1)
        embs = embs.reshape(len(rgb_crops), -1)
        probs = self._softmax(logits)

        out = []
        for i in range(len(rgb_crops)):
            p_row = probs[i]
            top_ids = np.argsort(p_row)[::-1][:top_k]
            cands = []
            for cid in top_ids:
                dex_id = int(cid) + 1
                info = self._dex_map.get(dex_id) or {}
                zh = info.get("zh") or info.get("en") or f"#{dex_id}"
                cands.append({
                    "dex": dex_id,
                    "species": zh,
                    "score": round(float(p_row[cid]), 4),
                    "source": "vit_model",
                })
            emb = embs[i].astype(np.float32)
            emb = emb / (np.linalg.norm(emb) + 1e-6)
            out.append({
                "top1": cands[0] if cands else None,
                "candidates": cands,
                "embedding": emb,
            })
        return out
