"""Text reading (OCR) for student verification documents, run on our own server: the image never leaves it.

Models: PaddleOCR PP-OCRv4 Chinese + English text detection and recognition (Apache-2.0), the ONNX files shipped in the
rapidocr_onnxruntime 1.4.4 wheel on PyPI, downloaded at build time by scripts/fetch_model.py and checked by sha256.
The pipeline is small and uses only what the site already has (onnxruntime, numpy, scipy, Pillow), no OpenCV:
  1. detection: a probability map of "text here"; connected regions become boxes (scipy.ndimage.label)
  2. recognition: each box is cropped, resized to 48 px high and read with CTC greedy decoding (6,623 characters,
     Traditional and Simplified Chinese, Latin letters and digits)
If the models are missing or anything fails, read_text() returns None and the document simply goes to an admin.
"""
import io, os, threading
import numpy as np

DIR = os.path.join(os.path.dirname(__file__), "..", "data", "ocr")
DET = os.path.join(DIR, "ch_PP-OCRv4_det_infer.onnx")
REC = os.path.join(DIR, "ch_PP-OCRv4_rec_infer.onnx")
last_error = ""                    # why the last read failed (shown to admins on the review page)
_lock = threading.Lock()          # one document at a time: keeps memory flat on the small server
_s = {}


def available() -> bool:
    return os.path.exists(DET) and os.path.exists(REC) and os.getenv("VERIFY_OCR", "1") != "0"


def status() -> str:
    if os.getenv("VERIFY_OCR", "1") == "0": return "turned off (VERIFY_OCR=0)"
    miss = [os.path.basename(p) for p in (DET, REC) if not os.path.exists(p)]
    return ("models missing: " + ", ".join(miss)) if miss else "ready"


def _fail(where, e):
    global last_error
    last_error = f"{where}: {type(e).__name__}: {str(e)[:160]}"
    return None


def _sessions():
    if "det" not in _s:
        import onnxruntime as ort
        o = ort.SessionOptions(); o.intra_op_num_threads = 1; o.inter_op_num_threads = 1
        o.enable_cpu_mem_arena = False                      # give memory back after each document
        _s["det"] = ort.InferenceSession(DET, o, providers=["CPUExecutionProvider"])
        _s["rec"] = ort.InferenceSession(REC, o, providers=["CPUExecutionProvider"])
        chars = _s["rec"].get_modelmeta().custom_metadata_map["character"].split("\n")
        _s["chars"] = ["<blank>"] + chars + [" "]
    return _s["det"], _s["rec"], _s["chars"]


def _norm(a):   # HWC uint8 -> NCHW float in [-1, 1]
    return ((a.astype(np.float32) / 255.0 - 0.5) / 0.5).transpose(2, 0, 1)[None]


def _boxes(img, det, max_side=960):
    from scipy import ndimage
    w, h = img.size
    k = min(1.0, max_side / max(w, h))
    W, H = max(32, int(round(w * k / 32)) * 32), max(32, int(round(h * k / 32)) * 32)
    prob = det.run(None, {"x": _norm(np.asarray(img.resize((W, H))))})[0][0, 0]
    mask = ndimage.binary_dilation(prob > 0.3, iterations=1)
    lab, n = ndimage.label(mask)
    out = []
    for i, sl in enumerate(ndimage.find_objects(lab), 1):
        if sl is None: continue
        y0, y1, x0, x1 = sl[0].start, sl[0].stop, sl[1].start, sl[1].stop
        bh, bw = y1 - y0, x1 - x0
        if bh < 4 or bw < 4 or prob[sl][lab[sl] == i].mean() < 0.5: continue
        pad = int(round(bh * 0.45))                                  # "unclip": text boxes are drawn tight
        x0, y0, x1, y1 = max(0, x0 - pad), max(0, y0 - pad), min(W, x1 + pad), min(H, y1 + pad)
        out.append((x0 * w / W, y0 * h / H, x1 * w / W, y1 * h / H))
    return sorted(out, key=lambda b: (round(b[1] / max(8, (b[3] - b[1]) * 0.6)), b[0]))


def _read(crops, rec, chars):
    lines = []
    for c in crops:
        cw, ch = c.size
        if ch > cw * 1.5: c = c.rotate(90, expand=True); cw, ch = c.size   # a vertical line of text
        tw = min(960, max(16, int(np.ceil(48 * cw / ch))))
        x = _norm(np.asarray(c.resize((tw, 48))))
        p = rec.run(None, {"x": x})[0][0]
        idx, conf = p.argmax(1), p.max(1)
        txt, cs, prev = [], [], 0
        for j, t in enumerate(idx):
            if t != prev and t != 0: txt.append(chars[t] if t < len(chars) else ""); cs.append(conf[j])
            prev = t
        s = "".join(txt).strip()
        if s and float(np.mean(cs)) > 0.5: lines.append((s, float(np.mean(cs))))
    return lines


def read_image(data: bytes):
    """[(text, confidence)] read from an image, trying the four rotations when the first pass finds little.
    None when OCR is unavailable or failed (last_error says why)."""
    global last_error
    last_error = ""
    if not available():
        last_error = "text reader " + status(); return None
    from PIL import Image, ImageOps
    try:
        with _lock:
            det, rec, chars = _sessions()
            img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
            best = []
            for rot in (0, 90, 270, 180):
                im = img.rotate(rot, expand=True) if rot else img
                lines = _read([im.crop(tuple(int(v) for v in b)) for b in _boxes(im, det)[:80]], rec, chars)
                if sum(len(t) for t, _ in lines) > sum(len(t) for t, _ in best): best = lines
                if sum(len(t) for t, _ in best) >= 25: break       # enough text read: this way up is right
            return best
    except Exception as e:
        return _fail("reading the image", e)
    finally:
        _s.clear()          # drop the models: they load again in ~0.3 s, and the memory goes back to the server
        import gc; gc.collect()


def read_pdf(data: bytes):
    """Text of a PDF's first two pages. A digital certificate has real text; a scanned card or photo saved as PDF
    has none, so its first page is rendered as an image (pypdfium2) and read like a photo. None when nothing works."""
    try:
        from pypdf import PdfReader
        r = PdfReader(io.BytesIO(data))
        t = "\n".join((p.extract_text() or "") for p in r.pages[:2])
        lines = [(ln.strip(), 1.0) for ln in t.splitlines() if ln.strip()]
        if sum(len(x) for x, _ in lines) >= 25: return lines
    except Exception:
        pass
    try:
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(data)
        page = doc[0]
        w, h = page.get_size()
        img = page.render(scale=min(3.0, 1400 / max(w, h, 1))).to_pil().convert("RGB")
        doc.close()
        b = io.BytesIO(); img.save(b, "PNG")
        return read_image(b.getvalue())
    except Exception as e:
        return _fail("opening the PDF", e)
