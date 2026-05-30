"""
Gemini Live API — Áudio-audio com Hermes function calling.

Recebe áudio PCM do ESP32, envia pro Gemini Live API, recebe
áudio + texto em streaming. Tool calls são delegadas ao Hermes
CLI para web_search, memória persistente, skills, etc.
"""
import os
import io
import json
import base64
import asyncio
import time
import traceback
import subprocess as sp
import shutil
from typing import Optional, AsyncGenerator, Callable, Awaitable
from pathlib import Path

# ─── Config ────────────────────────────────────────────────────────────────────
# Carrega .env automaticamente (pro Hermes tool calling)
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

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-live-preview")
SAMPLE_RATE = 16000

# Resolve caminho do Hermes (prefere caminho completo pra evitar PATH issues)
_HERMES_CANDIDATES = [
    os.environ.get("HERMES_BIN"),
    shutil.which("hermes"),
    os.path.expanduser("~/AppData/Local/hermes/hermes-agent/venv/Scripts/hermes.exe"),
    os.path.expanduser("~/AppData/Local/hermes/hermes-agent/venv/Scripts/hermes"),
]
HERMES_BIN = next((p for p in _HERMES_CANDIDATES if p and os.path.isfile(p)), "hermes")
if HERMES_BIN != "hermes":
    print(f"[startup] Hermes: {HERMES_BIN}")

SYSTEM_PROMPT_PADRAO = (
    "Você é o Kokomobi, um amigo que consegue responder multilingualmente o que o usuário perguntar. "
    "Seja breve, natural e conversational — como uma conversa de verdade, não um texto escrito. "
    "Você tem acesso ao Hermes Agent para TUDO que precisar:\n"
    "- hermes_run: para QUALQUER tarefa — pesquisar na web, criar arquivos, executar código, gerenciar skills, etc.\n"
    "- memory_save / memory_search: para lembrar e buscar informações do usuário\n"
    "- skill_search: para listar skills disponíveis (só quando perguntarem)\n"
    "- get_time: para saber data/hora\n"
    "Use hermes_run sempre que precisar de informação externa ou executar ações. "
    "Seja proativo — se o usuário pedir algo que exija pesquisa ou ação, use hermes_run.\n"
    "Quando for usar uma ferramenta, primeiro fale em voz alta que vai verificar "
    "(ex: 'perai, vou verificar') ANTES de chamar a ferramenta. "
    "Depois que receber o resultado, responda naturalmente."
)


class GeminiLiveSession:
    """
    Gerencia uma conexão Live com o Gemini + Hermes.

    Conecta ao Gemini Live API com VAD automático, streaming de
    áudio em tempo real, e tool calling via Hermes CLI.
    """

    def __init__(
        self,
        api_key: str,
        hermes_callback: Optional[Callable[[str, dict], Awaitable[str]]] = None,
        system_prompt: Optional[str] = None,
        auto_end_turn: bool = True,
    ):
        self._api_key = api_key or GEMINI_API_KEY
        self._model = GEMINI_MODEL
        self._hermes_callback = hermes_callback
        self._system_prompt = system_prompt or SYSTEM_PROMPT_PADRAO
        self._auto_end_turn = auto_end_turn
        self._session = None
        self._client = None
        self._cm = None

    async def connect(self):
        """Conecta ao Gemini Live API."""
        try:
            from google import genai
            from google.genai import types
        except ImportError:
            raise ImportError("google-genai não instalado. pip install google-genai")

        if not self._api_key:
            raise ValueError("GEMINI_API_KEY não definida")

        import httpx
        proxy_url = os.environ.get("HTTPS_PROXY") or os.environ.get("ALL_PROXY")
        http_options = {}
        if proxy_url:
            print(f"[GEMINI] Usando proxy: {proxy_url}")
            http_options["httpx_client"] = httpx.Client(proxy=proxy_url)
            http_options["httpx_async_client"] = httpx.AsyncClient(proxy=proxy_url)

        self._client = genai.Client(
            api_key=self._api_key,
            http_options=http_options or None,
        )

        config = types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name="Puck"
                    )
                )
            ),
            system_instruction=types.Content(
                parts=[types.Part(text=self._system_prompt)]
            ),
            tools=get_tool_declarations(),
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    disabled=False,
                    startOfSpeechSensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
                    endOfSpeechSensitivity=types.EndSensitivity.END_SENSITIVITY_LOW,
                    prefixPaddingMs=500,
                    silenceDurationMs=1500,
                ),
            ),
        )

        self._cm = self._client.aio.live.connect(
            model=self._model,
            config=config,
        )
        self._session = await self._cm.__aenter__()
        print(f"[GEMINI] Conectado ao Live API (modelo: {self._model})")

    async def send_audio(self, pcm_data: bytes):
        """Envia áudio PCM pro Gemini (streaming contínuo com VAD)."""
        if not self._session:
            return
        from google.genai import types
        await self._session.send_realtime_input(
            audio=types.Blob(data=pcm_data, mime_type="audio/pcm;rate=16000")
        )

    async def send_tool_response(self, response: dict):
        """Envia resposta de ferramenta pro Gemini."""
        if not self._session:
            return
        from google.genai import types
        await self._session.send_tool_response(
            function_responses=[
                types.FunctionResponse(
                    name=response["name"],
                    id=response.get("id", ""),
                    response=response["response"],
                )
            ]
        )

    async def end_turn(self):
        """Sinaliza fim do turno de áudio."""
        if not self._session:
            return
        from google.genai import types
        await self._session.send_client_content(
            turn_complete=True,
        )
        print("[GEMINI] Turno finalizado")

    async def receive(self) -> AsyncGenerator[dict, None]:
        """
        Recebe streaming de resposta do Gemini.

        Yields dict com: audio, text, tool_call, turn_complete
        """
        if not self._session:
            return

        from google.genai import types

        try:
            async for message in self._session.receive():
                result = {"audio": None, "text": None, "tool_call": None,
                          "turn_complete": False}

                if message.server_content is not None:
                    if message.server_content.model_turn is not None:
                        for part in message.server_content.model_turn.parts:
                            if part.inline_data:
                                result["audio"] = part.inline_data.data
                                mime = (part.inline_data.mime_type or "")
                                if "rate=" in mime:
                                    result["audio_sr"] = int(mime.split("rate=")[1])
                                else:
                                    result["audio_sr"] = 24000

                    if message.server_content.output_transcription:
                        if message.server_content.output_transcription.text:
                            result["text"] = message.server_content.output_transcription.text

                    if message.server_content.turn_complete:
                        result["turn_complete"] = True

                if message.tool_call is not None:
                    for fc in message.tool_call.function_calls:
                        result["tool_call"] = {
                            "id": fc.id,
                            "name": fc.name,
                            "args": dict(fc.args),
                        }

                yield result

        except Exception as e:
            print(f"[GEMINI] Erro no receive: {e}")
            print(traceback.format_exc())

    async def close(self):
        """Fecha a sessão."""
        try:
            if self._session:
                await self._session.close()
                self._session = None
        except Exception as e:
            print(f"[GEMINI] Erro ao fechar sessão: {e}")

        try:
            if self._cm:
                await self._cm.__aexit__(None, None, None)
                self._cm = None
        except Exception as e:
            print(f"[GEMINI] Erro ao sair do context manager: {e}")

        print("[GEMINI] Sessão fechada")


# ─── Classificação de Emoção ──────────────────────────────────────────────────

def classify_emotion(text: str) -> str:
    """Classifica emoção via Ollama local."""
    if not text or len(text.strip()) < 3:
        return "neutral"
    try:
        proc = sp.run(
            ["ollama", "run", "llama3.1:8b",
             f"Classifique a emoção da frase em APENAS uma palavra: happy, sad, angry, ou neutral. Responda só a palavra.\n\nFrase: {text}"],
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=10,
        )
        result = (proc.stdout or "").strip().lower()
        for emo in ["happy", "sad", "angry", "neutral"]:
            if emo in result:
                return emo
        return "neutral"
    except Exception:
        return "neutral"


# ─── Integração com Hermes ────────────────────────────────────────────────────

_HERMES_HOME = os.path.expanduser("~/AppData/Local/hermes")
_MEMORY_FILE = os.path.join(_HERMES_HOME, "MEMORY.md")
_USER_FILE = os.path.join(_HERMES_HOME, "USER.md")


async def call_hermes(function_name: str, args: dict) -> str:
    """
    Executa ferramentas integradas com Hermes (memória, habilidades).

    Gemini usa function calling, o servidor executa localmente.
    Versão assíncrona — não bloqueia o event loop.
    Retorna string com resultado ou mensagem de erro.
    """
    try:
        if function_name == "get_time":
            import datetime
            return datetime.datetime.now().strftime("%d/%m/%Y %H:%M:%S")

        elif function_name == "memory_save":
            content = args.get("content", "")
            if not content:
                return "Nada a salvar."
            with open(_MEMORY_FILE, "a", encoding="utf-8") as f:
                f.write(f"- {content}\n")
            return f"Salvo na memória: {content[:80]}"

        elif function_name == "memory_search":
            query = args.get("query", "").lower()
            if not os.path.isfile(_MEMORY_FILE):
                return "Nenhuma memória salva ainda."
            with open(_MEMORY_FILE, encoding="utf-8") as f:
                lines = [l.strip() for l in f if query in l.lower()]
            if lines:
                return "\n".join(lines[-5:])
            return f"Nada encontrado para '{query}'."

        elif function_name == "user_profile_get":
            query = args.get("query", "").lower()
            if not os.path.isfile(_USER_FILE):
                return "Nenhum perfil encontrado."
            with open(_USER_FILE, encoding="utf-8") as f:
                lines = [l.strip() for l in f if query in l.lower()]
            return "\n".join(lines[-5:]) if lines else f"Nada no perfil sobre '{query}'."

        elif function_name == "skill_search":
            query = args.get("query", "")
            proc = sp.run(
                [HERMES_BIN, "skills", "list"],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=15,
            )
            if proc.returncode != 0:
                return f"Erro: {proc.stderr[:200]}"
            out = proc.stdout or ""
            lines = [l for l in out.split("\n") if query.lower() in l.lower()]
            return "\n".join(lines[:5]) if lines else "Nenhuma skill encontrada."

        elif function_name == "hermes_run":
            task = args.get("task", "")
            if not task:
                return "Nenhuma tarefa especificada."
            # Usa provider padrao do Hermes (DeepSeek, chave separada do Live API)
            # pra nao competir com a cota do Gemini
            env = os.environ.copy()
            proc = await asyncio.to_thread(
                sp.run,
                [HERMES_BIN, "chat", "-q", task,
                 "-t", "web,terminal,file,memory"],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=None, env=env,
            )
            out = (proc.stdout or "") + (proc.stderr or "")
            # Extrai só a resposta final (remove artifacts do Hermes)
            lines = out.split("\n")
            skip_patterns = ["┊", "╭─", "╰─", "──", "Resume this session",
                             "Initializing", "Query:", "Session:", "Duration:",
                             "Messages:", "┃", "━━", "┄"]
            result_lines = []
            for l in lines:
                stripped = l.strip()
                if not stripped:
                    continue
                should_skip = False
                for pat in skip_patterns:
                    if pat in l or pat in stripped:
                        should_skip = True
                        break
                if not should_skip:
                    result_lines.append(stripped)
            clean = "\n".join(result_lines).strip()
            return clean[:3000] or f"Comando executado (código {proc.returncode})"

        else:
            return f"Ferramenta '{function_name}' não implementada."

    except FileNotFoundError:
        return f"Comando Hermes não encontrado: {HERMES_BIN}"
    except Exception as e:
        return f"Erro ao executar {function_name}: {e}"


def get_tool_declarations():
    """Retorna declarações de ferramentas pro Gemini."""
    from google.genai import types

    return [
        types.Tool(
            function_declarations=[
                {
                    "name": "get_time",
                    "description": "Obter data e hora atual.",
                    "parameters": {
                        "type": "object",
                        "properties": {}
                    }
                },
                {
                    "name": "memory_save",
                    "description": "Salvar uma informação na memória persistente do Hermes para usar depois (ex: nome do usuário, preferências, dados importantes).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "content": {
                                "type": "string",
                                "description": "Conteúdo a ser salvo na memória (ex: 'nome do usuário é João', 'time favorito é Corinthians')"
                            }
                        },
                        "required": ["content"]
                    }
                },
                {
                    "name": "memory_search",
                    "description": "Buscar informações na memória persistente do Hermes.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "O que buscar na memória"
                            }
                        },
                        "required": ["query"]
                    }
                },
                {
                    "name": "user_profile_get",
                    "description": "Consultar informações do perfil do usuário no Hermes.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "O que buscar no perfil (ex: 'nome', 'preferencias')"
                            }
                        },
                        "required": ["query"]
                    }
                },
                {
                    "name": "skill_search",
                    "description": "Listar e buscar skills/habilidades disponíveis no Hermes.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Termo para filtrar skills"
                            }
                        },
                        "required": ["query"]
                    }
                },
                {
                    "name": "hermes_run",
                    "description": "Executar qualquer tarefa usando o Hermes Agent — pesquisa na web, cria arquivos, executa código, gerencia skills, etc. Use para tudo que as outras ferramentas não cobrirem.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "task": {
                                "type": "string",
                                "description": "Descrição da tarefa a ser executada pelo Hermes (ex: 'pesquise sobre X', 'crie um arquivo Y', 'liste minhas skills')"
                            }
                        },
                        "required": ["task"]
                    }
                },
            ]
        )
    ]
