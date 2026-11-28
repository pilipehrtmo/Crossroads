"""MiniLM sentence embeddings without torch: ONNX Runtime + SentencePiece, CPU only.

Model: sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2, the int8 (quint8, AVX2) ONNX file the model's
own Hugging Face repository publishes, pinned to one revision and checked by SHA-256 (scripts/fetch_model.py).
Output is identical in method to sentence-transformers: mean pooling over real tokens (attention mask), then L2
normalisation, max 128 tokens. Every import is lazy, so the app runs without onnxruntime or the model file
(matching.py then falls back to plain skill coverage).

Tokenizer: the model's own sentencepiece.bpe.model, read with the `sentencepiece` library and mapped to the model's
ids exactly like transformers' XLMRobertaTokenizer (fairseq offset +1, unknown -> 3, <s> ... </s>, 128 tokens).
Not the `tokenizers` library: its in-memory form of this 250k-word vocabulary takes ~300 MB of RAM, which does not
fit Render's 512 MB next to the app and the model; sentencepiece needs ~70 MB. Same ids on 3,306 of 3,308 test texts
(the two others: a 600-letter run of one character, and literal "<s>"/"<mask>" typed by a user, which here stay text).
"""
import hashlib, os, threading, time

REPO = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
REVISION = "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"   # pinned: a new upload on the hub never changes production silently
FILES = {   # file in the repo -> (local name, SHA-256 of the download)
    "onnx/model_quint8_avx2.onnx": ("source.onnx", "98a01d88b7de996cdea58c32ca71208c09968d143798814b2ea09d3439dc334f"),
    "sentencepiece.bpe.model": ("sentencepiece.bpe.model", "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865"),
}
# scripts/fetch_model.py rewrites source.onnx with its weights in a separate file (ONNX "external data", onnx==1.23.2,
# byte-for-byte reproducible; same outputs). ONNX Runtime then memory-maps the weights instead of copying them: ~44 MB
# of RAM for the model instead of ~155 MB (~244 MB while loading); only the vocabulary rows in use become resident.
RUNTIME = {   # what the app loads -> SHA-256
    "model.onnx": "1fab11813d5d7f1531898d12621c7681da63dcbb8869a80a1e0ea63b4142495f",
    "model.onnx.data": "05d6021399207c3cb9acfa45cb39131730d20e98e47ecd75a6815716c2304894",
    "sentencepiece.bpe.model": "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865",
}
MODEL_ID = "minilm-l12-multi-q8@" + REVISION[:8]   # stored next to every vector: vectors from another model are never mixed
DIM, MAX_TOKENS = 384, 128
BOS, EOS, UNK, OFFSET = 0, 2, 3, 1   # XLM-R ids: <s>, </s>, <unk>; sentencepiece id + 1 = model id
MODEL_DIR = os.getenv("MODEL_DIR", os.path.join(os.path.dirname(__file__), "..", "data", "model"))

_lock = threading.Lock()
_sess = _tok = None
stats = {}   # load_s, error: shown in logs and the admin health line


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    return h.hexdigest()


def load(verify=False):
    """Load the tokenizer and the ONNX session once. Returns True when ready; never raises."""
    global _sess, _tok
    with _lock:
        if _sess is not None: return True
        t0 = time.perf_counter()
        try:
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
