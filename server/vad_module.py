"""
VAD por energia (RMS) com pré-roll e anti-echo.

O ESP32 envia áudio continuamente. Este VAD detecta quando
alguém começa a falar e acumula até o silêncio voltar.

Arquitetura:
  Ring buffer de 500ms (pré-roll) → quando voz detectada,
  envia o pré-roll + áudio acumulado no callback.

  Noise floor adaptativo (EMA) → tracking do ambiente.
  Threshold mais alto durante reprodução → anti-echo.
"""

import asyncio
import time
import numpy as np
from typing import Callable, Optional

FRAME_DURATION_MS = 30       # janela de análise RMS
PREROLL_MS = 500             # quanto audio guardar antes da fala
VOICE_ONSET_FRAMES = 2       # frames consecutivos de voz pra confirmar
SILENCE_END_FRAMES = 20      # ~600ms de silêncio pra encerrar utterance

# Thresholds
VOICE_MULT = 2.5             # voz = RMS > noise_floor * VOICE_MULT
SPEAK_MULT = 4.0             # durante reprodução (anti-echo)
NOISE_ALPHA = 0.02           # EMA decay do noise floor

# Barge-in: quantas frames consecutivas de voz durante fala pra confirmar
BARGEIN_CONFIRM_FRAMES = 5   # ~150ms de voz contínua (evita eco disparar)


class VadDetector:
    """
    Detector de atividade de voz simples e robusto.

    Uso:
        vad = VadDetector(on_utterance=callback)
        vad.feed(pcm_bytes, is_speaking=False)

    O callback é chamado quando uma utterance completa é detectada
    (voz detectada → silêncio de ~600ms).
    """

    def __init__(
        self,
        on_utterance: Callable[[bytes], None],
        sample_rate: int = 16000,
    ):
        self.on_utterance = on_utterance
        self.sample_rate = sample_rate
        self.frame_samples = int(sample_rate * FRAME_DURATION_MS / 1000)
        self.frame_bytes = self.frame_samples * 2  # s16le

        # Ring buffer (pré-roll)
        self.preroll_frames = PREROLL_MS // FRAME_DURATION_MS
        self.ring_max = self.preroll_frames * self.frame_bytes
        self._ring = bytearray()

        # Noise floor (estimativa ambiente)
        self._noise_floor = 500.0

        # Contadores de estado
        self._voice_count = 0      # frames consecutivos de voz (onset)
        self._silence_count = 0    # frames consecutivos de silêncio (end)
        self._in_utterance = False
        self._utterance_buf = bytearray()
        self._last_utterance_time = 0.0

        # Barge-in: precisa de N frames consecutivos pra confirmar
        self.voice_during_speech = False
        self._bargein_count = 0

    # ── API pública ───────────────────────────────────────────────────────

    def feed(self, pcm_chunk: bytes, is_speaking: bool = False) -> None:
        """
        Processa um chunk PCM (qualquer tamanho).
        is_speaking=True = Gemini está tocando audio (threshold anti-eco).
        """
        offset = 0
        while offset + self.frame_bytes <= len(pcm_chunk):
            frame = pcm_chunk[offset:offset + self.frame_bytes]
            self._process_frame(frame, is_speaking)
            offset += self.frame_bytes

        # Resto parcial — guarda pra próximo feed
        if offset < len(pcm_chunk):
            remainder = pcm_chunk[offset:]
            self._ring.extend(remainder)
            if len(self._ring) > self.ring_max:
                self._ring = self._ring[-self.ring_max:]

    def cancel(self):
        """Cancela utterance em andamento (usado no stop da sessão)."""
        self._in_utterance = False
        self._utterance_buf = bytearray()
        self._voice_count = 0
        self._silence_count = 0
        self.voice_during_speech = False
        self._bargein_count = 0

    def reset(self):
        """Alias pra cancel()."""
        self.cancel()

    @property
    def noise_floor(self) -> float:
        return self._noise_floor

    # ── Processamento interno ─────────────────────────────────────────────

    def _process_frame(self, frame: bytes, is_speaking: bool) -> None:
        rms = self._compute_rms(frame)

        # Atualiza ring buffer (pré-roll)
        self._ring.extend(frame)
        if len(self._ring) > self.ring_max:
            self._ring = self._ring[-self.ring_max:]

        # Threshold adaptativo (anti-eco quando tocando)
        mult = SPEAK_MULT if is_speaking else VOICE_MULT
        threshold = max(self._noise_floor * mult, 800.0)  # mínimo de 800 RMS
        is_voice = rms > threshold

        # Atualiza noise floor (só fora de utterance e quando não é voz)
        if not self._in_utterance and not is_voice:
            self._noise_floor = max(
                (1 - NOISE_ALPHA) * self._noise_floor + NOISE_ALPHA * rms,
                50.0,  # noise floor nunca abaixo de 50
            )

        if not self._in_utterance:
            # ── ESPERANDO INÍCIO DA FALA ──────────────────────────
            # Se estiver tocando áudio, NÃO inicia utterance nova (só barge-in)
            if is_speaking:
                self._voice_count = 0
            elif is_voice:
                self._voice_count += 1
                if self._voice_count >= VOICE_ONSET_FRAMES:
                    self._start_utterance(frame)
            else:
                self._voice_count = 0
        else:
            # ── EM UTTERANCE ───────────────────────────────────────
            self._utterance_buf.extend(frame)

            if not is_voice:
                self._silence_count += 1
                if self._silence_count >= SILENCE_END_FRAMES:
                    self._end_utterance()
            else:
                self._silence_count = 0

            # Barge-in: contagem de frames de voz durante reprodução
            if is_speaking:
                if is_voice:
                    self._bargein_count += 1
                    if self._bargein_count >= BARGEIN_CONFIRM_FRAMES:
                        self.voice_during_speech = True
                else:
                    self._bargein_count = 0

    def _start_utterance(self, current_frame: bytes) -> None:
        """Inicia uma nova utterance com o pré-roll."""
        self._in_utterance = True
        self._voice_count = 0
        self._silence_count = 0
        self._bargein_count = 0

        # Constrói utterance: pré-roll + frame atual
        self._utterance_buf = bytearray(self._ring)
        self._utterance_buf.extend(current_frame)
        self._last_utterance_time = time.time()
        print(f"[VAD] INÍCIO utterance: {len(self._utterance_buf)} bytes (com {len(self._ring)}b de pré-roll)")

    def _end_utterance(self) -> None:
        """Finaliza utterance e chama callback."""
        pcm = bytes(self._utterance_buf)
        self._utterance_buf = bytearray()
        self._in_utterance = False
        self._silence_count = 0
        self._voice_count = 0
        self._bargein_count = 0

        if len(pcm) > self.frame_bytes:  # pelo menos mais que 1 frame
            print(f"[VAD] FIM utterance: {len(pcm)} bytes")
            self.on_utterance(pcm)
        else:
            print(f"[VAD] FIM utterance ignorada (muito curta: {len(pcm)} bytes)")

    def _compute_rms(self, data: bytes) -> float:
        """RMS de um frame PCM s16le."""
        if not data or len(data) < 2:
            return 0.0
        arr = np.frombuffer(data, dtype=np.int16).astype(np.float32)
        # Evita overflow em silêncio absoluto
        mean_sq = float(np.mean(arr ** 2))
        if mean_sq < 1.0:
            return 0.0
        return float(np.sqrt(mean_sq))
