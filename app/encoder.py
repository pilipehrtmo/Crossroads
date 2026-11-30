"""MiniLM sentence embeddings without torch: ONNX Runtime + SentencePiece, CPU only.

Model: sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 as int8 ONNX, either as published by its Hugging Face
repository ("base") or fine-tuned on Crossroads skill pairs ("tuned"); MATCH_MODEL picks one (VARIANTS below). Files
are pinned and checked by SHA-256 (scripts/fetch_model.py).
Output is identical in method to sentence-transformers: mean pooling over real tokens (attention mask), then L2
normalisation, max 128 tokens. Every import is lazy, so the app runs without onnxruntime or the model file
(matching.py then falls back to plain skill coverage).

Tokenizer: the model's own sentencepiece.bpe.model, read with the `sentencepiece` library and mapped to the model's
ids exactly like transformers' XLMRobertaTokenizer (fairseq offset +1, unknown -> 3, <s> ... </s>, 128 tokens).
Not the `tokenizers` library: its in-memory form of this 250k-word vocabulary takes ~300 MB of RAM, which does not
fit Render's 512 MB next to the app and the model; sentencepiece needs ~70 MB. Same ids on 3,306 of 3,308 test texts
(the two others: a 600-letter run of one character, and literal "<s>"/"<mask>" typed by a user, which here stay text).
"""
import hashlib, json, os, threading, time

REPO = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
REVISION = "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"   # pinned: a new upload on the hub never changes production silently
_DATA = os.path.join(os.path.dirname(__file__), "..", "data")
SPM_SHA = "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865"
# Two models with the same architecture, tokenizer, pooling and memory profile. MATCH_MODEL picks one (default base). Each has its own files, checksums, self-check vector,
# id (stored next to every vector, so vectors of two models are never mixed) and decision rule (semantic.py).
VARIANTS = {
    "base": dict(
        # the int8 file the model's own Hugging Face repository publishes; scripts/fetch_model.py rewrites it with its weights
        # as ONNX external data (onnx==1.23.2, byte-for-byte reproducible) so ONNX Runtime memory-maps them (~44 MB of RAM)
        url=f"https://huggingface.co/{REPO}/resolve/{REVISION}/",
        files={"onnx/model_quint8_avx2.onnx": ("source.onnx", "98a01d88b7de996cdea58c32ca71208c09968d143798814b2ea09d3439dc334f"),
               "sentencepiece.bpe.model": ("sentencepiece.bpe.model", SPM_SHA)},
        runtime={"model.onnx": "1fab11813d5d7f1531898d12621c7681da63dcbb8869a80a1e0ea63b4142495f",
                 "model.onnx.data": "05d6021399207c3cb9acfa45cb39131730d20e98e47ecd75a6815716c2304894",
                 "sentencepiece.bpe.model": SPM_SHA},
        convert=True, model_id="minilm-l12-multi-q8@" + REVISION[:8], reference=os.path.join(_DATA, "minilm_reference.json"),
        t_cross=0.90, t_same=0.95, guards="all", fit_t=0.60),
    "tuned": dict(
        # fine-tuned on Crossroads skill pairs (scripts/train.py, data/eval/README.md), exported by scripts/export_onnx.py
        # already in the runtime format. Hosted as assets of a GitHub release of this repository (created by the team).
        url="https://github.com/pilipehrtmo/Crossroads/releases/download/minilm-skills-v1/",
        files={"model.onnx": ("model.onnx", "2b91f81e88568d76f0660107106e59b43ea0381686ee6ef0d42d10f9d87800d8"), "model.onnx.data": ("model.onnx.data", "378b42a218d1158b5691a747930945e9883c53b8020b7d41240a9b372b0f6be1"),
               "sentencepiece.bpe.model": ("sentencepiece.bpe.model", SPM_SHA)},
        runtime={"model.onnx": "2b91f81e88568d76f0660107106e59b43ea0381686ee6ef0d42d10f9d87800d8", "model.onnx.data": "378b42a218d1158b5691a747930945e9883c53b8020b7d41240a9b372b0f6be1", "sentencepiece.bpe.model": SPM_SHA},
        convert=False, model_id="crossroads-skills-minilm-v1-q8", reference=os.path.join(_DATA, "minilm_reference_tuned.json"),
        # chosen on dev only (data/eval/final_model.json): the 2k-pair checkpoint, minimal guards, dev precision >= 0.995.
        # NOT the default: on the frozen test set this rule gave precision 0.956 (floor 0.99), recall 0.686.
        t_cross=0.715, t_same=0.73, guards="min", fit_t=0.47),
}
# Default: base. The tuned model is better at every precision level on the frozen test set, but with the thresholds
# chosen on dev its test precision was 0.956, below the 0.99 floor (data/eval/README.md, Results). It is kept for the next
# round (a new test set is needed before it can be used); it is not used unless MATCH_MODEL=tuned.
VARIANT = os.getenv("MATCH_MODEL", "base").strip().lower()
if VARIANT not in VARIANTS: VARIANT = "base"
_V = VARIANTS[VARIANT]
FILES, RUNTIME, MODEL_ID, REFERENCE = _V["files"], _V["runtime"], _V["model_id"], _V["reference"]
DIM, MAX_TOKENS = 384, 128
BOS, EOS, UNK, OFFSET = 0, 2, 3, 1   # XLM-R ids: <s>, </s>, <unk>; sentencepiece id + 1 = model id
MODEL_DIR = os.getenv("MODEL_DIR", os.path.join(_DATA, "model", VARIANT))

CHECK_T = 0.98   # self-check: our vector for the reference text vs the fp32 one (0.995 on a normal x86-64 CPU)

_lock = threading.Lock()
_sess = _tok = None
stats = {}   # load_s, error: shown in logs and the admin health line


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    return h.hexdigest()


def cpu_flags():
    """CPU feature flags (Linux /proc/cpuinfo), or None when they can't be read (then nothing is assumed)."""
    try:
        for line in open("/proc/cpuinfo", encoding="utf-8", errors="ignore"):
            if line.startswith("flags"): return set(line.split(":", 1)[1].split())
    except OSError: pass
    return None


def load(verify=False):
    """Load the tokenizer and the ONNX session once. Returns True when ready; never raises."""
    global _sess, _tok
    with _lock:
        if _sess is not None: return True
        t0 = time.perf_counter()
        try:
            flags = cpu_flags()
            if flags is not None and "avx2" not in flags:   # the model file is the AVX2 build; checked BEFORE loading, because
                raise RuntimeError("this CPU has no AVX2")    # an illegal instruction would kill the process, not raise
            import onnxruntime as ort
            import sentencepiece as spm
            mp, tp = os.path.join(MODEL_DIR, "model.onnx"), os.path.join(MODEL_DIR, "sentencepiece.bpe.model")
            if verify:
                for local, digest in RUNTIME.items():
                    if sha256(os.path.join(MODEL_DIR, local)) != digest: raise RuntimeError(f"checksum mismatch: {local}")
            tok = spm.SentencePieceProcessor(model_file=tp)
            o = ort.SessionOptions()
            o.intra_op_num_threads = 1; o.inter_op_num_threads = 1   # Render's free plan: one shared CPU
            o.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            o.enable_cpu_mem_arena = False   # keeps peak RAM low: memory goes back after each call
            o.add_session_config_entry("session.disable_prepacking", "1")   # no second, repacked copy of the weights
            sess = ort.InferenceSession(mp, o, providers=["CPUExecutionProvider"])
            _tok, _sess = tok, sess
            stats["load_s"] = round(time.perf_counter() - t0, 2); stats.pop("error", None)
            return True
        except Exception as e:
            stats["error"] = f"{type(e).__name__}: {str(e)[:200]}"
            return False


def ready(): return _sess is not None


def unload():
    """Drop the model (after a failed self-check): its memory goes back."""
    global _sess, _tok
    with _lock: _sess = _tok = None
    import gc; gc.collect()


def selfcheck():
    """(ok, reason, cosine): encode the reference text and compare with the fp32 sentence-transformers vector stored in
    the repo. Catches a CPU or build on which the int8 model computes something else (or raises)."""
    import numpy as np
    try:
        ref = json.load(open(REFERENCE, encoding="utf-8"))
        r = np.asarray(ref["vector"], dtype=np.float32)
        v = encode([ref["text"]])[0]
        c = float(v @ r / (np.linalg.norm(v) * np.linalg.norm(r)))
    except Exception as e:
        return False, f"self-check failed: {type(e).__name__}: {str(e)[:160]}", None
    stats["selfcheck"] = round(c, 4)
    if not np.isfinite(c) or c < CHECK_T:
        return False, f"self-check: cosine {c:.4f} with the fp32 reference, below {CHECK_T} (CPU or model mismatch)", c
    return True, "", c


def token_ids(text):
    """Model input ids for one text, as XLMRobertaTokenizer / the model's tokenizer.json produce them."""
    ids = [i + OFFSET if i else UNK for i in _tok.encode(text or " ", out_type=int)][:MAX_TOKENS - 2]
    return [BOS] + ids + [EOS]


def encode(texts):
    """L2-normalised float32 vectors, shape (len(texts), 384). Call only when ready().
    One text per call on purpose: the int8 model quantizes activations over the whole input, so padding from other
    texts in a batch would change a text's vector. One at a time, a text always gets the same vector."""
    import numpy as np
    if isinstance(texts, str): texts = [texts]
    out = np.zeros((len(texts), DIM), np.float32)
    for i, t in enumerate(texts):
        ids = np.array([token_ids(t)], dtype=np.int64); mask = np.ones_like(ids)
        h = _sess.run(None, {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)})[0]
        m = mask[:, :, None].astype(np.float32)
        v = (h * m).sum(1) / np.clip(m.sum(1), 1e-9, None)                    # mean pooling, as sentence-transformers
        out[i] = v / np.clip(np.linalg.norm(v, axis=1, keepdims=True), 1e-12, None)   # then normalize_embeddings=True
    return out
