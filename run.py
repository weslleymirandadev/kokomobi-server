#!/usr/bin/env python3
"""
Kokomobi Server — Gemini Live API.

Uso:
    python run.py

Requer GEMINI_API_KEY no .env
"""
import sys
import os

_root = os.path.dirname(os.path.abspath(__file__))
if _root not in sys.path:
    sys.path.insert(0, _root)

from server.main import main

if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
