"""
Display Renderer — renderiza emoticons uma vez na inicialização e cacheia.

Carrega emoticons.json (só textos), renderiza cada um com Pillow pra bitmap
128x64 1-bit no formato page-interleaved row-major, e armazena como:
    { "neutral": [["(◕‿◕)", "base64..."], ...], "happy": [...], ... }

Quando o usuário adiciona uma carinha nova no emoticons.json, o servidor
renderiza automaticamente no próximo restart.
"""
import json
import math
import time
import base64
import random
from pathlib import Path

from server.config import BITMAPS_FILE, IDLES_FILE, EMOTICONS_FILE

try:
    from PIL import Image, ImageDraw, ImageFont
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

# ─── Font paths (em ordem de preferência) ──────────────────────────────────
_FONT_PATHS = [
    # Noto Sans (Google) — melhor cobertura Unicode geral ⭐⭐⭐⭐⭐
    "C:/Users/user/Documents/projetos/koko.mobi/kokomobi-server/fonts/NotoSans-Regular.ttf",
    # Noto Sans Symbols — blocos de símbolos Unicode
    "C:/Users/user/Documents/projetos/koko.mobi/kokomobi-server/fonts/NotoSansSymbols-Regular.ttf",
    # Noto Sans Symbols 2 — mais símbolos
    "C:/Users/user/Documents/projetos/koko.mobi/kokomobi-server/fonts/NotoSansSymbols2-Regular.ttf",
    # Noto Sans Math — símbolos matemáticos
    "C:/Users/user/Documents/projetos/koko.mobi/kokomobi-server/fonts/NotoSansMath-Regular.ttf",
    # Noto Sans CJK JP — japonês/chinês/coreano
    "C:/Users/user/Documents/projetos/koko.mobi/kokomobi-server/fonts/NotoSansCJKjp-Regular.otf",
    # Noto Sans JP — japonês
    "C:/Users/user/Documents/projetos/koko.mobi/kokomobi-server/fonts/NotoSansJP-Regular.ttf",
    # GNU Unifont — bitmap coverage enorme, bom pra caracteres raros
    "C:/Users/user/Documents/projetos/koko.mobi/kokomobi-server/fonts/Unifont.otf",
    # Symbola — cobertura absurda, salva onde Noto falha ⭐⭐⭐⭐⭐
    "C:/Users/user/Documents/projetos/koko.mobi/kokomobi-server/fonts/Symbola.ttf",
    "C:/Users/user/Documents/projetos/koko.mobi/kokomobi-server/fonts/Symbola_hint.ttf",
    # Windows — Segoe UI Symbol tem a melhor cobertura de símbolos
    "C:/Windows/Fonts/seguisym.ttf",
    "C:/Windows/Fonts/seguiemj.ttf",
    # Windows — Arial Unicode MS (cobertura ENORME, cobre Thai, Yi, CJK, etc.)
    "C:/Windows/Fonts/ARIALUNI.TTF",
    # Windows — indic/escritas complexas (Kannada, Malayalam, Thai, etc.)
    "C:/Windows/Fonts/Nirmala.ttf",
    "C:/Windows/Fonts/NirmalaB.ttf",
    "C:/Windows/Fonts/NirmalaS.ttf",
    "C:/Windows/Fonts/LeelawUI.ttf",
    # Windows — Unified Canadian Aboriginal Syllabics
    "C:/Windows/Fonts/gadugi.ttf",
    "C:/Windows/Fonts/gadugib.ttf",
    # Windows — Yi script
    "C:/Windows/Fonts/msyi.ttf",
    # Windows — CJK amplo
    "C:/Windows/Fonts/msgothic.ttc",
    "C:/Windows/Fonts/msmincho.ttc",
    "C:/Windows/Fonts/meiryo.ttc",
    "C:/Windows/Fonts/msyh.ttc",      # Microsoft YaHei
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msjh.ttc",      # Microsoft JhengHei
    "C:/Windows/Fonts/msjhbd.ttc",
    # Windows — mono/código
    "C:/Windows/Fonts/CascadiaCode.ttf",
    "C:/Windows/Fonts/consola.ttf",
    # Windows — fallback geral
    "C:/Windows/Fonts/tahoma.ttf",
    "C:/Windows/Fonts/tahomabd.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/times.ttf",
    "C:/Windows/Fonts/micross.ttf",
    # Linux (Noto Sans — cobre latim + grego + cirílico + symbols)
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/cascadia-code/CascadiaCode.ttf",
    "/usr/share/fonts/truetype/ancient-scripts/Symbola_hint.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]

_FONT_CACHE = None
_TOFU_CACHE: dict = {}

def _get_font(size: int = 32):
    global _FONT_CACHE
    if _FONT_CACHE is not None and _FONT_CACHE[1] == size:
        return _FONT_CACHE[0]
    if not HAS_PIL:
        _FONT_CACHE = (None, size)
        return None
    for p in _FONT_PATHS:
        path = Path(p)
        if path.exists():
            try:
                font = ImageFont.truetype(str(path), size)
                _FONT_CACHE = (font, size)
                return font
            except Exception:
                continue
    _FONT_CACHE = (ImageFont.load_default(), size)
    return _FONT_CACHE[0]


# Cache de máscaras tofu por fonte: {font_index: {hash: mask_data, ...}}
_TOFU_CACHE: dict = {}


def _get_tofu_signatures(font, size: int) -> set:
    """Retorna conjunto de assinaturas (tuples de pixels) de tofu pra cada fonte."""
    key = (id(font), size)
    if key in _TOFU_CACHE:
        return _TOFU_CACHE[key]

    # Caracteres garantidamente inválidos (noncharacters Unicode)
    bad_chars = "\uFFFF\uFFFE\uFDD0\uFDEF\uFFFD"
    signatures = set()
    for bad in bad_chars:
        try:
            mask = font.getmask(bad)
            if mask.size[0] > 0 and mask.size[1] > 0:
                # Converte máscara pra tupla hashable
                sig = (mask.size[0], mask.size[1], bytes(mask))
                signatures.add(sig)
        except Exception:
            continue

    _TOFU_CACHE[key] = signatures
    return signatures


def _char_mask_to_sig(ch: str, font) -> tuple:
    """Renderiza caractere e retorna assinatura (w, h, pixels) pra comparar."""
    mask = font.getmask(ch)
    if mask.size[0] < 2 or mask.size[1] < 2:
        return None  # invisível/zero-width
    return (mask.size[0], mask.size[1], bytes(mask))


def _render_text_with_fallback(text: str, size: int = 28) -> Image.Image:
    """Renderiza texto com fallback de fontes: cada char usa a primeira fonte
    que tem o glyph REAL (comparando máscaras com tofu)."""
    if not HAS_PIL:
        return Image.new("1", (128, 64), 0)

    # Carrega todas as fontes que existem
    fonts = []
    for p in _FONT_PATHS:
        path = Path(p)
        if path.exists():
            try:
                fonts.append(ImageFont.truetype(str(path), size))
            except Exception:
                continue

    if not fonts:
        fonts = [ImageFont.load_default()]

    # Renderiza char por char com fallback
    total_w = 0
    max_h = 0
    char_renders = []
    space_w = max(4, size // 4)

    for ch in text:
        rendered = False
        for fi, font in enumerate(fonts):
            try:
                sig = _char_mask_to_sig(ch, font)
                if sig is None:
                    continue  # mascara vazia = font não tem o glyph

                # Verifica se é tofu comparando com as assinaturas de caracteres inválidos
                tofu_sigs = _get_tofu_signatures(font, size)
                if sig in tofu_sigs:
                    continue  # é tofu! tenta próxima fonte

                # É um glyph real! Renderiza
                bbox = font.getbbox(ch)
                cw = bbox[2] - bbox[0]
                ch_h = bbox[3] - bbox[1]
                char_img = Image.new("L", (max(cw, 1), max(ch_h, 1)), 0)
                draw = ImageDraw.Draw(char_img)
                draw.text((-bbox[0], -bbox[1]), ch, font=font, fill=255)

                char_renders.append((char_img, cw))
                total_w += cw
                max_h = max(max_h, ch_h)
                rendered = True
                break
            except Exception:
                continue

        if not rendered:
            # Nenhuma fonte tem o glyph — espaço
            char_renders.append((None, space_w))
            total_w += space_w

    if not char_renders:
        return Image.new("1", (128, 64), 0)

    # Compõe todas as imagens numa linha
    line = Image.new("L", (total_w, max_h), 0)
    x = 0
    for char_img, cw in char_renders:
        if char_img:
            line.paste(char_img, (x, max_h - char_img.height))
        x += cw

    return line


def _render_to_b64(text: str) -> str:
    """Renderiza texto como bitmap 128x64 1-bit, retorna base64 page-major."""
    if not HAS_PIL:
        return ""

    font = _get_font()
    if font is None:
        return ""

    line = _render_text_with_fallback(text, 32)

    # Auto-crop
    b2 = line.getbbox()
    if b2:
        line = line.crop(b2)

    # Threshold 1-bit
    line = line.point(lambda x: 255 if x > 128 else 0, mode="1")

    # Redimensiona mantendo proporção, centraliza em 128x64
    ow, oh = line.size
    scale = min(128 / ow, 64 / oh)
    nw = max(1, int(ow * scale))
    nh = max(1, int(oh * scale))
    line = line.resize((nw, nh), Image.LANCZOS)
    line = line.point(lambda x: 255 if x > 128 else 0, mode="1")

    canvas = Image.new("1", (128, 64), 0)
    x = (128 - nw) // 2
    y = (64 - nh) // 2
    canvas.paste(line, (x, y))

    # Converte PIL row-major → page-interleaved row-major (SSD1306)
    raw = canvas.tobytes()
    result = bytearray(1024)
    for row in range(64):
        page = row // 8
        row_in_page = row % 8
        for col in range(128):
            byte = row * 16 + col // 8
            bit = 7 - (col % 8)
            if byte < len(raw) and (raw[byte] & (1 << bit)):
                dst_byte = page * 128 + row_in_page * 16 + col // 8
                dst_bit = 7 - (col % 8)
                result[dst_byte] |= (1 << dst_bit)

    return base64.b64encode(bytes(result)).decode()


def load_json(path: Path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


Emotion = str


class DisplayRenderer:
    """
    Renderizador de display OLED.

    Faces: emoticons renderizados com Pillow na inicialização.
    Cada emoticon vira ["texto", "base64_do_bitmap"].

    Idle animations: sleep_mobi, headset (bitmaps), jogos (Space Shooter, Paddle Ball).
    """

    def __init__(self, send_fn=None):
        self.send = send_fn

        # Assets
        self.bitmaps: dict = load_json(BITMAPS_FILE)
        self.idles: dict = load_json(IDLES_FILE)

        # Carrega emoticons.json e renderiza todos na inicialização
        self.emoticons: dict[str, list[list[str]]] = {}
        raw_emoticons = load_json(EMOTICONS_FILE)
        for category, texts in raw_emoticons.items():
            rendered = []
            for item in texts:
                # Suporta dois formatos:
                #   "texto"           → renderiza agora
                #   ["texto","b64"]    → já pré-renderizado
                if isinstance(item, list) and len(item) >= 2:
                    # Já veio com base64 pré-renderizado
                    rendered.append([item[0], item[1]])
                else:
                    text = item if isinstance(item, str) else item[0]
                    b64 = _render_to_b64(text)
                    if b64:
                        rendered.append([text, b64])
            if rendered:
                self.emoticons[category] = rendered

        # ─── Estado da face ────────────────────────────────────────────────
        self.current_emotion: Emotion = 'neutral'
        self.is_speaking = False

        # ─── Estado idle ───────────────────────────────────────────────────
        self.idle_anim_type = 0
        self.idle_frame = 0
        self.idle_timer = 0.0
        self.idle_switch_timer = 0.0
        self.current_mode = 'face'

        # ─── Space Shooter ─────────────────────────────────────────────────
        self.game_ship_x = 64
        self.game_spawn_tick = 8
        self.game_fire_tick = 4
        self.game_inited = False
        self.game_rocks: list[dict] = []
        self.game_bullets: list[dict] = []
        self.game_explosions: list[dict] = []
        self.stars_x = [7, 25, 44, 68, 85, 110, 20, 98]
        self.stars_y = [4, 13, 8, 21, 6, 17, 28, 11]

        # ─── Paddle Ball ───────────────────────────────────────────────────
        self.pb = {
            'bx': 64, 'by': 20, 'bvx': 2, 'bvy': 2,
            'px': 64, 'pw': 20, 'score': 0, 'missed': False,
        }
        self.pb_inited = False

    # ═══════════════════════════════════════════════════════════════════════
    # CONTROLES DE DISPLAY
    # ═══════════════════════════════════════════════════════════════════════

    def _pick_emoticon(self, emotion: str) -> list[str]:
        """Pega um [texto, b64] aleatório pra emoção."""
        items = self.emoticons.get(emotion, [])
        if not items:
            items = self.emoticons.get('neutral', [])
        if not items:
            return ["(-_-)", ""]
        return random.choice(items)

    async def show_face(self, emotion: Emotion = 'neutral', speaking: bool = False):
        """Mostra emoticon como bitmap pré-renderizado."""
        self.current_mode = 'face'
        self.current_emotion = emotion
        self.is_speaking = speaking

        text, b64 = self._pick_emoticon(emotion)
        if not b64:
            return
        await self.send({
            'type': 'display_show',
            'bitmap': f'emo_{emotion}',
            'data': b64,
            'w': 128,
            'h': 64,
        })

    async def set_emotion(self, emotion: Emotion):
        """Troca emoção."""
        self.current_emotion = emotion
        text, b64 = self._pick_emoticon(emotion)
        if not b64:
            return
        await self.send({
            'type': 'display_show',
            'bitmap': f'emo_{emotion}',
            'data': b64,
            'w': 128,
            'h': 64,
        })

    async def set_speaking(self, speaking: bool):
        self.is_speaking = speaking
        await self.send({'type': 'display_speaking', 'speaking': speaking})

    async def show_spinner(self, text: str):
        self.current_mode = 'spinner'
        await self.send({'type': 'display_spinner', 'text': text})

    async def show_sleep(self):
        self.current_mode = 'sleep'
        self.idle_anim_type = 0
        self.idle_frame = 0
        self.idle_timer = time.time()
        self.idle_switch_timer = time.time()
        self.game_inited = False
        self.pb_inited = False
        await self._render_sleep_frame()

    async def show_text(self, lines: list[str]):
        self.current_mode = 'text'
        await self.send({'type': 'display_text', 'lines': lines})

    async def show_bitmap(self, name: str):
        bmp = self.bitmaps.get(name)
        if not bmp:
            return
        await self.send({
            'type': 'display_show',
            'bitmap': name,
            'data': bmp['data'],
            'w': bmp['w'],
            'h': bmp['h'],
        })

    # ═══════════════════════════════════════════════════════════════════════
    # TICK PRINCIPAL
    # ═══════════════════════════════════════════════════════════════════════

    async def tick(self, now: float):
        if self.current_mode == 'sleep':
            await self._tick_sleep(now)

    # ═══════════════════════════════════════════════════════════════════════
    # SLEEP / IDLE ANIMATIONS
    # ═══════════════════════════════════════════════════════════════════════

    async def _tick_sleep(self, now: float):
        idle_cfg = self.idles.get('animations', [])
        if not idle_cfg:
            return
        cycle_ms = self.idles.get('cycle_ms', 30000) / 1000.0

        if now - self.idle_switch_timer >= cycle_ms:
            self.idle_switch_timer = now
            next_type = self.idle_anim_type
            while next_type == self.idle_anim_type and len(idle_cfg) > 1:
                next_type = int(hash(str(now + next_type)) % len(idle_cfg))
            self.idle_anim_type = next_type
            self.idle_frame = 0
            if idle_cfg[self.idle_anim_type].get('type') == 'game':
                self.game_inited = False

        anim = idle_cfg[self.idle_anim_type]
        anim_type = anim.get('type', 'sequence')
        tick_ms = anim.get('tick_ms', anim.get('frame_ms', 100)) / 1000.0

        if anim_type == 'game':
            game_id = anim.get('id', '')
            if game_id == 'paddle_ball' and now - self.idle_timer >= tick_ms:
                self.idle_timer = now
                await self._tick_paddle_ball()
            elif game_id == 'space_shooter' and now - self.idle_timer >= tick_ms:
                self.idle_timer = now
                await self._tick_space_shooter()
        else:
            frames = anim.get('frames', [])
            frame_ms = anim.get('frame_ms', 100)
            if frames and now - self.idle_timer >= frame_ms / 1000.0:
                self.idle_timer = now
                self.idle_frame = (self.idle_frame + 1) % len(frames)
                await self.show_bitmap(frames[self.idle_frame])

    async def _render_sleep_frame(self):
        for anim in self.idles.get('animations', []):
            if anim.get('type') == 'sequence':
                frames = anim.get('frames', [])
                if frames:
                    await self.show_bitmap(frames[0])
                    return

    # ═══════════════════════════════════════════════════════════════════════
    # SPACE SHOOTER
    # ═══════════════════════════════════════════════════════════════════════

    def _init_space_shooter(self):
        self.game_ship_x = 64
        self.game_spawn_tick = 8
        self.game_fire_tick = 4
        self.game_inited = True
        self.game_rocks = []
        self.game_bullets = []
        self.game_explosions = []

    async def _tick_space_shooter(self):
        if not self.game_inited:
            self._init_space_shooter()
        frame = bytearray(1024)
        for i in range(len(self.stars_x)):
            self._set_pixel(frame, self.stars_x[i], self.stars_y[i])
        for i in range(len(self.game_bullets) - 1, -1, -1):
            b = self.game_bullets[i]
            if not b.get('active'):
                continue
            b['y'] -= 3
            if b['y'] < 0:
                b['active'] = False
                continue
            self._set_pixel(frame, b['x'], b['y'])
            self._set_pixel(frame, b['x'], b['y'] + 1)
        for i in range(len(self.game_rocks) - 1, -1, -1):
            r = self.game_rocks[i]
            if not r.get('active'):
                continue
            r['y'] += 1
            if r['y'] > 54:
                r['active'] = False
                continue
            hit = False
            for b in self.game_bullets:
                if not b.get('active'):
                    continue
                if abs(b['x'] - r['x']) <= 4 and abs(b['y'] - r['y']) <= 4:
                    b['active'] = False
                    r['active'] = False
                    self.game_explosions.append({'x': r['x'], 'y': r['y'], 'frame': 0, 'active': True})
                    hit = True
                    break
            if hit:
                continue
            self._draw_circle(frame, r['x'], r['y'], 3)
            self._set_pixel(frame, r['x'] - 2, r['y'] - 3)
            self._set_pixel(frame, r['x'] + 3, r['y'] - 1)
            self._set_pixel(frame, r['x'] - 3, r['y'] + 2)
            self._set_pixel(frame, r['x'] + 1, r['y'] + 3)
        self.game_bullets = [b for b in self.game_bullets if b.get('active')]
        self.game_rocks = [r for r in self.game_rocks if r.get('active')]
        for e in self.game_explosions:
            if not e.get('active'):
                continue
            if e['frame'] <= 1:
                self._fill_circle(frame, e['x'], e['y'], 2)
            elif e['frame'] <= 3:
                self._draw_circle(frame, e['x'], e['y'], 4)
                self._set_pixel(frame, e['x'], e['y'])
            elif e['frame'] <= 5:
                self._draw_circle(frame, e['x'], e['y'], 6)
                self._set_pixel(frame, e['x'] - 3, e['y'] - 3)
                self._set_pixel(frame, e['x'] + 3, e['y'] - 3)
                self._set_pixel(frame, e['x'] - 3, e['y'] + 3)
                self._set_pixel(frame, e['x'] + 3, e['y'] + 3)
            else:
                e['active'] = False
            e['frame'] += 1
        self.game_explosions = [e for e in self.game_explosions if e.get('active')]
        self.game_spawn_tick -= 1
        if self.game_spawn_tick <= 0:
            self.game_spawn_tick = 10 + (hash(str(time.time())) % 12)
            if len(self.game_rocks) < 3:
                self.game_rocks.append({'x': 5 + (hash(str(time.time() + 1)) % 117), 'y': -4, 'active': True})
        target = self.game_ship_x
        best = 9999
        for r in self.game_rocks:
            d = abs(r['x'] - self.game_ship_x)
            if d < best:
                best = d
                target = r['x']
        if self.game_ship_x < target - 1:
            self.game_ship_x = min(self.game_ship_x + 2, 120)
        elif self.game_ship_x > target + 1:
            self.game_ship_x = max(self.game_ship_x - 2, 8)
        self.game_fire_tick -= 1
        if self.game_fire_tick <= 0:
            self.game_fire_tick = 5
            if len(self.game_bullets) < 2:
                self.game_bullets.append({'x': self.game_ship_x, 'y': 56, 'active': True})
        self._draw_bitmap_to_frame(frame, 'ship', self.game_ship_x - 8, 56)
        await self.send({'type': 'display_frame', 'data': base64.b64encode(bytes(frame)).decode(), 'w': 128, 'h': 64})

    # ═══════════════════════════════════════════════════════════════════════
    # PADDLE BALL
    # ═══════════════════════════════════════════════════════════════════════

    def _init_paddle_ball(self):
        self.pb = {'bx': 64, 'by': 20, 'bvx': 2, 'bvy': 2, 'px': 64, 'pw': 20, 'score': 0, 'missed': False}
        self.pb_inited = True

    async def _tick_paddle_ball(self):
        if not self.pb_inited:
            self._init_paddle_ball()
        pb = self.pb
        frame = bytearray(1024)
        for x in range(128):
            self._set_pixel(frame, x, 0)
            self._set_pixel(frame, x, 63)
        for y in range(64):
            self._set_pixel(frame, 0, y)
            self._set_pixel(frame, 127, y)
        pb['bx'] += pb['bvx']
        pb['by'] += pb['bvy']
        if pb['bx'] <= 2 or pb['bx'] >= 126:
            pb['bvx'] = -pb['bvx']
        if pb['by'] <= 2:
            pb['bvy'] = -pb['bvy']
        if 58 <= pb['by'] <= 62:
            if abs(pb['bx'] - pb['px']) <= pb['pw'] / 2 + 2:
                off = (pb['bx'] - pb['px']) / (pb['pw'] / 2)
                pb['bvx'] = off * 3
                pb['bvy'] = -abs(pb['bvy'])
                if abs(pb['bvx']) < 1:
                    pb['bvx'] = 1 if pb['bvx'] >= 0 else -1
                pb['score'] += 1
        if pb['by'] > 64:
            pb['missed'] = True
            pb['by'] = 20
            pb['bx'] = 64
            pb['bvy'] = 2
            pb['bvx'] = (1 if hash(str(time.time())) % 2 == 0 else -1) * 2
        target = pb['bx']
        if pb['px'] < target - 2:
            pb['px'] = min(pb['px'] + 3, 118)
        elif pb['px'] > target + 2:
            pb['px'] = max(pb['px'] - 3, 10)
        self._fill_circle(frame, round(pb['bx']), round(pb['by']), 2)
        px = round(pb['px'])
        half = int(pb['pw'] / 2)
        for dx in range(-half, half + 1):
            self._set_pixel(frame, px + dx, 60)
            self._set_pixel(frame, px + dx, 61)
        for i in range(min(pb['score'], 10)):
            self._set_pixel(frame, 4 + i * 3, 3)
            self._set_pixel(frame, 4 + i * 3, 4)
        if pb['missed']:
            for i in range(-3, 4):
                self._set_pixel(frame, 64 + i, 32 + i)
                self._set_pixel(frame, 64 - i, 32 + i)
            if pb['score'] > 0:
                pb['score'] -= 1
            pb['missed'] = False
        await self.send({'type': 'display_frame', 'data': base64.b64encode(bytes(frame)).decode(), 'w': 128, 'h': 64})

    # ═══════════════════════════════════════════════════════════════════════
    # FRAME BUFFER HELPERS (column-major pro espaço, mas games enviam raw)
    # ═══════════════════════════════════════════════════════════════════════

    @staticmethod
    def _set_pixel(frame: bytearray, x: int, y: int):
        if x < 0 or x >= 128 or y < 0 or y >= 64:
            return
        page = y // 8
        bit = y % 8
        idx = x + page * 128
        frame[idx] |= (1 << bit)

    @staticmethod
    def _draw_circle(frame: bytearray, cx: int, cy: int, r: int):
        for angle in range(360):
            rad = math.radians(angle)
            x = round(cx + r * math.cos(rad))
            y = round(cy + r * math.sin(rad))
            DisplayRenderer._set_pixel(frame, x, y)

    @staticmethod
    def _fill_circle(frame: bytearray, cx: int, cy: int, r: int):
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                if dx * dx + dy * dy <= r * r:
                    DisplayRenderer._set_pixel(frame, cx + dx, cy + dy)

    def _draw_bitmap_to_frame(self, frame: bytearray, bitmap_name: str, x: int, y: int):
        bmp = self.bitmaps.get(bitmap_name)
        if not bmp:
            return
        data = base64.b64decode(bmp['data'])
        bw, bh = bmp['w'], bmp['h']
        for row in range(bh):
            for col in range(bw):
                byte_idx = col // 8
                bit = 7 - (col % 8)
                src_idx = row * ((bw + 7) // 8) + byte_idx
                if src_idx >= len(data):
                    continue
                if data[src_idx] & (1 << bit):
                    self._set_pixel(frame, x + col, y + row)
