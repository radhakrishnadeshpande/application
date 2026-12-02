#!/usr/bin/env python3
"""Point printed and handwritten reference samples at their stored model output.

Usage (from the repo root, after tools/build_samples.py or after adding .txt files):
    python3 tools/link_stored_text.py

For every sample in samples/manifest.json it looks for
    printed      -> printed_groundtruth/<lang>/<image name>.txt
    handwritten  -> ocr_output/handwritten/<lang>/<image name>.txt
and sets the entry's "text" field when the file exists and is not empty (removes it otherwise).
index.html then shows that text, after a short wait, when the sample is read.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FOLDERS = {"printed": "printed_groundtruth", "handwritten": "ocr_output/handwritten"}


def main():
    path = ROOT / "samples/manifest.json"
    m = json.loads(path.read_text(encoding="utf-8"))
    for d, folder in FOLDERS.items():
        linked, missing = 0, []
        for lang, entries in m["domains"].get(d, {}).items():
            for e in entries:
                rel = f"{folder}/{lang}/{Path(e['src']).stem}.txt"
                f = ROOT / rel
                if f.is_file() and f.read_text(encoding="utf-8").strip():
                    e["text"] = rel
                    linked += 1
                else:
                    e.pop("text", None)
                    missing.append(e["src"])
        print(f"{d}: {linked} samples linked to stored text" + (f"; no text for {missing}" if missing else ""))
    path.write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
