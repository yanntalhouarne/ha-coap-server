"""The AI services the assistant (assistant.py) can ask, each with the user's own key: Claude
(Anthropic's SDK), Gemini (Google's REST API), and the services that take OpenAI's chat format
(OpenAI, Grok from xAI, a local Ollama, or another one at its address).

Each one keeps a conversation in its own format (a list of messages, as its API takes them back),
and does one turn at a time: the model's answer streamed as it's written, and the tools it wants
called. The assistant runs the tools and gives their results back for the next turn.

Searching the web (Settings → AI assistant → Search the web): the service's own search, run on its
side, next to the app's tools: Claude's web search tool, and for OpenAI and Grok their Responses API
(/responses) with its web_search tool, which their chat API (/chat/completions) doesn't take. Gemini,
Ollama and the other services answer from what the model knows."""

import json
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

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
# The services that can search the web next to the app's tools
SEARCH_SERVICES = ("claude", "openai", "grok")
MAX_SEARCHES = 5   # Claude's searches in one turn, at most (each is billed)
# Claude models before 4.6 take the basic web search tool; the others the newer one
OLD_CLAUDE = re.compile(r"^claude-(3|(opus|sonnet|haiku)-4(-[0-5])?(-\d{8})?$)")


def claude_search_tool(model):
    kind = "web_search_20250305" if OLD_CLAUDE.match(model or "") else "web_search_20260318"
    return {"type": kind, "name": "web_search", "max_uses": MAX_SEARCHES}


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
    paused: bool = False                           # the service paused its own work (its searches): ask again
    searches: list = field(default_factory=list)   # what it searched the web for, on its side
    search_unavailable: bool = False               # the model wouldn't take web search: answered without it


def _sources_line(sources, text):
    """'Sources: [site](url) · …' for the pages an answer cites that it doesn't link already, or ''."""
    seen, links = set(), []
    for url, title in sources:
        if not url or url in seen or url in text or not url.startswith("https://"):
            continue
        seen.add(url)
        label = title if title and not title.isdigit() else urlparse(url).netloc.removeprefix("www.")
        links.append(f"[{label.replace('[', '(').replace(']', ')')}]({url})")
    return f"\n\nSources: {' · '.join(links[:8])}" if links else ""


async def _no_status(_text):
    return None


def _json_arguments(text):
    try:
        value = json.loads(text or "{}")
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


# ------------------------------------------------------------------ Claude


class ClaudeService:
    def __init__(self, key, model, client_factory=None, search=False):
        self.key, self.model = key, model or DEFAULT_MODEL["claude"]
        self.search = search
        self._client_factory = client_factory  # the tests: an HTTP client (httpx2) with a fake Anthropic
        self._client = None
        self.container = None  # the newer web search filters its results in a container: kept for a paused turn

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

    async def turn(self, messages, system, tools, on_text, on_status=_no_status):
        params = {"model": self.model, "max_tokens": MAX_TOKENS, "system": system,
                  "tools": self.tools(tools) + ([claude_search_tool(self.model)] if self.search else []),
                  "messages": messages, "cache_control": {"type": "ephemeral"}}
        if self.container:
            params["extra_body"] = {"container": self.container}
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
                    elif event.type == "content_block_start":  # what it's doing, while nothing is written
                        kind = getattr(event.content_block, "type", "")
                        if kind == "server_tool_use":
                            await on_status("Searching the web…")
                        elif kind in ("thinking", "redacted_thinking"):
                            await on_status("Thinking…")
                message = await stream.get_final_message()
        except ValueError as exc:  # a tool call's input it couldn't read at all: the turn is asked again
            raise AIError(f"The model's answer couldn't be read ({exc}): ask again") from exc
        except Exception as exc:  # noqa: BLE001
            error = self._error(exc)
            if error is None:
                raise
            raise error from exc
        # The whole answer goes back as it came (its thinking and searches included): the next turn needs it
        messages.append({"role": "assistant", "content": message.content})
        container = getattr(message, "container", None)
        if container is not None and getattr(container, "id", None):
            self.container = container.id
        usage = message.usage
        turn = Turn(text="".join(b.text for b in message.content if b.type == "text"),
                    input_tokens=(usage.input_tokens or 0) + (getattr(usage, "cache_read_input_tokens", 0) or 0)
                    + (getattr(usage, "cache_creation_input_tokens", 0) or 0),
                    output_tokens=usage.output_tokens or 0)
        turn.searches = [str((b.input or {}).get("query", "")) for b in message.content
                         if b.type == "server_tool_use" and b.name == "web_search" and isinstance(b.input, dict)]
        sources = [(getattr(c, "url", None), getattr(c, "title", None)) for b in message.content if b.type == "text"
                   for c in (getattr(b, "citations", None) or [])]
        line = _sources_line(sources, turn.text)
        if line:
            await on_text(line)
            turn.text += line
        if message.stop_reason == "pause_turn":  # its searches took long: the next request carries on
            turn.paused = True
            return turn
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

    async def turn(self, messages, system, tools, on_text, on_status=_no_status):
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


# ------------------------------------------------------------------ the Responses API (OpenAI, Grok: with web search)


class ResponsesService(OpenAIFormatService):
    """OpenAI's Responses API, which Grok (xAI) takes too: the app's tools and the service's own web
    search in one request. Stateless (store: false): the conversation is the list of input items,
    each answer's output items added as they came (its reasoning, encrypted, and its searches), then
    the tools' results."""

    def __init__(self, key, model, base_url, label="The service", client_factory=None, search=True):
        super().__init__(key, model, base_url, label, client_factory)
        self.search = search
        self.include = True   # the reasoning, encrypted, to send back: a model that doesn't reason may refuse it

    def tools(self, definitions):
        tools = [{"type": "function", "name": t["name"], "description": t["description"], "parameters": t["parameters"]}
                 for t in definitions]
        return tools + ([{"type": "web_search"}] if self.search else [])

    @staticmethod
    def add_user(messages, text):
        messages.append({"role": "user", "content": text})

    @staticmethod
    def add_results(messages, results):
        for call, text, _ in results:
            messages.append({"type": "function_call_output", "call_id": call.id, "output": text})

    def _body(self, messages, system, tools):
        body = {"model": self.model, "instructions": system, "input": messages, "tools": self.tools(tools),
                "stream": True, "store": False}
        if self.include:
            body["include"] = ["reasoning.encrypted_content"]
        return body

    async def _stream(self, body, on_text, on_status=_no_status):
        """(the final response, the output items seen, whether its text was streamed): None for the response
        when the service answered with an error (raised), or (status, body) of a refusal to retry."""
        items, streamed, final = [], False, None
        async with await self._request("POST", "/responses", json=body) as response:
            if response.status_code != 200:
                return None, (response.status_code, (await response.aread()).decode("utf-8", "replace")), False
            async for event in _sse(response):
                kind = event.get("type", "")
                if kind == "response.output_text.delta" and event.get("delta"):
                    streamed = True
                    await on_text(event["delta"])
                elif kind == "response.output_item.added" and isinstance(event.get("item"), dict):
                    added = event["item"].get("type")
                    if added == "web_search_call":
                        await on_status("Searching the web…")
                    elif added == "reasoning":
                        await on_status("Thinking…")
                elif kind == "response.output_item.done" and isinstance(event.get("item"), dict):
                    items.append(event["item"])
                elif kind in ("response.completed", "response.incomplete", "response.failed"):
                    final = event.get("response") or {}
                elif kind == "error" or event.get("error") and not kind.startswith("response."):
                    raise AIError(f"{self.label}: {_error_text(200, json.dumps(event))}")
        return final, items, streamed

    async def turn(self, messages, system, tools, on_text, on_status=_no_status):
        import httpx
        if not self.model:
            raise AIError("Pick a model first (Settings → AI assistant)")
        turn = Turn()
        try:
            for _ in range(3):  # again without what the model refused: the encrypted reasoning, then web search
                final, items, streamed = await self._stream(self._body(messages, system, tools), on_text, on_status)
                if final is not None:
                    break
                status, text = items
                lowered = text.lower()
                if status == 400 and self.include and ("encrypted" in lowered or "include" in lowered):
                    self.include = False
                elif status == 400 and self.search and ("web_search" in lowered or "tool" in lowered):
                    self.search, turn.search_unavailable = False, True
                else:
                    raise self._status_error(status, text)
            else:
                raise self._status_error(*items)
        except httpx.HTTPError as exc:
            raise AIError(f"{self.label} can't be reached at {self.base_url}: {exc}") from exc
        if final is None:
            raise AIError(f"{self.label}'s answer stopped before its end: ask again")
        if final.get("status") == "failed" or final.get("error"):
            raise AIError(f"{self.label}: {_error_text(200, json.dumps(final.get('error') or final))}")
        output = final.get("output") or items
        usage = final.get("usage") or {}
        turn.input_tokens = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
        turn.output_tokens = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
        texts, sources, refused = [], [], False
        for item in output:
            if item.get("type") == "message":
                for part in item.get("content") or []:
                    if part.get("type") == "output_text":
                        texts.append(part.get("text") or "")
                        sources += [(a.get("url"), a.get("title")) for a in part.get("annotations") or []
                                    if a.get("type") == "url_citation"]
                    elif part.get("type") == "refusal":
                        refused = True
            elif item.get("type") == "web_search_call":
                action = item.get("action") or {}
                queries = action.get("queries") or ([action["query"]] if action.get("query") else [])
                turn.searches += [str(q) for q in queries] or ["(a search)"]
        turn.text = "".join(texts)
        if turn.text and not streamed:  # a service that sends its text only at the end
            await on_text(turn.text)
        line = _sources_line(sources, turn.text)
        if line:
            await on_text(line)
            turn.text += line
        messages.extend(output)  # every item as it came: the next request needs them, in order
        reason = (final.get("incomplete_details") or {}).get("reason", "")
        if final.get("status") == "incomplete":
            turn.stopped = "refusal" if reason == "content_filter" else "length"
            return turn
        if refused and not turn.text:
            turn.stopped = "refusal"
            return turn
        for i, item in enumerate(i for i in output if i.get("type") == "function_call"):
            arguments = _json_arguments(item.get("arguments"))
            turn.calls.append(ToolCall(item.get("call_id") or f"call_{len(messages)}_{i}", item.get("name", ""),
                                       arguments or {}, "" if arguments is not None else item.get("arguments") or "(none)"))
        return turn


# ------------------------------------------------------------------ Gemini


def _gemini_schema(schema):
    """A tool's parameters as Gemini takes them (OpenAPI's subset: no additionalProperties)."""
    if isinstance(schema, dict):
        kind = schema.get("type")
        if isinstance(kind, list):  # ["integer", "null"]: Gemini's way is "nullable"
            schema = {**schema, "type": next(t for t in kind if t != "null"), **({"nullable": True} if "null" in kind else {})}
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

    async def turn(self, messages, system, tools, on_text, on_status=_no_status):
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
                            elif part.get("thought"):
                                await on_status("Thinking…")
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


def make_service(service_id, key, model, base_url="", client_factory=None, search=False):
    """search: with the service's own web search, where it has one (SEARCH_SERVICES)."""
    info = SERVICE.get(service_id)
    if info is None:
        raise AIError("Choose an AI service first (Settings → AI assistant)")
    search = search and service_id in SEARCH_SERVICES
    if info["kind"] == "anthropic":
        return ClaudeService(key, model, client_factory, search=search)
    if info["kind"] == "gemini":
        return GeminiService(key, model, base_url or info["base_url"], client_factory)
    if search:
        return ResponsesService(key, model, base_url or info["base_url"], info["who"], client_factory)
    return OpenAIFormatService(key, model, base_url or info["base_url"], info["who"], client_factory)
