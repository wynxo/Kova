import json

import httpx
import pytest

from kova.config import ModelEntry
from kova.models import ModelClient, ModelError, ThinkSplitter
from tests.fake_model import FakeModel, text, tool


@pytest.fixture
def entry():
    return ModelEntry("tiel", "http://model.test/v1", "test-model")


async def collect(entry, script):
    fake = FakeModel([script])
    events = [event async for event in ModelClient(entry, fake.transport).stream([{"role": "user", "content": "Hi"}])]
    return events, fake


async def test_streams_text(entry):
    events, fake = await collect(entry, text("Hello there"))
    assert "".join(e.text for e in events if e.type == "text") == "Hello there"
    assert events[-1].type == "done"
    assert fake.requests[0]["stream"] is True
    assert fake.requests[0]["model"] == "test-model"


async def test_reasoning_field(entry):
    events, _ = await collect(entry, [{"reasoning_content": "one"}, {"reasoning": "two"}])
    assert "".join(e.text for e in events if e.type == "reasoning") == "onetwo"


async def test_think_tags_become_reasoning(entry):
    events, _ = await collect(entry, [{"content": "<think>hmm</think>Hi"}])
    assert "".join(e.text for e in events if e.type == "reasoning") == "hmm"
    assert "".join(e.text for e in events if e.type == "text") == "Hi"


async def test_think_tag_split_across_chunks(entry):
    events, _ = await collect(entry, [{"content": s} for s in ("<thi", "nk>a</th", "ink>b")])
    assert "".join(e.text for e in events if e.type == "reasoning") == "a"
    assert "".join(e.text for e in events if e.type == "text") == "b"
    assert all("<" not in e.text for e in events if e.type == "text")


async def test_tool_call_accumulated(entry):
    events, _ = await collect(entry, tool("memory_save", {"title": "Dog", "body": "Rex"}))
    calls = [e.tool_call for e in events if e.type == "tool_call"]
    assert len(calls) == 1
    assert calls[0]["id"] == "call_1" and calls[0]["name"] == "memory_save"
    assert calls[0]["index"] == 0
    assert json.loads(calls[0]["arguments"]) == {"title": "Dog", "body": "Rex"}
    deltas = [e.tool_call for e in events if e.type == "tool_call_delta"]
    assert deltas and deltas[-1]["index"] == calls[0]["index"]
    assert deltas[-1]["arguments"] == calls[0]["arguments"]
    assert events[-1].type == "done"


async def test_unreachable_raises_model_error(entry):
    def fail(request):
        raise httpx.ConnectError("down", request=request)
    with pytest.raises(ModelError, match="Can't reach model 'tiel'"):
        _ = [event async for event in ModelClient(entry, httpx.MockTransport(fail)).stream([])]


async def test_ping(entry):
    assert await ModelClient(entry, FakeModel([]).transport).ping() is True
    assert await ModelClient(entry, httpx.MockTransport(lambda request: httpx.Response(503))).ping() is False


def test_splitter_flush_preserves_incomplete_tag():
    splitter = ThinkSplitter()
    assert splitter.feed("hello <thi") == [("text", "hello ")]
    assert splitter.flush() == [("text", "<thi")]


async def test_http_error_and_missing_tool_id(entry):
    transport = httpx.MockTransport(lambda request: httpx.Response(429))
    with pytest.raises(ModelError, match="HTTP 429"):
        _ = [event async for event in ModelClient(entry, transport).stream([])]
    events, _ = await collect(entry, [{"tool_calls": [{"index": 0, "function": {"name": "x", "arguments": "{}"}}]}])
    assert next(e.tool_call for e in events if e.type == "tool_call")["id"] == "call_0"


@pytest.mark.parametrize("delta", [
    {"content": "An unfinished answer"},
    {"reasoning_content": "Still thinking"},
    {"tool_calls": [{"index": 0, "id": "call_cut", "function": {
        "name": "write_file", "arguments": '{"path":"oops"}'}}]},
])
async def test_premature_eof_never_releases_tools_or_success(entry, delta):
    wire = 'data: ' + json.dumps({"choices": [{"delta": delta}]}) + '\n\n'
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=wire))
    events = []
    with pytest.raises(ModelError, match="ended before completion"):
        async for event in ModelClient(entry, transport).stream([]):
            events.append(event)
    assert not any(event.type in {"tool_call", "done"} for event in events)


@pytest.mark.parametrize("terminal", [
    'data: [DONE]\n\n',
    'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n',
])
async def test_explicit_completion_accepts_done_or_finish_reason(entry, terminal):
    wire = 'data: {"choices":[{"delta":{"content":"Hello"}}]}\n\n' + terminal
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=wire))
    events = [event async for event in ModelClient(entry, transport).stream([])]
    assert events[-1].type == "done"


async def test_resumable_finish_reason_without_done_releases_replay_buffer(entry):
    wire = (
        b'data: {"choices":[{"delta":{"content":"Hello"},"finish_reason":"stop"}]}\n\n'
    )
    requests = []

    def handle(request):
        requests.append(request)
        if request.method == 'POST' and request.url.path.endswith('/chat/completions'):
            return httpx.Response(200, content=wire, headers={'content-type': 'text/event-stream'})
        if request.method == 'POST' and request.url.path.endswith('/streams/lookup'):
            conversation_id = json.loads(request.content)['conversation_ids'][0]
            return httpx.Response(200, json=[{
                'conversation_id': conversation_id,
                'total_bytes': len(wire),
                'is_done': True,
            }])
        if request.method == 'DELETE' and request.url.path.endswith('/stream'):
            return httpx.Response(204)
        raise AssertionError(f'Unexpected replay request: {request.method} {request.url}')

    events = [event async for event in ModelClient(
        entry, httpx.MockTransport(handle)
    )._stream([{'role': 'user', 'content': 'Hello'}], resumable=True)]

    assert events[-1].type == 'done'
    completion = next(r for r in requests if r.method == 'POST' and r.url.path.endswith('/chat/completions'))
    conversation_id = completion.headers['X-Conversation-Id']
    lookups = [r for r in requests if r.method == 'POST' and r.url.path.endswith('/streams/lookup')]
    deletes = [r for r in requests if r.method == 'DELETE' and r.url.path.endswith('/stream')]
    assert len(lookups) == 1
    assert len(deletes) == 1
    assert deletes[0].url.params['conv_id'] == conversation_id


async def test_content_filter_finish_reason_is_not_successful_completion(entry):
    wire = (
        'data: ' + json.dumps({"choices": [{"delta": {"content": "Partial answer"}, "finish_reason": None}]}) + '\n\n'
        + 'data: ' + json.dumps({"choices": [{"delta": {}, "finish_reason": "content_filter"}]}) + '\n\n'
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=wire))
    events = []
    with pytest.raises(ModelError, match="content filter"):
        async for event in ModelClient(entry, transport).stream([]):
            events.append(event)
    assert not any(event.type == "done" for event in events)


async def test_length_finish_reason_is_not_successful_completion(entry):
    wire = (
        'data: ' + json.dumps({"choices": [{"delta": {"content": "Partial"}, "finish_reason": None}]}) + '\n\n'
        + 'data: ' + json.dumps({"choices": [{"delta": {}, "finish_reason": "length"}]}) + '\n\n'
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=wire))
    events = []
    with pytest.raises(ModelError, match="output-token limit"):
        async for event in ModelClient(entry, transport).stream([]):
            events.append(event)
    assert not any(event.type in {"tool_call", "done"} for event in events)


async def test_fixed_destination_refuses_to_send_after_managed_endpoint_changes(entry, monkeypatch, tmp_path):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from kova import managed_engine
    from kova.config import load_config

    @asynccontextmanager
    async def use(model, *, transport=None):
        model.base_url = "http://new-model.test/v1"
        yield

    engine = SimpleNamespace(use=use)
    monkeypatch.setattr(managed_engine, "manager", lambda cfg: engine)
    entry.provider = "managed-test"
    fake = FakeModel([text("Unexpected")])
    client = ModelClient(entry, fake.transport, config=load_config(tmp_path), fixed_destination=True)

    with pytest.raises(ModelError, match="destination changed"):
        _ = [event async for event in client.stream([{"role": "user", "content": "Approved task"}])]
    assert not fake.requests


async def test_unsupported_tool_calling_fails_instead_of_retrying_without_tools(entry):
    requests = []

    def reject(request):
        requests.append(request)
        return httpx.Response(400, text="tool calling is not supported by this model")

    tools = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]
    with pytest.raises(ModelError, match="does not support tool calling"):
        _ = [event async for event in ModelClient(entry, httpx.MockTransport(reject)).stream(
            [{"role": "user", "content": "Find the answer"}], tools)]
    assert len(requests) == 1
    assert json.loads(requests[0].content)["tools"] == tools



async def test_raw_sse_reader_tracks_complete_frames_across_fragmented_crlf_chunks():
    from kova.models import _iter_raw_sse_data

    first = b'data: {"choices":\r\n'
    second = b'data: []}\r\n\r\n'
    terminal = b'data: [DONE]\n\n'
    wire = first + second + terminal

    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            for chunk in (wire[:8], wire[8:len(first) + 3], wire[len(first) + 3:len(first) + len(second)], terminal):
                if chunk:
                    yield chunk

        async def aclose(self):
            pass

    response = httpx.Response(200, stream=Chunks())
    cursor = [0]
    values = [value async for value in _iter_raw_sse_data(response, cursor)]

    assert values == ['{"choices":\n[]}', '[DONE]']
    assert cursor[0] == len(wire)


async def test_raw_sse_reader_supports_cr_only_and_bom_across_chunk_boundaries():
    from kova.models import _iter_raw_sse_data

    first = b'\xef\xbb\xbfdata: {"choices":[]}'
    terminal = b'data: [DONE]'
    wire = first + b'\r\r' + terminal + b'\r\r'

    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            # Split immediately after CR so the parser must wait to determine
            # whether the byte begins CRLF or is a complete bare-CR ending.
            for chunk in (first + b'\r', b'\r' + terminal + b'\r', b'\r'):
                yield chunk

        async def aclose(self):
            pass

    response = httpx.Response(200, stream=Chunks())
    cursor = [0]
    values = [value async for value in _iter_raw_sse_data(response, cursor)]

    assert values == ['{"choices":[]}', '[DONE]']
    assert cursor[0] == len(wire)


async def test_raw_sse_reader_accepts_mixed_line_endings():
    from kova.models import _iter_raw_sse_data

    wire = b'data: first\r\n\ndata: second\r\r'

    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield wire[:13]
            yield wire[13:]

        async def aclose(self):
            pass

    response = httpx.Response(200, stream=Chunks())
    cursor = [0]
    values = [value async for value in _iter_raw_sse_data(response, cursor)]

    assert values == ['first', 'second']
    assert cursor[0] == len(wire)


async def test_raw_sse_reader_does_not_advance_past_an_incomplete_frame():
    from kova.models import _iter_raw_sse_data

    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"partial"}}]}'

        async def aclose(self):
            pass

    response = httpx.Response(200, stream=Chunks())
    cursor = [0]
    values = [value async for value in _iter_raw_sse_data(response, cursor)]

    assert values == []
    assert cursor[0] == 0


async def test_managed_replay_resumes_from_last_complete_frame_without_reposting():
    from kova.models import _resumable_sse_data

    first = b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
    second = b'data: {"choices":[{"delta":{"content":"second"}}]}\n\n'
    terminal = b'data: [DONE]\n\n'
    wire = first + second + terminal
    split = len(first) + len(b'data: {"choices":')

    requests = []

    class DisconnectingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield wire[:split]
            raise httpx.ReadError("simulated connection drop")

        async def aclose(self):
            pass

    def handle(request):
        requests.append(request)
        if request.method == 'POST' and request.url.path == '/v1/chat/completions':
            return httpx.Response(200, stream=DisconnectingStream())
        if request.method == 'POST' and request.url.path == '/v1/streams/lookup':
            return httpx.Response(200, json=[{
                'conversation_id': 'turn-test-id',
                'is_done': True,
                'total_bytes': len(wire),
                'started_at': 1,
                'completed_at': 2,
            }])
        if request.method == 'GET' and request.url.path == '/v1/stream':
            offset = int(request.url.params['from'])
            return httpx.Response(200, content=wire[offset:])
        return httpx.Response(404)

    entry = ModelEntry('managed-test', 'http://127.0.0.1:12345/v1', 'test-model')
    model = ModelClient(entry)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handle), timeout=2, trust_env=False)
    cursor = [0]
    finished = [False]
    received = []
    headers = {'Authorization': 'Bearer test', 'X-Conversation-Id': 'turn-test-id'}

    try:
        async with client.stream('POST', 'http://127.0.0.1:12345/v1/chat/completions', json={}) as response:
            async for data in model._resumable_sse_data(
                client, response, 'turn-test-id', headers, cursor, lambda: finished[0]
            ):
                received.append(data)
                if data == '[DONE]':
                    finished[0] = True
    finally:
        await client.aclose()

    completion_posts = [
        request for request in requests
        if request.method == 'POST' and request.url.path == '/v1/chat/completions'
    ]
    lookups = [
        request for request in requests
        if request.method == 'POST' and request.url.path == '/v1/streams/lookup'
    ]
    replay_gets = [request for request in requests if request.method == 'GET']

    assert received == [
        '{"choices":[{"delta":{"content":"first"}}]}',
        '{"choices":[{"delta":{"content":"second"}}]}',
        '[DONE]',
    ]
    assert len(completion_posts) == 1, 'reconnect must never submit a second inference request'
    assert len(lookups) == 1
    assert len(replay_gets) == 1
    assert replay_gets[0].url.params['from'] == str(len(first))
    assert cursor[0] == len(wire)
