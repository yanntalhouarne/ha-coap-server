"""The AI assistant (assistant.py, aiproviders.py): its tools on a fleet, the key kept private, a
question answered through each kind of service (made up here: no real service is asked)."""

import io
import json
import time
import zipfile

import httpx
import pytest

from hacoap_manager import aiactions, aiproviders, assistant, backup
from hacoap_manager.app import create_app, create_services

CHANGE = {"X-HACoap": "1"}
KEY = "sk-test-0123456789abcdef"


@pytest.fixture
def services(tmp_path):
    services = create_services(tmp_path / "data", discover=None)
    now = time.time()
    services.db.upsert_device("1a2b3c4d", name="ha-coap-1a2b3c4d", plant="basil", location="kitchen",
                              address="fd11::1", battery=80, soil_moisture=25, temperature=21, air_humidity=50,
                              last_seen=now, image_version="1.1.0", role="child", link_quality=3, parent_rssi=-60,
                              reset_cause="watchdog", boots=4)
    services.db.upsert_device("5e6f7a8b", name="ha-coap-5e6f7a8b", plant="orchid", address="fd11::2", battery=60,
                              soil_moisture=55, last_seen=now - 7200)
    for hours in range(72, -1, -3):
        services.db.add_reading("1a2b3c4d", 80 - (72 - hours) / 24, 25 + hours / 4, 50, 21, when=now - hours * 3600)
    services.db.add_activity("1a2b3c4d", "pump", "Pump started from the app (3 s)", when=now - 26 * 3600)
    services.db.add_activity("1a2b3c4d", "restart", "Restarted: the watchdog: it stopped responding", when=now - 5 * 3600)
    services.alerts.scan()
    yield services
    services.console.close()
    services.db.close()


@pytest.fixture
async def client(services):
    app = create_app(services, background_tasks=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8710") as client:
        yield client


def events_of(text):
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]


# ------------------------------------------------------------------ the tools


def test_every_tool_answers(services):
    clock = assistant.Clock(0)
    for tool in assistant.TOOLS:
        args = {"board": "basil"} if "board" in tool["parameters"].get("required", []) else {}
        text, error = assistant.run_tool(services, clock, tool["name"], args)
        assert not error, (tool["name"], text)
        assert len(text) < assistant.MAX_RESULT_CHARS
        json.loads(text)


def test_the_overview_has_what_a_question_needs(services):
    overview = json.loads(assistant.run_tool(services, assistant.Clock(0), "fleet_overview", {})[0])
    basil = next(b for b in overview["boards"] if b["name"] == "basil")
    assert basil["page"] == "#device/1a2b3c4d" and basil["room"] == "kitchen"
    assert basil["needs_water"] is True and basil["soil_moisture_pct"] == 25 and basil["battery_pct"] == 80
    assert overview["counts"]["boards"] == 2 and overview["counts"]["open_alerts"] >= 1
    orchid = next(b for b in overview["boards"] if b["name"] == "orchid")
    assert orchid["online"] is False and orchid["last_heard"] == "2 h ago"


def test_boards_are_found_by_any_of_their_names(services):
    for name in ("basil", "BASIL", "ha-coap-1a2b3c4d", "1a2b3c4d", "bas"):
        assert assistant.find_board(services, name)["device_id"] == "1a2b3c4d"
    with pytest.raises(assistant.ToolError, match="basil, orchid"):
        assistant.find_board(services, "fern")
    text, error = assistant.run_tool(services, assistant.Clock(0), "board_details", {"board": "fern"})
    assert error and "basil, orchid" in json.loads(text)["error"]


def test_the_tools_check_what_the_model_sends(services):
    clock = assistant.Clock(0)
    text, error = assistant.run_tool(services, clock, "board_readings", {})
    assert error and "board" in text
    text, error = assistant.run_tool(services, clock, "board_readings", {"board": "basil", "days": "2", "extra": 1})
    assert not error and json.loads(text)["each_row"] == "an hour (means)"
    assert assistant.run_tool(services, clock, "drop_tables", {})[1] is True


def test_times_are_in_the_users_time_zone():
    now = 1_800_000_000   # 2027-01-15 08:00 UTC
    clock = assistant.Clock(-120, now=now)   # UTC+2
    assert clock.at(now) == "2027-01-15 10:00"
    assert clock.ago(now - 3 * 3600) == "3 h ago"
    assert assistant.compact({"time": now, "x": None, "image_hash": "ab" * 32, "n": 1.23456, "days": 3}, clock) == \
        {"time": "2027-01-15 10:00", "image_hash": "abababababab", "n": 1.23, "days": 3}


# ------------------------------------------------------------------ the key


async def test_the_key_stays_private(client, services):
    response = await client.put("/api/assistant", json={"service": "grok", "model": "grok-4", "key": KEY}, headers=CHANGE)
    assert response.status_code == 200
    state = response.json()
    assert state["service"] == "grok" and state["model"] == "grok-4" and state["ready"]
    assert next(s for s in state["services"] if s["id"] == "grok")["key_set"]
    for text in (response.text, (await client.get("/api/assistant")).text, (await client.get("/api/status")).text,
                 (services.data_dir / "settings.json").read_text()):
        assert KEY not in text
    archive = zipfile.ZipFile(io.BytesIO(backup.create_backup(services.data_dir, services.db, services.settings)))
    assert assistant.KEYS_FILE not in archive.namelist()
    assert all(KEY.encode() not in archive.read(name) for name in archive.namelist())
    # null keeps it, "" removes it
    await client.put("/api/assistant", json={"service": "grok", "key": None}, headers=CHANGE)
    assert services.assistant.keys.get("grok") == KEY
    await client.put("/api/assistant", json={"service": "grok", "key": ""}, headers=CHANGE)
    assert services.assistant.keys.get("grok") == "" and not (services.data_dir / assistant.KEYS_FILE).exists()


async def test_settings_checks(client):
    assert (await client.put("/api/assistant", json={"service": "skynet"}, headers=CHANGE)).status_code == 400
    assert (await client.put("/api/assistant", json={"service": "ollama", "base_url": "ftp://x"},
                             headers=CHANGE)).status_code == 400
    state = (await client.put("/api/assistant", json={"service": "claude"}, headers=CHANGE)).json()
    assert state["model"] == "claude-opus-5-5" and not state["ready"]   # no key yet
    state = (await client.put("/api/assistant", json={"service": "ollama", "model": "llama3.3"}, headers=CHANGE)).json()
    assert state["ready"] and state["base_url"] == "http://localhost:11434/v1"   # Ollama takes no key
    assert (await client.post("/api/assistant/chat", json={"message": "hi"})).status_code == 403  # no X-HACoap


async def test_not_set_up_says_so(client):
    response = await client.post("/api/assistant/chat", json={"message": "How is basil?"}, headers=CHANGE)
    assert response.status_code == 200
    assert events_of(response.text) == [{"type": "error", "text": "Choose an AI service first (Settings → AI assistant)"}]


# ------------------------------------------------------------------ OpenAI's format (Grok here)


def sse(*chunks):
    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"


class FakeOpenAI:
    """A service in OpenAI's format: the first answer calls fleet_overview and board_readings (their
    arguments in pieces), the next one answers."""

    def __init__(self, status=200):
        self.requests, self.status = [], status

    def __call__(self, request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "grok-4"}, {"id": "grok-2-image"}, {"id": "grok-3-mini"}]})
        body = json.loads(request.content)
        self.requests.append({"body": body, "auth": request.headers.get("authorization")})
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "Incorrect API key provided"}})
        if len(self.requests) % 2:
            return httpx.Response(200, text=sse(
                {"choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [
                    {"index": 0, "id": "call_a", "type": "function", "function": {"name": "fleet_overview", "arguments": ""}},
                    {"index": 1, "id": "call_b", "type": "function", "function": {"name": "board_readings", "arguments": '{"board":'}}]}}]},
                {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 1, "function": {"arguments": ' "basil", "days": 3}'}}]}}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
                {"choices": [], "usage": {"prompt_tokens": 900, "completion_tokens": 40}}),
                headers={"content-type": "text/event-stream"})
        return httpx.Response(200, text=sse(
            {"choices": [{"index": 0, "delta": {"content": "Basil needs water: its soil is at **25 %**. "}}]},
            {"choices": [{"index": 0, "delta": {"content": "[basil](#device/1a2b3c4d)"}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 2500, "completion_tokens": 30}}),
            headers={"content-type": "text/event-stream"})


async def test_a_question_through_a_service_in_openais_format(client, services):
    fake = FakeOpenAI()
    services.assistant.client_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake))
    await client.put("/api/assistant", json={"service": "grok", "model": "grok-4", "key": KEY, "web_search": False},
                     headers=CHANGE)   # without web search: its chat API
    models = (await client.post("/api/assistant/models", json={}, headers=CHANGE)).json()["models"]
    assert [m["id"] for m in models] == ["grok-3-mini", "grok-4"]   # not the image model

    response = await client.post("/api/assistant/chat", json={"message": "Does anything need water?",
                                                              "utc_offset_min": -60}, headers=CHANGE)
    events = events_of(response.text)
    assert events[0]["type"] == "chat"
    assert [e["label"] for e in events if e["type"] == "tool"] == ["The fleet at a glance", "Reading the history of basil"]
    assert "".join(e["text"] for e in events if e["type"] == "text").startswith("Basil needs water")
    assert events[-1] == {"type": "done", "input_tokens": 3400, "output_tokens": 70}
    first, second = fake.requests[0], fake.requests[1]
    assert first["auth"] == f"Bearer {KEY}" and first["body"]["model"] == "grok-4" and first["body"]["stream"]
    assert first["body"]["messages"][0]["role"] == "system" and "Asked on" in first["body"]["messages"][1]["content"]
    assert {t["function"]["name"] for t in first["body"]["tools"]} == \
        {t["name"] for t in assistant.TOOLS} | {a["name"] for a in aiactions.ACTIONS}
    calls, *results = second["body"]["messages"][2:]
    assert [c["function"]["arguments"] for c in calls["tool_calls"]] == ["{}", '{"board": "basil", "days": 3}']
    assert [r["tool_call_id"] for r in results] == ["call_a", "call_b"]
    assert json.loads(results[1]["content"])["name"] == "basil"

    # A follow-up: the conversation goes on (its earlier turns sent again)
    chat_id = events[0]["id"]
    response = await client.post("/api/assistant/chat", json={"chat_id": chat_id, "message": "And the orchid?"},
                                 headers=CHANGE)
    assert events_of(response.text)[0] == {"type": "chat", "id": chat_id}
    assert len(fake.requests[2]["body"]["messages"]) == len(second["body"]["messages"]) + 2  # its answer, the question
    usage = (await client.get("/api/assistant")).json()["usage"]
    assert usage == [{"service": "grok", "model": "grok-4", "questions": 2, "input_tokens": 6800, "output_tokens": 140}]


async def test_a_refused_key_says_so_and_the_conversation_is_left_whole(client, services):
    fake = FakeOpenAI(status=401)
    services.assistant.client_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake))
    await client.put("/api/assistant", json={"service": "openai", "model": "gpt-5", "key": KEY}, headers=CHANGE)
    response = await client.post("/api/assistant/chat", json={"message": "hi"}, headers=CHANGE)
    events = events_of(response.text)
    assert events[-1] == {"type": "error", "text": "OpenAI refused the key: check it in Settings → AI assistant"}
    assert services.assistant.chats[events[0]["id"]].messages == []


# ------------------------------------------------------------------ changes, once the user clicks Do it


class ScriptedOpenAI:
    """A service in OpenAI's format that answers from a script: each item, the tool calls of one
    answer ([(name, arguments)]) or its text."""

    def __init__(self, *script):
        self.script, self.requests = list(script), []

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        step = self.script.pop(0)
        if isinstance(step, str):
            chunks = [{"choices": [{"index": 0, "delta": {"content": step}, "finish_reason": "stop"}]}]
        else:
            chunks = [{"choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": i, "id": f"call_{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
                for i, (name, args) in enumerate(step)]}, "finish_reason": "tool_calls"}]}]
        return httpx.Response(200, text=sse(*chunks, {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 10}}),
                              headers={"content-type": "text/event-stream"})


async def test_a_change_waits_for_do_it(client, services, monkeypatch):
    fake = ScriptedOpenAI(
        [("set_watering_target", {"board": "basil", "percent": 29}), ("beep_board", {"board": "orchid"}),
         ("set_plant_details", {"board": "orchid", "room": "bedroom"}), ("set_watering_target", {"board": "cactus", "percent": 20})],
        "I've proposed it: click Do it.",
        "Done, then.")
    services.assistant.client_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake))
    beeps = []

    async def ping(device_id):
        beeps.append(device_id)

    monkeypatch.setattr(services.inventory, "ping", ping)
    await client.put("/api/assistant", json={"service": "grok", "model": "grok-4", "key": KEY, "web_search": False},
                     headers=CHANGE)
    response = await client.post("/api/assistant/chat", json={"message": "Set basil to 29 %"}, headers=CHANGE)
    events = events_of(response.text)
    proposed = [e for e in events if e["type"] == "action"]
    assert [p["summary"] for p in proposed] == [
        "Set basil's watering target to 29 % (now 30 %, the default)", "Set orchid's room to “bedroom”"]
    assert beeps == ["5e6f7a8b"]   # a beep runs at once
    results = [m for m in fake.requests[1]["messages"] if m["role"] == "tool"]
    assert "Nothing has changed yet" in results[0]["content"] and "beeped" in results[1]["content"]
    assert "cactus" in json.loads(results[3]["content"])["error"]   # an unknown board: told at once, nothing proposed
    assert services.db.device("1a2b3c4d")["water_below"] is None   # not yet

    # Do it: the target set, noted as from Ask; Cancel: nothing changes
    done = (await client.post(f"/api/assistant/actions/{proposed[0]['id']}", json={"do": True}, headers=CHANGE)).json()
    assert done == {"state": "done", "text": "Done."}
    assert services.db.device("1a2b3c4d")["water_below"] == 29
    note = next(a for a in services.db.activity("1a2b3c4d") if a["kind"] == "edit")
    assert note["actor"] == "Ask (this computer)" and "watering target" in note["message"]
    cancelled = (await client.post(f"/api/assistant/actions/{proposed[1]['id']}", json={"do": False}, headers=CHANGE)).json()
    assert cancelled["state"] == "cancelled" and not services.db.device("5e6f7a8b")["location"]
    again = await client.post(f"/api/assistant/actions/{proposed[0]['id']}", json={"do": True}, headers=CHANGE)
    assert again.status_code == 404   # once only

    # The next question tells the model what the user chose
    await client.post("/api/assistant/chat", json={"chat_id": events[0]["id"], "message": "Thanks"}, headers=CHANGE)
    asked = fake.requests[2]["messages"][-1]["content"]
    assert "clicked Do it for “Set basil's watering target to 29 %" in asked and "cancelled “Set orchid's room" in asked
    text, error = await services.assistant._action(services.assistant.chats[events[0]["id"]], aiproviders.ToolCall(
        "c", "set_watering_target", {"board": "basil", "percent": 29}), "", None)
    assert error and "already 29 %" in text   # nothing to propose


async def test_a_proposal_expires(client, services, monkeypatch):
    chat = services.assistant._chat(None, services.assistant.config())
    proposal = services.assistant._propose(chat, "dismiss_alert", {"alert_id": 1}, "Dismiss it")
    monkeypatch.setattr(assistant, "PROPOSAL_TTL_S", -1)
    response = await client.post(f"/api/assistant/actions/{proposal.id}", json={"do": True}, headers=CHANGE)
    assert response.status_code == 404 and "expired" in response.json()["detail"]


def test_a_target_takes_a_number_or_the_default():
    action = aiactions.ACTION["set_watering_target"]
    assert aiactions.checked(action, {"board": "basil", "percent": None}) == {"board": "basil", "percent": None}
    assert aiactions.checked(action, {"board": "basil", "percent": "29"}) == {"board": "basil", "percent": 29}
    with pytest.raises(assistant.ToolError):
        aiactions.checked(action, {"board": "basil"})
    with pytest.raises(assistant.ToolError):
        aiactions._target({"percent": 140})


# ------------------------------------------------------------------ Gemini


async def test_a_question_through_gemini(services):
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append((request.url.path, request.headers.get("x-goog-api-key"), body))
        if len(seen) == 1:
            chunk = {"candidates": [{"content": {"role": "model", "parts": [
                {"functionCall": {"name": "board_details", "args": {"board": "orchid"}}, "thoughtSignature": "c2ln"}]},
                "finishReason": "STOP"}], "usageMetadata": {"promptTokenCount": 800, "candidatesTokenCount": 12}}
        else:
            chunk = {"candidates": [{"content": {"role": "model", "parts": [{"text": "The orchid is offline."}]},
                                     "finishReason": "STOP"}], "usageMetadata": {"promptTokenCount": 1500,
                                                                                 "candidatesTokenCount": 9,
                                                                                 "thoughtsTokenCount": 20}}
        return httpx.Response(200, text=f"data: {json.dumps(chunk)}\n\n", headers={"content-type": "text/event-stream"})

    services.assistant.client_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    services.settings.update({"ai_service": "gemini", "ai_model": "gemini-3-pro"})
    services.assistant.keys.set("gemini", KEY)
    events = []

    async def emit(event):
        events.append(event)

    await services.assistant.ask(None, "How is the orchid?", emit, 0)
    assert seen[0][0] == "/v1beta/models/gemini-3-pro:streamGenerateContent" and seen[0][1] == KEY
    assert seen[0][2]["systemInstruction"]["parts"][0]["text"] == assistant.system_prompt(False)  # no web search
    declared = seen[0][2]["tools"][0]["functionDeclarations"]
    assert "additionalProperties" not in json.dumps(declared)
    assert "parameters" not in next(d for d in declared if d["name"] == "fleet_overview")  # none to give
    model_turn, results = seen[1][2]["contents"][1:]
    assert model_turn["parts"][0]["thoughtSignature"] == "c2ln"   # sent back as it came
    response = results["parts"][0]["functionResponse"]
    assert response["name"] == "board_details" and response["response"]["result"]["board"]["name"] == "orchid"
    assert [e["type"] for e in events] == ["chat", "tool", "text", "done"]
    assert events[-1] == {"type": "done", "input_tokens": 2300, "output_tokens": 41}


# ------------------------------------------------------------------ Claude (Anthropic's own library)


def claude_events(*events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def claude_message(blocks, stop_reason, input_tokens, output_tokens, container=None):
    events = [{"type": "message_start", "message": {
        **({"container": {"id": container, "expires_at": "2026-12-29T12:00:00Z"}} if container else {}),
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [],
        "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": input_tokens, "output_tokens": 1,
                                                               "cache_read_input_tokens": 100}}}]
    for i, block in enumerate(blocks):
        if block["type"] == "text":
            events += [{"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": "",
                                                                                        "citations": None}},
                       {"type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": block["text"]}}]
            for citation in block.get("citations", []):
                events.append({"type": "content_block_delta", "index": i,
                               "delta": {"type": "citations_delta", "citation": citation}})
        elif block["type"] == "web_search_tool_result":   # the search's results: whole, at once
            events.append({"type": "content_block_start", "index": i, "content_block": block})
        else:
            events += [{"type": "content_block_start", "index": i, "content_block": {**block, "input": {}}},
                       {"type": "content_block_delta", "index": i,
                        "delta": {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}}]
        events.append({"type": "content_block_stop", "index": i})
    events += [{"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                "usage": {"output_tokens": output_tokens}}, {"type": "message_stop"}]
    return claude_events(*events)


async def test_a_question_through_claude(services):
    httpx2 = pytest.importorskip("httpx2")
    anthropic = pytest.importorskip("anthropic")
    seen = []

    def handler(request):
        seen.append((request.headers, json.loads(request.content)))
        if len(seen) == 1:
            text = claude_message([{"type": "text", "text": "Let me look. "},
                                   {"type": "tool_use", "id": "toolu_1", "name": "alerts", "input": {"days": 3}}],
                                  "tool_use", 1200, 50)
        else:
            text = claude_message([{"type": "text", "text": "Basil needs water."}], "end_turn", 2000, 10)
        return httpx2.Response(200, text=text, headers={"content-type": "text/event-stream"})

    services.assistant.client_factory = lambda: anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler))
    services.settings.update({"ai_service": "claude", "ai_model": ""})   # the default model
    services.assistant.keys.set("claude", KEY)
    events = []

    async def emit(event):
        events.append(event)

    await services.assistant.ask(None, "Any alerts?", emit, 0)
    headers, first = seen[0]
    assert KEY in (headers.get("x-api-key"), headers.get("authorization", "").removeprefix("Bearer "))   # (2.x: Bearer)
    assert "server-side-fallback-2026-07-01" in headers.get("anthropic-beta", "")
    assert first["model"] == "claude-opus-5-5" and first["fallbacks"] == "default" and first["stream"]
    assert first["cache_control"] == {"type": "ephemeral"} and first["system"] == assistant.system_prompt(True)
    assert all(t["eager_input_streaming"] for t in first["tools"] if "input_schema" in t)
    assert first["tools"][-1] == {"type": "web_search_20260318", "name": "web_search", "max_uses": 5}
    _, second = seen[1]
    assert second["messages"][1]["content"][1] == {"type": "tool_use", "id": "toolu_1", "name": "alerts", "input": {"days": 3}}
    result = second["messages"][2]["content"][0]
    assert result["tool_use_id"] == "toolu_1" and "open" in json.loads(result["content"])
    assert [e["type"] for e in events] == ["chat", "text", "tool", "text", "done"]
    assert "".join(e["text"] for e in events if e["type"] == "text") == "Let me look. Basil needs water."
    assert events[-1] == {"type": "done", "input_tokens": 3400, "output_tokens": 60}   # (the cache read counted)


async def test_claude_searches_the_web(services):
    httpx2 = pytest.importorskip("httpx2")
    anthropic = pytest.importorskip("anthropic")
    seen = []
    page = "https://example.org/spider-plant-care"

    def handler(request):
        seen.append(json.loads(request.content))
        if len(seen) == 1:   # it searched, and the service paused its turn there
            text = claude_message([
                {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search",
                 "input": {"query": "spider plant soil moisture"}},
                {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1", "content": [
                    {"type": "web_search_result", "url": page, "title": "Spider plant care", "encrypted_content": "e",
                     "page_age": None}]}], "pause_turn", 900, 30, container="container_1")
        else:
            text = claude_message([{"type": "text", "text": "Spider plants like their soil lightly moist.", "citations": [
                {"type": "web_search_result_location", "url": page, "title": "Spider plant care",
                 "encrypted_index": "i", "cited_text": "Keep the soil lightly moist"}]}], "end_turn", 1500, 20)
        return httpx2.Response(200, text=text, headers={"content-type": "text/event-stream"})

    services.assistant.client_factory = lambda: anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler))
    services.settings.update({"ai_service": "claude", "ai_model": "claude-opus-5-5"})
    services.assistant.keys.set("claude", KEY)
    events = []

    async def emit(event):
        events.append(event)

    await services.assistant.ask(None, "What soil moisture does a spider plant like?", emit, 0)
    assert len(seen) == 2
    resumed = seen[1]["messages"]
    assert [m["role"] for m in resumed] == ["user", "assistant"]   # the paused turn as it came, no "continue"
    assert seen[1]["container"] == "container_1"   # in the same container (the search's filtering)
    assert [b["type"] for b in resumed[1]["content"]] == ["server_tool_use", "web_search_tool_result"]
    assert [e["label"] for e in events if e["type"] == "tool"] == ["Searched the web: spider plant soil moisture"]
    assert {"type": "status", "text": "Searching the web…"} in events
    text = "".join(e["text"] for e in events if e["type"] == "text")
    assert text == f"Spider plants like their soil lightly moist.\n\nSources: [Spider plant care]({page})"
    assert services.assistant.usage.month()[0]["searches"] == 1
    # The setting off: no search tool, and the instructions say so
    services.settings.update({"ai_web_search": False})
    await services.assistant.ask(None, "And a fern?", emit, 0)
    assert all(t.get("name") != "web_search" for t in seen[-1]["tools"])
    assert seen[-1]["system"] == assistant.system_prompt(False)
    assert aiproviders.claude_search_tool("claude-haiku-4-5-20251001")["type"] == "web_search_20250305"
    assert aiproviders.claude_search_tool("claude-sonnet-4-6")["type"] == "web_search_20260318"


# ------------------------------------------------------------------ the Responses API (Grok, OpenAI: web search)


def responses_events(*events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"


class FakeResponses:
    """Grok's Responses API: the first answer searches the web and calls fleet_overview, the next one
    answers with a page it cites. 'refuse_search': a model that won't take web search."""

    def __init__(self, refuse_search=False):
        self.requests, self.refuse_search = [], refuse_search

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append({"path": request.url.path, "body": body})
        tools = [t["type"] for t in body["tools"]]
        if self.refuse_search and "web_search" in tools:
            return httpx.Response(400, json={"error": {"message": "Model grok-3 does not support the web_search tool"}})
        searched = "web_search" in tools
        if not any(i.get("type") == "function_call_output" for i in body["input"]):
            output = [{"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "Zm9v"},
                      *([{"type": "web_search_call", "id": "ws_1", "status": "completed",
                          "action": {"type": "search", "query": "spider plant soil moisture"}}] if searched else []),
                      {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "fleet_overview",
                       "arguments": "{}"}]
            return httpx.Response(200, text=responses_events(
                *({"type": "response.output_item.added", "item": item} for item in output),
                *({"type": "response.output_item.done", "item": item} for item in output),
                {"type": "response.completed", "response": {"status": "completed", "output": output,
                                                            "usage": {"input_tokens": 1000, "output_tokens": 50}}}),
                headers={"content-type": "text/event-stream"})
        text = "Spider plants like lightly moist soil: 40 to 60 %. Your basil is at 25 %."
        message = {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed", "content": [
            {"type": "output_text", "text": text, "annotations": [
                {"type": "url_citation", "url": "https://example.org/spider", "title": "1", "start_index": 0,
                 "end_index": 10}]}]}
        return httpx.Response(200, text=responses_events(
            {"type": "response.output_text.delta", "delta": text[:20]},
            {"type": "response.output_text.delta", "delta": text[20:]},
            {"type": "response.completed", "response": {"status": "completed", "output": [message],
                                                        "usage": {"input_tokens": 1800, "output_tokens": 40}}}),
            headers={"content-type": "text/event-stream"})


async def test_grok_searches_the_web_through_its_responses_api(client, services):
    fake = FakeResponses()
    services.assistant.client_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake))
    state = (await client.put("/api/assistant", json={"service": "grok", "model": "grok-4.3", "key": KEY},
                              headers=CHANGE)).json()
    assert state["web_search"] is True and "grok" in state["search_services"]   # on by default
    response = await client.post("/api/assistant/chat", json={"message": "What does a spider plant like?"},
                                 headers=CHANGE)
    events = events_of(response.text)
    first, second = fake.requests[0], fake.requests[1]
    assert first["path"] == "/v1/responses" and first["body"]["store"] is False and first["body"]["stream"]
    assert first["body"]["instructions"] == assistant.system_prompt(True)
    assert first["body"]["include"] == ["reasoning.encrypted_content"]
    assert {"type": "web_search"} in first["body"]["tools"]
    function = next(t for t in first["body"]["tools"] if t.get("name") == "board_details")
    assert function["type"] == "function" and "parameters" in function   # flat, as the Responses API takes them
    assert first["body"]["input"][0]["role"] == "user"
    # The answer's items go back as they came, then the look-up's result
    assert [i.get("type") for i in second["body"]["input"][1:]] == ["reasoning", "web_search_call", "function_call",
                                                                     "function_call_output"]
    assert second["body"]["input"][1]["encrypted_content"] == "Zm9v"
    assert second["body"]["input"][-1]["call_id"] == "call_1"
    assert [e["label"] for e in events if e["type"] == "tool"] == ["Searched the web: spider plant soil moisture",
                                                                   "The fleet at a glance"]
    # What it was doing while nothing was written, for the page's indicator
    assert [e["text"] for e in events if e["type"] == "status"] == ["Thinking…", "Searching the web…"]
    text = "".join(e["text"] for e in events if e["type"] == "text")
    assert text.endswith("Your basil is at 25 %.\n\nSources: [example.org](https://example.org/spider)")
    assert events[-1] == {"type": "done", "input_tokens": 2800, "output_tokens": 90}
    assert (await client.get("/api/assistant")).json()["usage"][0]["searches"] == 1
    # Turned off: back to its chat API, in a new conversation
    await client.put("/api/assistant", json={"web_search": False}, headers=CHANGE)
    assert services.assistant.searching() is False


async def test_a_model_that_wont_search_answers_without_it(client, services):
    fake = FakeResponses(refuse_search=True)
    services.assistant.client_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake))
    await client.put("/api/assistant", json={"service": "grok", "model": "grok-3", "key": KEY}, headers=CHANGE)
    events = events_of((await client.post("/api/assistant/chat", json={"message": "hi"}, headers=CHANGE)).text)
    assert [r["body"]["tools"][-1].get("type") for r in fake.requests] == ["web_search", "function", "function"]
    assert {"type": "notice", "text": "This model wouldn't search the web: it answered from what it knows."} in events
    assert events[-1]["type"] == "done"


def test_every_service_is_known():
    assert {s["id"] for s in aiproviders.SERVICE.values()} == {"claude", "openai", "grok", "gemini", "ollama", "custom"}
    with pytest.raises(aiproviders.AIError):
        aiproviders.make_service("skynet", "", "")
