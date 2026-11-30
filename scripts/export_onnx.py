"""Export a fine-tuned checkpoint to the production format, exactly like the base model's int8 file.

    python scripts/export_onnx.py --model /path/to/checkpoint --out /path/to/model_dir

Writes to --out:
  model.onnx + model.onnx.data   int8 (QUInt8 weights, dynamic activation quantization, per-tensor), weights stored as ONNX
                                 external data so ONNX Runtime memory-maps them (what scripts/fetch_model.py produces)
  sentencepiece.bpe.model        unchanged tokenizer (the vocabulary is not trained)
  minilm_reference.json          reference text + fp32 vector for the runtime self-check (app/encoder.selfcheck)
  export_report.json             sizes, sha256, fp32-vs-int8 agreement on the dev keys, ops compared with the base file
Same inputs/outputs as the base file: input_ids, attention_mask, token_type_ids -> token embeddings (mean pooling and
normalisation stay in app/encoder.py). Pinned: torch 2.15.0, onnx 1.23.2, onnxruntime 1.32.0.
"""
import argparse, collections, csv, hashlib, json, os, shutil, sys
import numpy as np

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
EVAL = os.path.join(ROOT, "data", "eval")


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    return h.hexdigest()


def ops(path):
    import onnx
    m = onnx.load(path, load_external_data=False)
    return dict(collections.Counter(n.op_type for n in m.graph.node).most_common())


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--model", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--base-onnx", default=os.path.join(ROOT, "data", "model", "model.onnx"))
    ap.add_argument("--per-channel", action="store_true"); ap.add_argument("--reduce-range", action="store_true"); a = ap.parse_args()
    import torch, onnx
    from onnxruntime.quantization import quantize_dynamic, QuantType
    from sentence_transformers import SentenceTransformer
    from app import encoder as E, skills as SK
    os.makedirs(a.out, exist_ok=True); tmp = os.path.join(a.out, "_tmp"); os.makedirs(tmp, exist_ok=True)
    st = SentenceTransformer(a.model, device="cpu"); bert = st[0].auto_model.eval()
    class Wrap(torch.nn.Module):
        def __init__(s, m): super().__init__(); s.m = m
        def forward(s, input_ids, attention_mask, token_type_ids):
            return s.m(input_ids=input_ids, attention_mask=attention_mask, token_type_ids=token_type_ids).last_hidden_state
    ids = torch.tensor([[0, 1000, 2000, 3000, 2]]); dyn = {0: "batch", 1: "seq"}
    fp32 = os.path.join(tmp, "fp32.onnx")
    torch.onnx.export(Wrap(bert), (ids, torch.ones_like(ids), torch.zeros_like(ids)), fp32, input_names=["input_ids", "attention_mask", "token_type_ids"],
                      output_names=["last_hidden_state"], dynamic_axes={"input_ids": dyn, "attention_mask": dyn, "token_type_ids": dyn, "last_hidden_state": dyn},
                      opset_version=14, do_constant_folding=True, dynamo=False)
    q = os.path.join(tmp, "int8.onnx")
    quantize_dynamic(fp32, q, weight_type=QuantType.QUInt8, per_channel=a.per_channel, reduce_range=a.reduce_range,
                     op_types_to_quantize=["MatMul", "Gather"])   # the base file quantizes the MatMuls and the embedding Gather
    m = onnx.load(q)
    for f in ("model.onnx", "model.onnx.data"):
        if os.path.exists(os.path.join(a.out, f)): os.remove(os.path.join(a.out, f))
    onnx.save_model(m, os.path.join(a.out, "model.onnx"), save_as_external_data=True, all_tensors_to_one_file=True,
                    location="model.onnx.data", size_threshold=1024)
    shutil.copy(os.path.join(ROOT, "data", "model", "base", "sentencepiece.bpe.model"), os.path.join(a.out, "sentencepiece.bpe.model"))   # same tokenizer
    # fp32 (sentence-transformers) vs our int8 ONNX, on every dev key
    E.unload(); E.MODEL_DIR = a.out; assert E.load(), E.stats
    dev = list(csv.DictReader(open(os.path.join(EVAL, "dev.tsv"), encoding="utf-8"), delimiter="\t"))
    keys = sorted({SK.key(t) for r in dev for t in (r["a"], r["b"])})
    R = st.encode(keys, normalize_embeddings=True, batch_size=64, convert_to_numpy=True); V = E.encode(keys)
    cos = (R * V).sum(1)
    pr = [(SK.key(r["a"]), SK.key(r["b"])) for r in dev]; ix = {k: i for i, k in enumerate(keys)}
    simR = np.array([R[ix[x]] @ R[ix[y]] for x, y in pr]); simV = np.array([V[ix[x]] @ V[ix[y]] for x, y in pr])
    ref_text = json.load(open(os.path.join(ROOT, "data", "minilm_reference.json"), encoding="utf-8"))["text"]
    rv = st.encode([ref_text], normalize_embeddings=True)[0]
    json.dump({"model": os.path.basename(os.path.normpath(a.model)), "made_with": "sentence-transformers fp32 (torch, CPU), normalize_embeddings=True",
               "text": ref_text, "vector": [round(float(x), 6) for x in rv]}, open(os.path.join(a.out, "minilm_reference.json"), "w", encoding="utf-8"), ensure_ascii=False)
    rep = {"files": {f: {"bytes": os.path.getsize(os.path.join(a.out, f)), "sha256": sha256(os.path.join(a.out, f))} for f in ("model.onnx", "model.onnx.data", "sentencepiece.bpe.model")},
           "fp32_vs_int8_on_dev_keys": {"n": len(keys), "cosine_min": round(float(cos.min()), 4), "cosine_mean": round(float(cos.mean()), 4)},
           "pair_similarity_abs_error_on_dev_pairs": {"max": round(float(np.abs(simR - simV).max()), 4), "mean": round(float(np.abs(simR - simV).mean()), 4)},
           "selfcheck_reference_cosine": round(float(E.encode([ref_text])[0] @ rv), 4),
           "ops_ours": ops(os.path.join(a.out, "model.onnx")), "ops_base": ops(a.base_onnx) if os.path.exists(a.base_onnx) else None}
    json.dump(rep, open(os.path.join(a.out, "export_report.json"), "w"), indent=1)
    shutil.rmtree(tmp)
    print(json.dumps({k: v for k, v in rep.items() if not k.startswith("ops")}, indent=1))
    print("ops identical to the base file:", rep["ops_ours"] == rep["ops_base"])
    if rep["ops_ours"] != rep["ops_base"]: print("ours:", rep["ops_ours"], "\nbase:", rep["ops_base"])


if __name__ == "__main__": main()
