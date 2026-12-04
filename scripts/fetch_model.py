"""Download the MiniLM matching model at build time (Render buildCommand), pinned and checksum-verified.

    python scripts/fetch_model.py            # skip files that are already there and correct
    python scripts/fetch_model.py --strict   # exit with an error if the download fails (default: warn, the app then
                                             # runs on plain skill coverage, exactly as with MATCH_MODE=tags)

MATCH_MODEL picks the model (app/encoder.py, VARIANTS): "base" (default: the model's own Hugging Face repository at one
fixed revision, rewritten here with its weights as ONNX external data, reproducibly, so ONNX Runtime memory-maps them) or
"tuned" (the fine-tuned model, GitHub release assets of this repository, already in the runtime format; not the default). Every file is
checked by SHA-256 and written to data/model/<variant>/ (MODEL_DIR), which is git-ignored: no model binary is
committed. Total on disk: ~123 MB.
"""
import hashlib, os, sys, time, urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
from app.encoder import VARIANTS, VARIANT, MODEL_DIR   # encoder.py imports nothing heavy at module level
_V = VARIANTS[VARIANT]; FILES, RUNTIME = _V["files"], _V["runtime"]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    return h.hexdigest()


def fetch(src, dst, digest, tries=3):
    if os.path.exists(dst) and sha256(dst) == digest:
        print(f"ok (already there)  {os.path.basename(dst)}"); return
    url = _V["url"] + src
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
    """Fetch the model chosen by MATCH_MODEL (default base = the published model; tuned = the fine-tuned one, not the default)."""
    strict = "--strict" in sys.argv
    os.makedirs(MODEL_DIR, exist_ok=True)
    try:
        if any(d is None for d in RUNTIME.values()): raise RuntimeError(f"model '{VARIANT}' has no pinned checksums in app/encoder.py yet")
        if ready(): print(f"ok (already there)  {VARIANT}: {', '.join(RUNTIME)}")
        else:
            for src, (local, digest) in FILES.items():
                p = os.path.join(MODEL_DIR, local)
                if local in RUNTIME and os.path.exists(p) and sha256(p) == RUNTIME[local]: continue
                fetch(src, p, digest)
            if _V["convert"]:
                externalize(os.path.join(MODEL_DIR, "source.onnx"), os.path.join(MODEL_DIR, "model.onnx"))
                os.remove(os.path.join(MODEL_DIR, "source.onnx"))
        for old in ("tokenizer.json",):   # left by earlier versions of this script
            if os.path.exists(os.path.join(MODEL_DIR, old)): os.remove(os.path.join(MODEL_DIR, old))
        print(f"model '{VARIANT}' ready in {os.path.normpath(MODEL_DIR)} ({_V['model_id']})")
    except Exception as e:
        print(f"WARNING: matching model '{VARIANT}' not downloaded ({e}). The app will use skill coverage only.")
        if strict: sys.exit(1)


OCR_WHEEL = ("https://files.pythonhosted.org/packages/ba/12/1e5497183bdbe782dbb91bad1d0d2297dba4d2831b2652657f7517bfc6df/rapidocr_onnxruntime-1.4.4-py3-none-any.whl",
             "971d7d5f223a7a808662229df1ef69893809d8457d834e6373d3854bc1782cbf")
OCR_FILES = {"ch_PP-OCRv4_det_infer.onnx": "d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9",
             "ch_PP-OCRv4_rec_infer.onnx": "48fc40f24f6d2a207a2b1091d3437eb3cc3eb6b676dc3ef9c37384005483683b"}
OCR_DIR = os.path.join(os.path.dirname(__file__), "..", "data", "ocr")


def fetch_ocr():
    """PaddleOCR PP-OCRv4 detection + recognition (Apache-2.0) for student-document checks (app/idocr.py), taken from
    the rapidocr_onnxruntime wheel on PyPI. Optional: without them every document simply goes to an admin."""
    import zipfile
    os.makedirs(OCR_DIR, exist_ok=True)
    try:
        if all(os.path.exists(os.path.join(OCR_DIR, f)) and sha256(os.path.join(OCR_DIR, f)) == d for f, d in OCR_FILES.items()):
            print("ok (already there)  ocr models"); return
        import glob, subprocess
        for f in glob.glob(os.path.join(OCR_DIR, "rapidocr_onnxruntime-*.whl")): os.remove(f)
        subprocess.run([sys.executable, "-m", "pip", "download", "--no-deps", "--only-binary=:all:", "-q", "-d", OCR_DIR,
                        "rapidocr_onnxruntime==1.4.4"], check=True)        # pip finds the file on PyPI; we still check its sha256
        whl = glob.glob(os.path.join(OCR_DIR, "rapidocr_onnxruntime-*.whl"))[0]
        if sha256(whl) != OCR_WHEEL[1]: raise RuntimeError("rapidocr wheel checksum differs")
        with zipfile.ZipFile(whl) as z:
            for f, d in OCR_FILES.items():
                p = os.path.join(OCR_DIR, f)
                with open(p, "wb") as out: out.write(z.read("rapidocr_onnxruntime/models/" + f))
                if sha256(p) != d: raise RuntimeError(f"{f} checksum differs")
        os.remove(whl)
        print(f"ocr models ready in {os.path.normpath(OCR_DIR)}")
    except Exception as e:
        print(f"WARNING: OCR models not downloaded ({e}). Student documents will all go to an admin.")


if __name__ == "__main__":
    main()
    fetch_ocr()
