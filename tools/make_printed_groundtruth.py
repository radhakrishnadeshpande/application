#!/usr/bin/env python3
"""OCR every printed reference sample with the shashiocr model and store the text.

Usage (from the repo root):
    python3 tools/make_printed_groundtruth.py [--lang hi,mr] [--force] [--workers 3]

For each entry in samples/manifest.json -> domains.printed it writes
    printed_groundtruth/<lang>/<NN>.txt      (NN = the sample's image name, e.g. 06)
and a summary in printed_groundtruth/index.json.

Requests are sent the same way index.html sends them: JPEG q92, longest side <= 2400,
version "shashiocr". The OCR gateway stops a request after about 60 s, so on a 504
(or a persistent 500, or an almost empty answer)
the page is read in horizontal bands cut at the blankest row near the middle, split
again up to 3 times, and the text is joined in order (same as the web page).
"""
import argparse, base64, io, json, sys, time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from urllib import request, error

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "printed_groundtruth"
OCR_URL = "https://ilocr.iiit.ac.in/ocr/infer"
VERSION = "shashiocr"
MAX_SIDE, JPEG_Q, MAX_SPLIT_DEPTH = 2400, 92, 3
SHORT = 50  # whole-page answers shorter than this are retried in bands
LOOP = 15   # a line repeated this often means the model got stuck; retry in bands
RETRY_STATUS, RETRIES = {500, 502, 503}, 3  # 500 = "Error while parsing the ocr output", usually transient


class GatewayTimeout(Exception):
    pass


def jpeg_b64(im):
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=JPEG_Q)
    return base64.b64encode(buf.getvalue()).decode()


def extract_text(j):
    if j is None:
        return ""
    if isinstance(j, str):
        return j
    if isinstance(j, list):
        return "\n".join(t for t in (extract_text(x) for x in j) if t)
    if isinstance(j, dict):
        if isinstance(j.get("text"), str):
            return j["text"]
        for k in ("lines", "words", "data", "result", "results", "output", "pages"):
            if k in j:
                return extract_text(j[k])
    return ""


def ocr(im, lang):
    body = json.dumps({"imageContent": [jpeg_b64(im)], "modality": "printed", "level": "word",
                       "language": lang, "version": VERSION, "modelid": "", "omit": True,
                       "meta": {}}).encode()
    for attempt in range(RETRIES + 1):
        req = request.Request(OCR_URL, data=body, headers={"Content-Type": "application/json"})
        try:
            with request.urlopen(req, timeout=600) as r:
                text = extract_text(json.loads(r.read()))
            if text.strip() or attempt == RETRIES:
                return text
            time.sleep(5 * (attempt + 1))  # an empty answer is sometimes transient too
            continue
        except error.HTTPError as e:
            if e.code == 504 or (e.code == 500 and attempt == RETRIES):
                raise GatewayTimeout()  # read the page in bands instead
            if e.code in RETRY_STATUS and attempt < RETRIES:
                time.sleep(10 * (attempt + 1))
                continue
            raise RuntimeError(f"HTTP {e.code}: {e.read()[:200]!r}")


def blank_row_near(im, y0, y1):
    """The row with the least ink within the middle 40% of [y0, y1)."""
    w = min(400, im.width)
    k = w / im.width
    h = max(2, round((y1 - y0) * k))
    g = im.crop((0, y0, im.width, y1)).resize((w, h)).convert("L")
    px = g.load()
    best, best_score = round(h / 2), float("inf")
    for y in range(round(h * 0.3), round(h * 0.7)):
        ink = sum(1 for x in range(w) if px[x, y] < 128)
        score = ink + abs(y - h / 2) / h
        if score < best_score:
            best, best_score = y, score
    return y0 + round(best / k)


def ocr_band(im, y0, y1, depth, lang, stats):
    cut = blank_row_near(im, y0, y1)
    parts = []
    for a, b in ((y0, cut), (cut, y1)):
        stats["requests"] += 1
        try:
            part = ocr(im.crop((0, a, im.width, b)), lang)
            if max_repeat(part) >= LOOP and depth < MAX_SPLIT_DEPTH:
                stats["requests"] += 2
                finer = ocr_band(im, a, b, depth + 1, lang, stats)
                part = finer if useful(finer) > useful(part) else part
            parts.append(part)
        except GatewayTimeout:
            if depth >= MAX_SPLIT_DEPTH:
                raise RuntimeError("gateway timeout even after splitting into bands")
            parts.append(ocr_band(im, a, b, depth + 1, lang, stats))
    return "\n".join(p for p in parts if p)


def max_repeat(t):
    """How often the most frequent non-empty line occurs (high = repetition loop)."""
    lines = [l.strip() for l in t.splitlines() if l.strip()]
    return max((lines.count(l) for l in set(lines)), default=0)


def useful(t):
    """Characters of text with each distinct line counted at most twice (penalises loops)."""
    seen, n = {}, 0
    for l in (l.strip() for l in t.splitlines()):
        if l and seen.get(l, 0) < 2:
            seen[l] = seen.get(l, 0) + 1
            n += len(l)
    return n


def tidy(t):
    return "\n".join(l.rstrip() for l in t.replace("\r\n", "\n").split("\n")).strip()


def run(lang, entry):
    src = ROOT / entry["src"]
    im = Image.open(src).convert("RGB")
    if max(im.size) > MAX_SIDE:
        s = MAX_SIDE / max(im.size)
        im = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
    stats = {"requests": 1}
    t0 = time.time()
    try:
        text = ocr(im, lang)
        if len(text.strip()) < SHORT or max_repeat(text) >= LOOP:
            # the model sometimes returns only a page number for a full page, or repeats one
            # line many times; reading smaller bands usually avoids both
            stats["requests"] += 2
            banded = ocr_band(im, 0, im.height, 1, lang, stats)
            if useful(banded) > useful(text):
                text = banded
    except GatewayTimeout:
        text = ocr_band(im, 0, im.height, 1, lang, stats)
    text = tidy(text)
    out = OUT / lang / (src.stem + ".txt")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    return {"lang": lang, "src": entry["src"], "sample_id": entry.get("sample_id"),
            "text": str(out.relative_to(ROOT)), "characters": len(text),
            "requests": stats["requests"], "seconds": round(time.time() - t0, 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", help="comma-separated language codes (default: all)")
    ap.add_argument("--force", action="store_true", help="redo pages that already have text")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--redo-loops", action="store_true", help=f"also redo pages with a line repeated >= {LOOP} times")
    a = ap.parse_args()
    printed = json.loads((ROOT / "samples/manifest.json").read_text(encoding="utf-8"))["domains"]["printed"]
    want = set(a.lang.split(",")) if a.lang else set(printed)
    idx_path = OUT / "index.json"
    old = {r["src"]: r for r in json.loads(idx_path.read_text())["pages"]} if idx_path.exists() else {}
    def has_text(l, e):
        f = OUT / l / (Path(e["src"]).stem + ".txt")
        return f.exists() and f.read_text(encoding="utf-8").strip() != ""
    # pages with no text yet (missing or empty file) are (re)done; --force redoes all
    jobs = [(l, e) for l in printed if l in want for e in printed[l] if a.force or not has_text(l, e)
            or (a.redo_loops and max_repeat((OUT / l / (Path(e["src"]).stem + ".txt")).read_text(encoding="utf-8")) >= LOOP)]

    def job(le):
        try:
            r = run(*le)
            print(f"OK   {r['src']:32} {r['characters']:6} chars  {r['requests']:2} req  {r['seconds']}s", flush=True)
            return r
        except Exception as e:
            print(f"FAIL {le[1]['src']:32} {e}", flush=True)
            return None

    with ThreadPoolExecutor(a.workers) as ex:
        done = [r for r in ex.map(job, jobs) if r]
    for r in done:
        old[r["src"]] = r
    for l in printed:  # pages done earlier (e.g. by an interrupted run) but not yet in the index
        for e in printed[l]:
            if e["src"] not in old and has_text(l, e):
                t = (OUT / l / (Path(e["src"]).stem + ".txt")).read_text(encoding="utf-8").strip()
                old[e["src"]] = {"lang": l, "src": e["src"], "sample_id": e.get("sample_id"),
                                 "text": f"printed_groundtruth/{l}/{Path(e['src']).stem}.txt", "characters": len(t)}
    keep = {e["src"] for l in printed for e in printed[l]}
    pages = sorted((r for s, r in old.items() if s in keep and r["characters"] > 0), key=lambda r: r["src"])
    idx_path.parent.mkdir(exist_ok=True)
    idx_path.write_text(json.dumps({"model": VERSION, "endpoint": OCR_URL, "generated": date.today().isoformat(),
                                    "note": "Raw shashiocr output for the printed reference samples; not hand-corrected.",
                                    "pages": pages}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    missing = len(keep) - len(pages)
    print(f"\n{len(pages)} pages stored, {missing} missing")
    sys.exit(1 if missing else 0)


if __name__ == "__main__":
    main()
