"""The AI services the assistant (assistant.py) can ask, each with the user's own key: Claude
(Anthropic's SDK), Gemini (Google's REST API), and the services that take OpenAI's chat format
(OpenAI, Grok from xAI, a local Ollama, or another one at its address).

Each one keeps a conversation in its own format (a list of messages, as its API takes them back),
and does one turn at a time: the model's answer streamed as it's written, and the tools it wants
called. The assistant runs the tools and gives their results back for the next turn."""

import json
import logging
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

# The services, in Settings' order: (id, label, who (in messages), kind, default address, key needed,
# where to get a key)
SERVICES = [
    ("claude", "Claude (Anthropic)", "Anthropic", "anthropic", "", True, "platform.claude.com → API keys"),
    ("openai", "ChatGPT models (OpenAI)", "OpenAI", "openai", "https://api.openai.com/v1", True,
     "platform.openai.com → API keys"),
    ("grok", "Grok (xAI)", "xAI", "openai", "https://api.x.ai/v1", True, "console.x.ai → API keys"),
    ("gemini", "Gemini (Google)", "Google", "gemini", "https://generativelanguage.googleapis.com/v1beta", True,
     "aistudio.google.com → Get API key"),
    ("ollama", "Ollama (a model on your own computer)", "Ollama", "openai", "http://localhost:11434/v1", False,
     "no key: the address of the computer running Ollama"),
    ("custom", "Another service with OpenAI's format", "The service", "openai", "", False,
     "its address, and its key if it takes one"),
]
SERVICE = {s[0]: {"id": s[0], "label": s[1], "who": s[2], "kind": s[3], "base_url": s[4], "key_needed": s[5],
                  "key_hint": s[6]} for s in SERVICES}
DEFAULT_MODEL = {"claude": "claude-opus-5-5"}
# Claude models a refusal of the safety classifiers is answered again by another model (the API's
# server-side fallback), the newest ones: the others don't take it
FALLBACK_MODELS = ("claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1")
MAX_TOKENS = 16000
TIMEOUT_S = 180
# Model lists also hold models that can't chat: left out (OpenAI's, by their name)
NOT_CHAT = ("embed", "tts", "whisper", "dall-e", "image", "audio", "realtime", "moderation", "transcribe", "search",
            "davinci", "babbage", "sora", "computer-use", "codex")


class AIError(Exception):
    """Something the user can act on: shown as it is."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict
    bad_arguments: str = ""   # arguments that weren't JSON (the call is answered with an error)


@dataclass
class Turn:
    text: str = ""
    calls: list = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    stopped: str = ""   # "" (answered or calling tools), "length" (cut off), "refusal" (declined)


def _json_arguments(text):
    try:
        value = json.loads(text or "{}")
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


# ------------------------------------------------------------------ Claude


class ClaudeService:
    def __init__(self, key, model, client_factory=None):
        self.key, self.model = key, model or DEFAULT_MODEL["claude"]
        self._client_factory = client_factory  # the tests: an HTTP client (httpx2) with a fake Anthropic
        self._client = None

    def client(self):
        if self._client is None:
            try:
                import anthropic
            except ImportError as exc:  # an install without it: pip install -r requirements.txt
                raise AIError("Anthropic's library isn't installed (pip install anthropic)") from exc
            extra = {"http_client": self._client_factory()} if self._client_factory else {}
            self._client = anthropic.AsyncAnthropic(api_key=self.key, timeout=TIMEOUT_S, max_retries=2, **extra)
        return self._client

    async def close(self):
        if self._client is not None:
            await self._client.close()
            self._client = None

    def _error(self, exc):
        import anthropic
        if isinstance(exc, anthropic.AuthenticationError):
            return AIError("Anthropic refused the key: check it in Settings → AI assistant")
        if isinstance(exc, anthropic.PermissionDeniedError):
            return AIError(f"Anthropic refused this: {exc.message}")
        if isinstance(exc, anthropic.NotFoundError):
            return AIError(f"Anthropic doesn't know the model {self.model}: pick another in Settings → AI assistant")
        if isinstance(exc, anthropic.RateLimitError):
            return AIError("Anthropic's rate limit: wait a minute, then ask again")
        if isinstance(exc, anthropic.APIStatusError):
            return AIError(f"Anthropic answered {exc.status_code}: {exc.message}")
        if isinstance(exc, anthropic.APIConnectionError):
            return AIError("Anthropic can't be reached: is this computer online?")
        return None

    async def models(self):
        try:
            return [{"id": m.id, "name": m.display_name or m.id} async for m in self.client().models.list()]
        except Exception as exc:  # noqa: BLE001 (its errors, in words)
            raise (self._error(exc) or exc) from exc

    @staticmethod
    def tools(definitions):
        return [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"],
                 "eager_input_streaming": True} for t in definitions]

    @staticmethod
    def add_user(messages, text):
        messages.append({"role": "user", "content": text})

    @staticmethod
    def add_results(messages, results):
        """[(call, text, is_error)]: one user message with every result (the turn's calls answered together)."""
        messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": call.id, "content": text, **({"is_error": True} if error else {})}
            for call, text, error in results]})

    async def turn(self, messages, system, tools, on_text):
        params = {"model": self.model, "max_tokens": MAX_TOKENS, "system": system, "tools": self.tools(tools),
                  "messages": messages, "cache_control": {"type": "ephemeral"}}
        client = self.client()
        try:
            if self.model in FALLBACK_MODELS:
                manager = client.beta.messages.stream(**params, betas=["server-side-fallback-2026-07-01"],
                                                      fallbacks="default")
            else:
                manager = client.messages.stream(**params)
            async with manager as stream:
                async for event in stream:
                    if event.type == "text":
                        await on_text(event.text)
                message = await stream.get_final_message()
        except ValueError as exc:  # a tool call's input it couldn't read at all: the turn is asked again
            raise AIError(f"The model's answer couldn't be read ({exc}): ask again") from exc
        except Exception as exc:  # noqa: BLE001
            error = self._error(exc)
            if error is None:
                raise
            raise error from exc
        # The whole answer goes back as it came (its thinking included): the next turn needs it
        messages.append({"role": "assistant", "content": message.content})
        usage = message.usage
        turn = Turn(text="".join(b.text for b in message.content if b.type == "text"),
                    input_tokens=(usage.input_tokens or 0) + (getattr(usage, "cache_read_input_tokens", 0) or 0)
                    + (getattr(usage, "cache_creation_input_tokens", 0) or 0),
                    output_tokens=usage.output_tokens or 0)
        if message.stop_reason == "refusal":
            turn.stopped = "refusal"
            return turn
        if message.stop_reason == "max_tokens":
            turn.stopped = "length"
            return turn  # a tool call cut off isn't run
        turn.calls = [ToolCall(b.id, b.name, b.input if isinstance(b.input, dict) else {},
                               "" if isinstance(b.input, dict) else json.dumps(b.input))
                      for b in message.content if b.type == "tool_use"]
        return turn


# ------------------------------------------------------------------ OpenAI's format (OpenAI, Grok, Ollama...)


async def _sse(response):
    """The data of each server-sent event, as JSON (the end marker and blank lines skipped)."""
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            yield json.loads(data)
        except ValueError:
            continue


def _error_text(status, body):
    try:
        error = json.loads(body)
        if isinstance(error, list) and error:
            error = error[0]
        error = error.get("error", error)
        message = error.get("message") if isinstance(error, dict) else str(error)
    except (ValueError, AttributeError):
        message = body[:300]
    return message or f"HTTP {status}"


class OpenAIFormatService:
    def __init__(self, key, model, base_url, label="The service", client_factory=None):
        self.key, self.model, self.label = key, model, label
        self.base_url = (base_url or "").rstrip("/")
        self._client_factory = client_factory  # the tests give a fake service
        self._client = None

    def client(self):
        if self._client is None:
            import httpx
            self._client = self._client_factory() if self._client_factory else httpx.AsyncClient(
                timeout=httpx.Timeout(TIMEOUT_S, connect=10.0))
        return self._client

    async def close(self):
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def headers(self):
        return {"Authorization": f"Bearer {self.key}"} if self.key else {}

    def _status_error(self, status, body):
        if status in (401, 403):
            return AIError(f"{self.label} refused the key: check it in Settings → AI assistant")
        if status == 404:
            return AIError(f"{self.label} doesn't know the model {self.model} (or its address is wrong): check them "
                           "in Settings → AI assistant")
        if status == 429:
            return AIError(f"{self.label}: too many requests, or no credit left ({_error_text(status, body)})")
        return AIError(f"{self.label} answered {status}: {_error_text(status, body)}")

    async def _request(self, method, path, **kwargs):
        import httpx
        if not self.base_url:
            raise AIError("Set the service's address first (Settings → AI assistant)")
        try:
            return self.client().stream(method, self.base_url + path, headers=self.headers(), **kwargs)
        except httpx.HTTPError as exc:
            raise AIError(f"{self.label} can't be reached at {self.base_url}: {exc}") from exc

    async def models(self):
        import httpx
        try:
            async with await self._request("GET", "/models") as response:
                body = (await response.aread()).decode("utf-8", "replace")
                if response.status_code != 200:
                    raise self._status_error(response.status_code, body)
        except httpx.HTTPError as exc:
            raise AIError(f"{self.label} can't be reached at {self.base_url}: {exc}") from exc
        try:
            data = json.loads(body).get("data") or []
        except (ValueError, AttributeError):
            raise AIError(f"{self.label}'s model list isn't what was expected: is the address right?") from None
        ids = sorted({str(m.get("id")) for m in data if isinstance(m, dict) and m.get("id")})
        return [{"id": i, "name": i} for i in ids if not any(word in i.lower() for word in NOT_CHAT)]

    @staticmethod
    def tools(definitions):
        return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                  "parameters": t["parameters"]}} for t in definitions]

    @staticmethod
    def add_user(messages, text):
        messages.append({"role": "user", "content": text})

    @staticmethod
    def add_results(messages, results):
        for call, text, _ in results:
            messages.append({"role": "tool", "tool_call_id": call.id, "content": text})

    async def turn(self, messages, system, tools, on_text):
        import httpx
        if not self.model:
            raise AIError("Pick a model first (Settings → AI assistant)")
        body = {"model": self.model, "messages": [{"role": "system", "content": system}, *messages],
                "tools": self.tools(tools), "stream": True, "stream_options": {"include_usage": True}}
        turn, text, calls, finish = Turn(), [], {}, ""
        try:
            async with await self._request("POST", "/chat/completions", json=body) as response:
                if response.status_code != 200:
                    raise self._status_error(response.status_code, (await response.aread()).decode("utf-8", "replace"))
                async for chunk in _sse(response):
                    if chunk.get("error"):
                        raise AIError(f"{self.label}: {_error_text(200, json.dumps(chunk))}")
                    usage = chunk.get("usage") or {}
                    if usage:
                        turn.input_tokens = usage.get("prompt_tokens") or turn.input_tokens
                        turn.output_tokens = usage.get("completion_tokens") or turn.output_tokens
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            text.append(delta["content"])
                            await on_text(delta["content"])
                        for part in delta.get("tool_calls") or []:
                            call = calls.setdefault(part.get("index", len(calls)), {"id": "", "name": "", "arguments": ""})
                            call["id"] = part.get("id") or call["id"]
                            function = part.get("function") or {}
                            call["name"] = function.get("name") or call["name"]
                            call["arguments"] += function.get("arguments") or ""
                        finish = choice.get("finish_reason") or finish
        except httpx.HTTPError as exc:
            raise AIError(f"{self.label} can't be reached at {self.base_url}: {exc}") from exc
        turn.text = "".join(text)
        ordered = [calls[i] for i in sorted(calls)]
        for i, call in enumerate(ordered):
            call["id"] = call["id"] or f"call_{len(messages)}_{i}"
        messages.append({"role": "assistant", "content": turn.text or None, **({"tool_calls": [
            {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
            for c in ordered]} if ordered else {})})
        if finish == "length":
            turn.stopped = "length"
            return turn
        if finish == "content_filter":
            turn.stopped = "refusal"
            return turn
        for call in ordered:
            arguments = _json_arguments(call["arguments"])
            turn.calls.append(ToolCall(call["id"], call["name"], arguments or {},
                                       "" if arguments is not None else call["arguments"] or "(none)"))
        return turn


# ------------------------------------------------------------------ Gemini


def _gemini_schema(schema):
    """A tool's parameters as Gemini takes them (OpenAPI's subset: no additionalProperties)."""
    if isinstance(schema, dict):
        return {k: _gemini_schema(v) for k, v in schema.items() if k != "additionalProperties"}
    if isinstance(schema, list):
        return [_gemini_schema(v) for v in schema]
    return schema


class GeminiService(OpenAIFormatService):
    def __init__(self, key, model, base_url="", client_factory=None):
        super().__init__(key, model, base_url or SERVICE["gemini"]["base_url"], "Google", client_factory)

    def headers(self):
        return {"x-goog-api-key": self.key} if self.key else {}

    def _status_error(self, status, body):
        if (status == 400 and "API_KEY" in body) or status in (401, 403):
            return AIError("Google refused the key: check it in Settings → AI assistant")
        return super()._status_error(status, body)

    async def models(self):
        import httpx
        try:
            async with await self._request("GET", "/models", params={"pageSize": 1000}) as response:
                body = (await response.aread()).decode("utf-8", "replace")
                if response.status_code != 200:
                    raise self._status_error(response.status_code, body)
        except httpx.HTTPError as exc:
            raise AIError(f"Gemini can't be reached: {exc}") from exc
        try:
            models = json.loads(body).get("models") or []
        except (ValueError, AttributeError):
            raise AIError("Gemini's model list isn't what was expected") from None
        found = []
        for m in models:
            if "generateContent" in (m.get("supportedGenerationMethods") or []):
                model_id = str(m.get("name", "")).removeprefix("models/")
                if model_id and not any(word in model_id.lower() for word in NOT_CHAT):
                    found.append({"id": model_id, "name": m.get("displayName") or model_id})
        return found

    @staticmethod
    def tools(definitions):
        declarations = []
        for t in definitions:
            declaration = {"name": t["name"], "description": t["description"]}
            if t["parameters"].get("properties"):
                declaration["parameters"] = _gemini_schema(t["parameters"])
            declarations.append(declaration)
        return [{"functionDeclarations": declarations}]

    @staticmethod
    def add_user(messages, text):
        messages.append({"role": "user", "parts": [{"text": text}]})

    @staticmethod
    def add_results(messages, results):
        parts = []
        for call, text, error in results:
            try:
                value = json.loads(text)
            except ValueError:
                value = text
            response = {"error": value} if error else {"result": value}
            parts.append({"functionResponse": {"name": call.name, "response": response,
                                               **({"id": call.id} if not call.id.startswith("gemini_") else {})}})
        messages.append({"role": "user", "parts": parts})

    async def turn(self, messages, system, tools, on_text):
        import httpx
        if not self.model:
            raise AIError("Pick a model first (Settings → AI assistant)")
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": messages, "tools": self.tools(tools)}
        turn, parts, finish = Turn(), [], ""
        try:
            async with await self._request("POST", f"/models/{self.model}:streamGenerateContent",
                                           params={"alt": "sse"}, json=body) as response:
                if response.status_code != 200:
                    raise self._status_error(response.status_code, (await response.aread()).decode("utf-8", "replace"))
                async for chunk in _sse(response):
                    if chunk.get("error"):
                        raise AIError(f"Gemini: {_error_text(200, json.dumps(chunk))}")
                    usage = chunk.get("usageMetadata") or {}
                    if usage:
                        turn.input_tokens = usage.get("promptTokenCount") or turn.input_tokens
                        turn.output_tokens = ((usage.get("candidatesTokenCount") or 0)
                                              + (usage.get("thoughtsTokenCount") or 0)) or turn.output_tokens
                    if (chunk.get("promptFeedback") or {}).get("blockReason"):
                        finish = "SAFETY"
                    for candidate in chunk.get("candidates") or []:
                        for part in (candidate.get("content") or {}).get("parts") or []:
                            parts.append(part)  # as it came: a call's thought signature goes back with it
                            if part.get("text") and not part.get("thought"):
                                await on_text(part["text"])
                        finish = candidate.get("finishReason") or finish
        except httpx.HTTPError as exc:
            raise AIError(f"Gemini can't be reached: {exc}") from exc
        messages.append({"role": "model", "parts": parts or [{"text": ""}]})
        turn.text = "".join(p["text"] for p in parts if p.get("text") and not p.get("thought"))
        if finish == "MAX_TOKENS":
            turn.stopped = "length"
            return turn
        if finish in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION"):
            turn.stopped = "refusal"
            return turn
        for i, part in enumerate(p for p in parts if p.get("functionCall")):
            call = part["functionCall"]
            arguments = call.get("args")
            turn.calls.append(ToolCall(call.get("id") or f"gemini_{len(messages)}_{i}", call.get("name", ""),
                                       arguments if isinstance(arguments, dict) else {}))
        return turn


def make_service(service_id, key, model, base_url="", client_factory=None):
    info = SERVICE.get(service_id)
    if info is None:
        raise AIError("Choose an AI service first (Settings → AI assistant)")
    if info["kind"] == "anthropic":
        return ClaudeService(key, model, client_factory)
    if info["kind"] == "gemini":
        return GeminiService(key, model, base_url or info["base_url"], client_factory)
    return OpenAIFormatService(key, model, base_url or info["base_url"], info["who"], client_factory)
