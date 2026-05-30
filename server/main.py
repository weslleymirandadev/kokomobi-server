"""
╔══════════════════════════════════════════════════════════════════════════════╗
║              Kokomobi Audio Pipeline — Gemini Live API                      ║
║                                                                            ║
║  PROXY PURO com VAD do Gemini                                              ║
║                                                                            ║
║  - Áudio do ESP32 vai DIRETO pro Gemini (sem buffer, sem VAD servidor)     ║
║  - VAD automático do Gemini detecta quando você fala/para de falar         ║
║  - listen loop re-chama receive() após cada turno                          ║
║  - Tool calls via Hermes                                                   ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""
import sys, os
_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _root not in sys.path: sys.path.insert(0, _root)

import asyncio, json, base64
from typing import Optional
import numpy as np
import websockets
from server.config import WS_HOST, WS_PORT, WS_PATH, AUDIO_GAIN, EMOTICONS_FILE
from server.display_renderer import DisplayRenderer
from server.gemini_module import GeminiLiveSession, classify_emotion, call_hermes


class ProxySession:
    """
    Proxy puro: áudio do ESP32 flui direto pro Gemini.
    VAD é do Gemini. listen loop roda em paralelo.
    """

    def __init__(self, ws, client_id: str, display):
        self.ws = ws
        self.client_id = client_id
        self.display = display
        self.display.send = self._send
        self._gemini: Optional[GeminiLiveSession] = None
        self._running = True
        self._term_lines = []  # linhas do terminal OLED

    async def _send(self, payload: dict):
        try:
            await self.ws.send(json.dumps(payload, separators=(',', ':')))
        except websockets.ConnectionClosed:
            self._running = False

    async def start(self):
        await self._send({"type": "session_ready", "client_id": self.client_id})
        await self.display.show_face("neutral", False)
        try:
            self._gemini = await self._create_session()
            print(f"[{self.client_id}] Gemini OK")
            asyncio.create_task(self._listen_loop())
        except Exception as e:
            print(f"[{self.client_id}] Gemini falhou: {e}")

    async def _create_session(self):
        print(f"[{self.client_id}] Conectando ao Gemini...")
        return await _new_gemini_session()

    async def feed_pcm(self, pcm_frame: bytes):
        """Cada frame PCM vai direto pro Gemini. Sem buffer, sem VAD."""
        if not self._gemini:
            return
        try:
            await self._gemini.send_audio(pcm_frame)
        except Exception as e:
            print(f"[{self.client_id}] Erro áudio: {e}")

    async def _listen_loop(self):
        """Loop que re-chama receive() após cada turno (SDK dá break)."""
        if not self._gemini:
            return
        while self._running:
            try:
                async for result in self._gemini.receive():
                    if not self._running: break
                    await self._handle(result)
            except Exception as e:
                es = str(e).lower()
                if "close" in es or "1000" in es or "1006" in es:
                    print(f"[{self.client_id}] Gemini desconectou")
                    break
                print(f"[{self.client_id}] Erro receive: {e}")
                continue
        print(f"[{self.client_id}] Listen loop encerrado")

    async def _handle(self, result: dict):
        # Áudio → ESP32
        if result["audio"]:
            pcm = result["audio"]
            sr = result.get("audio_sr", 24000)
            pcm = amplificar(pcm, AUDIO_GAIN)
            for off in range(0, len(pcm), 8192):
                chunk = pcm[off:off + 8192]
                await self._send({
                    "type": "output_audio", "client_id": self.client_id,
                    "data": base64.b64encode(chunk).decode(), "sample_rate": sr,
                })

        # Texto → emoção
        if result["text"]:
            for punct in (".", "!", "?"):
                if punct in result["text"]:
                    for part in result["text"].split(punct)[:-1]:
                        s = (part + punct).strip()
                        if len(s) > 3:
                            await self.display.show_face(
                                classify_emotion(s), False
                            )

        # Tool call → Hermes
        if result["tool_call"]:
            tc = result["tool_call"]
            print(f"[{self.client_id}] Ferramenta: {tc['name']}({tc['args']})")
            
            # Mostra no terminal OLED (sem emojis — fonte nao suporta)
            if tc["name"] == "hermes_run":
                self._term_lines.append("> Pesquisando...")
            elif tc["name"] == "memory_save":
                self._term_lines.append("> Salvando...")
            elif tc["name"] == "memory_search":
                self._term_lines.append("> Buscando...")
            elif tc["name"] == "get_time":
                self._term_lines.append("> Horario...")
            elif tc["name"] == "skill_search":
                self._term_lines.append("> Skills...")
            else:
                self._term_lines.append(f"> {tc['name']}...")
            await self._send({
                "type": "display_terminal",
                "lines": self._term_lines,
            })

            r = await call_hermes(tc["name"], tc["args"])
            print(f"[{self.client_id}] Resultado: {r[:100]}")

            # Mostra resultado no terminal (sem emojis)
            result_preview = r.strip()[:60].replace("\n", " ")
            # Remove qualquer emoji ou caractere não-ASCII
            result_preview = result_preview.encode('ascii', 'replace').decode()
            self._term_lines.append(result_preview if result_preview else "ok")
            await self._send({
                "type": "display_terminal",
                "lines": self._term_lines,
            })

            await self._gemini.send_tool_response({
                "name": tc["name"], "id": tc["id"],
                "response": {"result": r},
            })

        # Turno completo
        if result["turn_complete"]:
            await self.display.show_face("neutral", False)
            await self._send({
                "type": "turn_complete", "client_id": self.client_id,
            })
            # Limpa terminal pro próximo turno
            self._term_lines.clear()

    async def stop(self):
        self._running = False
        if self._gemini:
            try: await self._gemini.close()
            except: pass
            self._gemini = None
        print(f"[{self.client_id}] Sessão finalizada")


def amplificar(pcm_data: bytes, gain: float = 2.5) -> bytes:
    if gain == 1.0 or not pcm_data: return pcm_data
    try:
        a = np.frombuffer(pcm_data, dtype=np.int16).astype(np.float32)
        a = np.clip(a * gain, -32768, 32767).astype(np.int16)
        return a.tobytes()
    except ImportError:
        return pcm_data


async def _new_gemini_session():
    """Cria sessão Gemini com VAD automático."""
    session = GeminiLiveSession(api_key=os.environ.get("GEMINI_API_KEY"))
    await session.connect()
    return session


# ═══════════════════════════════════════════════════════════════════════════════
# WEBSOCKET
# ═══════════════════════════════════════════════════════════════════════════════

async def handle_connection(ws, display):
    remote = ws.remote_address
    print(f"[ws] Nova conexão de {remote}")
    cid = None
    s: Optional[ProxySession] = None
    try:
        async for raw in ws:
            if isinstance(raw, bytes):
                try: raw = raw.decode('utf-8')
                except UnicodeDecodeError: continue
            try: msg = json.loads(raw)
            except json.JSONDecodeError: continue
            t = msg.get("type")
            if t == "hello":
                cid = msg.get("client_id", str(remote[0]))
                print(f"[ws:{cid}] Hello")
                s = ProxySession(ws, cid, display)
                asyncio.create_task(s.start())
            elif t == "ping" and cid:
                await ws.send(json.dumps({"type": "pong", "client_id": cid}))
            elif t == "input_audio" and s:
                d = msg.get("data")
                if d: await s.feed_pcm(base64.b64decode(d))
    except websockets.ConnectionClosed as e:
        print(f"[ws:{cid or remote}] Desconectado ({e.code})")
    except Exception as e:
        print(f"[ws:{cid or remote}] Erro: {e}")
    finally:
        if s: await s.stop()


async def main():
    print("╔═════════════════════════════════════╗")
    print("║  Kokomobi — Gemini Live Proxy      ║")
    print(f"║  WS: {WS_HOST}:{WS_PORT}{WS_PATH}")
    print(f"║  Display: {EMOTICONS_FILE.name if EMOTICONS_FILE.exists() else 'N/A'}")
    print("╚═════════════════════════════════════╝")
    api_key = os.environ.get("GEMINI_API_KEY")
    print(f"[startup] Gemini: {'OK' if api_key else 'FALTANDO!'}")
    display = DisplayRenderer()
    async with websockets.serve(
        lambda ws: handle_connection(ws, display),
        WS_HOST, WS_PORT, ping_interval=30,
    ):
        print(f"[server] ws://{WS_HOST}:{WS_PORT}{WS_PATH}")
        await asyncio.Future()
