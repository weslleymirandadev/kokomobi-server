"""
Pré-renderiza todos os emoticons como bitmaps SSD1306 e salva no JSON.

Uso:
    python scripts/render_emoticons.py

Lê data/emoticons.json (só textos), renderiza cada um com Pillow usando
fallback de fontes (cada caractere usa a primeira fonte que tem o glyph),
converte pra 128x64 1-bit page-interleaved, base64, e salva de volta
como ["texto", "base64"].
"""
import base64
import json
import shutil
from pathlib import Path
from datetime import datetime

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from server.display_renderer import _render_to_b64

DATA_DIR = Path(__file__).parent.parent / "data"
EMOTICONS_FILE = DATA_DIR / "emoticons.json"


def main():
    if not EMOTICONS_FILE.exists():
        print(f"[render] Arquivo não encontrado: {EMOTICONS_FILE}")
        return 1

    # Backup
    bak = EMOTICONS_FILE.with_suffix(".json.bak")
    if not bak.exists():
        shutil.copy2(EMOTICONS_FILE, bak)
        print(f"[render] Backup salvo: {bak.name}")

    # Carrega só os textos
    with open(EMOTICONS_FILE, encoding='utf-8') as f:
        raw = json.load(f)

    total = sum(len(items) for items in raw.values())
    ok = 0
    fail = 0

    output = {}
    for category, texts in raw.items():
        rendered = []
        for item in texts:
            text = item[0] if isinstance(item, list) else item
            b64 = _render_to_b64(text)
            if b64:
                rendered.append([text, b64])
                ok += 1
            else:
                rendered.append(text)
                fail += 1
                print(f"  [FALHA] '{text[:30]}' — sem base64")
        if rendered:
            output[category] = rendered

    # Salva
    with open(EMOTICONS_FILE, 'w', encoding='utf-8') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"\n[render] OK: {ok}, FALHA: {fail}, TOTAL: {total}")
    print(f"[render] Salvo: {EMOTICONS_FILE}")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
