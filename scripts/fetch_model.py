"""Download the MiniLM matching model at build time (Render buildCommand), pinned and checksum-verified.

    python scripts/fetch_model.py            # skip files that are already there and correct
    python scripts/fetch_model.py --strict   # exit with an error if the download fails (default: warn, the app then
                                             # runs on plain skill coverage, exactly as with MATCH_MODE=tags)

Files come from the model's own Hugging Face repository at one fixed revision (app/encoder.py: REPO, REVISION, FILES),
each checked by SHA-256, and are written to data/model/ (MODEL_DIR), which is git-ignored: no model binary is committed.
The ONNX file is then rewritten with its weights in a separate file (model.onnx + model.onnx.data, the `onnx`
package, reproducible: both outputs are checked against encoder.RUNTIME) so that ONNX Runtime memory-maps them.
The downloaded original is deleted afterwards. Total on disk: ~123 MB.
"""
import hashlib, os, sys, time, urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
from app.encoder import REPO, REVISION, FILES, RUNTIME, MODEL_DIR   # encoder.py imports nothing heavy at module level


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    return h.hexdigest()


def fetch(src, dst, digest, tries=3):
    if os.path.exists(dst) and sha256(dst) == digest:
        print(f"ok (already there)  {os.path.basename(dst)}"); return
    url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{src}"
    for i in range(1, tries + 1):
        tmp = dst + ".part"
        try:
            t0, h, n = time.time(), hashlib.sha256(), 0
            with urllib.request.urlopen(url, timeout=60) as r, open(tmp, "wb") as f:
                for b in iter(lambda: r.read(1 << 20), b""): f.write(b); h.update(b); n += len(b)
            if h.hexdigest() != digest: raise RuntimeError(f"checksum mismatch for {src}: got {h.hexdigest()}")
            os.replace(tmp, dst)
            print(f"downloaded {os.path.basename(dst)}: {n / 1e6:.1f} MB in {time.time() - t0:.1f}s, sha256 ok"); return
        except Exception as e:
            if os.path.exists(tmp): os.remove(tmp)
            print(f"attempt {i}/{tries} failed for {src}: {type(e).__name__}: {e}")
            time.sleep(2 * i)
    raise RuntimeError(f"could not download {src}")


def ready():
    return all(os.path.exists(os.path.join(MODEL_DIR, f)) and sha256(os.path.join(MODEL_DIR, f)) == d for f, d in RUNTIME.items())


def externalize(src, dst):
    """Same model, weights moved to dst + '.data' (memory-mapped by ONNX Runtime). Checked against RUNTIME."""
    import onnx
    for f in (dst, dst + ".data"):
        if os.path.exists(f): os.remove(f)
    onnx.save_model(onnx.load(src), dst, save_as_external_data=True, all_tensors_to_one_file=True,
                    location=os.path.basename(dst) + ".data", size_threshold=1024)
    for f in (dst, dst + ".data"):
        got = sha256(f)
        if got != RUNTIME[os.path.basename(f)]: raise RuntimeError(f"converted {os.path.basename(f)} differs: {got} (onnx version?)")
    print("converted model.onnx + model.onnx.data, sha256 ok")


def main():
    strict = "--strict" in sys.argv
    os.makedirs(MODEL_DIR, exist_ok=True)
    try:
        if ready(): print(f"ok (already there)  {', '.join(RUNTIME)}")
        else:
            for src, (local, digest) in FILES.items():
                if local in RUNTIME and os.path.exists(os.path.join(MODEL_DIR, local)) and sha256(os.path.join(MODEL_DIR, local)) == RUNTIME[local]: continue
                fetch(src, os.path.join(MODEL_DIR, local), digest)
            externalize(os.path.join(MODEL_DIR, "source.onnx"), os.path.join(MODEL_DIR, "model.onnx"))
            os.remove(os.path.join(MODEL_DIR, "source.onnx"))
        for old in ("tokenizer.json",):   # left by earlier versions of this script
            if os.path.exists(os.path.join(MODEL_DIR, old)): os.remove(os.path.join(MODEL_DIR, old))
        print(f"model ready in {os.path.normpath(MODEL_DIR)} ({REPO}@{REVISION[:8]})")
    except Exception as e:
        print(f"WARNING: matching model not downloaded ({e}). The app will use skill coverage only.")
        if strict: sys.exit(1)


if __name__ == "__main__": main()
