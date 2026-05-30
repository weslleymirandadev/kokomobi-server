"""
Configuração do Kokomobi Audio Pipeline — Gemini Live API
"""
import os
from pathlib import Path

# ─── Carrega .env automaticamente ────────────────────────────────────────────
_env_file = Path(__file__).parent.parent / ".env"
if _env_file.exists():
    with open(_env_file, encoding='utf-8') as _f:
        for _line in _f:
            _line = _line.strip()
            if not _line or _line.startswith("#") or "=" not in _line:
                continue
            _key, _val = _line.split("=", 1)
            _val = _val.strip('"').strip("'")
            os.environ.setdefault(_key, _val)

# ─── Caminhos ──────────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent.parent
VOICE_REFS_DIR = BASE_DIR / "voice_refs"
VOICE_REFS_DIR.mkdir(exist_ok=True)

# ─── WS Server ─────────────────────────────────────────────────────────────────
WS_HOST = os.getenv("WS_HOST", "0.0.0.0")
WS_PORT = int(os.getenv("WS_PORT", "10000"))
WS_PATH = os.getenv("WS_PATH", "/Hermes-Live-API")

# ─── Gemini Live API ────────────────────────────────────────────────────────────
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-live-preview")

# ─── Áudio ─────────────────────────────────────────────────────────────────────
SAMPLE_RATE = 16000
PCM_SAMPLE_RATE = 16000
FRAME_DURATION_MS = 60
AUDIO_GAIN = float(os.getenv("AUDIO_GAIN", "2.5"))

# ─── Display ───────────────────────────────────────────────────────────────────
DATA_DIR = BASE_DIR / "data"
BITMAPS_FILE = DATA_DIR / "bitmaps.json"
EMOTICONS_FILE = DATA_DIR / "emoticons.json"
IDLES_FILE = DATA_DIR / "idles.json"
