"""The Ollama backend: exact wire bodies, strict stream parsing, and content-free failures."""

import json

import httpx
import pytest
from assertions import assert_unchained
from fakes import FakeRuntimeGuard

from orvane.cognition import ollama
from orvane.cognition.backend import StreamChunk
from orvane.cognition.errors import (
    ModelNotInstalledError,
    ModelProtocolError,
    ModelRuntimeUntrustedError,
    ModelTimeoutError,
    ModelUnavailableError,
)
from orvane.cognition.messages import (
    ChatMessage,
    ChatRequest,
    Role,
    StopReason,
    ToolCall,
    ToolSpec,
)
from orvane.cognition.ollama import (
    CHAT_PATH,
    MAX_LINE_BYTES,
    OllamaBackend,
    OllamaHttpClient,
    _lines,
    chat_body,
)
from orvane.cognition.tiers import OllamaSettings, TierSettings
from orvane.kernel.canonical import canonical_json

SETTINGS = OllamaSettings(
    kind="ollama", base_url="http://127.0.0.1:11434", keep_alive="30m", trusted_users=()
)
TIER = TierSettings(model="qwen3:4b", temperature=0.3, num_ctx=4096)
PRIVATE = "hunter2-private-prompt"
BODY = {"model": "qwen3:4b", "messages": [{"role": "user", "content": PRIVATE}], "stream": True}


NAN_CALL = {"function": {"name": "a.b", "arguments": {"x": float("nan")}}}
DEEP_CALL = {"function": {"name": "a.b", "arguments": {"x": json.loads("[" * 40 + "]" * 40)}}}
ABYSS_LINE = (
    b'{"done": true, "done_reason": "stop", "message": {"role": "assistant", "tool_calls": '
    b'[{"function": {"name": "a.b", "arguments": {"x": '
    + b"[" * 100_000
    + b"]" * 100_000
    + b"}}}]}}\n"
)
SURROGATE_LINE = b'{"message": {"role": "assistant", "content": "\\ud800"}, "done": false}\n'


def line(**fields) -> bytes:
    return json.dumps(fields).encode() + b"\n"


def delta(text: str) -> bytes:
    return line(message={"role": "assistant", "content": text}, done=False)


def done(reason: str = "stop", **message) -> bytes:
    payload = {"role": "assistant", "content": "", **message}
    return line(message=payload, done=True, done_reason=reason, eval_count=3)


def backend_answering(
    *chunks: bytes,
    status: int = 200,
    seen: list | None = None,
    headers: dict | None = None,
    guard: FakeRuntimeGuard | None = None,
):
    async def body():
        for chunk in chunks:
            yield chunk

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, content=body(), headers=headers)

    transport = httpx.MockTransport(handler)
    guard = guard or FakeRuntimeGuard()
    return OllamaBackend(OllamaHttpClient(SETTINGS, guard=guard, transport=transport))


def backend_raising(error: type[httpx.HTTPError]):
    def handler(request: httpx.Request) -> httpx.Response:
        raise error(PRIVATE, request=request)

    transport = httpx.MockTransport(handler)
    return OllamaBackend(OllamaHttpClient(SETTINGS, guard=FakeRuntimeGuard(), transport=transport))


async def collect(backend: OllamaBackend) -> list[StreamChunk]:
    return [chunk async for chunk in backend.stream(BODY)]


async def failure(backend: OllamaBackend, error: type[Exception], body=BODY) -> str:
    with pytest.raises(error) as caught:
        async for _ in backend.stream(body):
            pass
    assert PRIVATE not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    return str(caught.value)


# --- Wire body ---------------------------------------------------------------------------------


def test_chat_bodies_match_the_runtime_format():
    request = ChatRequest(
        messages=(
            ChatMessage(role=Role.SYSTEM, content="Be brief."),
            ChatMessage(role=Role.USER, content="Time in Nairobi?"),
            ChatMessage(
                role=Role.ASSISTANT,
                content="",
                tool_calls=(ToolCall(name="clock.now", arguments={"city": "Nairobi"}),),
            ),
            ChatMessage(role=Role.TOOL, content="14:05", tool_name="clock.now"),
        ),
        tools=(ToolSpec(name="clock.now", description="Time in a city", parameters={"a": 1}),),
        max_tokens=64,
    )
    assert chat_body(SETTINGS, TIER, request, response_format={"type": "object"}) == {
        "model": "qwen3:4b",
        "messages": [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Time in Nairobi?"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": "clock.now", "arguments": {"city": "Nairobi"}}}
                ],
            },
            {"role": "tool", "content": "14:05", "tool_name": "clock.now"},
        ],
        "stream": True,
        "keep_alive": "30m",
        "options": {"temperature": 0.3, "num_ctx": 4096, "num_predict": 64},
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "clock.now",
                    "description": "Time in a city",
                    "parameters": {"a": 1},
                },
            }
        ],
        "format": {"type": "object"},
    }


def test_free_text_bodies_without_tools_omit_those_keys():
    request = ChatRequest(messages=(ChatMessage(role=Role.USER, content="hi"),), max_tokens=8)
    assert set(chat_body(SETTINGS, TIER, request)) == {
        "model",
        "messages",
        "stream",
        "keep_alive",
        "options",
    }


async def test_the_runtime_owner_is_verified_before_every_call():
    guard = FakeRuntimeGuard()
    backend = backend_answering(delta("hi"), done(), guard=guard)
    await collect(backend)
    await collect(backend)
    assert guard.checks == 2


async def test_every_request_through_the_http_client_is_guarded():
    seen: list[httpx.Request] = []
    refusal = ModelRuntimeUntrustedError("the model runtime's port is held by an untrusted user")

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    guard = FakeRuntimeGuard(refusal)
    client = OllamaHttpClient(SETTINGS, guard=guard, transport=httpx.MockTransport(handler))
    async with client:
        with pytest.raises(ModelRuntimeUntrustedError) as caught:
            await client.get("/api/tags")
    assert seen == []
    assert_unchained(caught.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:9999/api/tags",
        "http://127.0.0.2:11434/api/tags",
        "https://127.0.0.1:11434/api/tags",
        "http://[::1]:11434/api/tags",
    ],
)
async def test_the_client_sends_only_to_the_runtime_the_guard_checks(url):
    seen: list[httpx.Request] = []
    guard = FakeRuntimeGuard()

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    async with OllamaHttpClient(
        SETTINGS, guard=guard, transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(ModelProtocolError, match="only go to the configured model runtime"):
            await client.get(url)
        await client.get("/api/tags")
    assert [request.url.path for request in seen] == ["/api/tags"]
    assert guard.checks == 1


async def test_the_backend_refuses_an_unguarded_client():
    async with httpx.AsyncClient(base_url="http://127.0.0.1:11434") as unguarded:
        with pytest.raises(TypeError, match="guarded"):
            OllamaBackend(unguarded)


async def test_nothing_is_sent_to_a_runtime_whose_owner_is_untrusted():
    seen: list[httpx.Request] = []
    refusal = ModelRuntimeUntrustedError("the model runtime's port is held by an untrusted user")
    backend = backend_answering(delta("hi"), done(), seen=seen, guard=FakeRuntimeGuard(refusal))
    with pytest.raises(ModelRuntimeUntrustedError):
        await collect(backend)
    assert seen == []


async def test_the_body_is_posted_to_the_chat_endpoint_as_canonical_json():
    seen: list[httpx.Request] = []
    await collect(backend_answering(delta("hi"), done(), seen=seen))
    (request,) = seen
    assert request.method == "POST"
    assert request.url == httpx.URL("http://127.0.0.1:11434" + CHAT_PATH)
    assert request.content == canonical_json(BODY)
    assert request.headers["Content-Type"] == "application/json"
    assert request.headers["Accept-Encoding"] == "identity"


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
async def test_bodies_that_are_not_canonical_json_are_never_sent(bad):
    seen: list[httpx.Request] = []
    backend = backend_answering(done(), seen=seen)
    body = {**BODY, "options": {"temperature": bad}}
    assert "canonical JSON" in await failure(backend, ModelProtocolError, body=body)
    assert seen == []


def test_the_http_client_ignores_proxy_settings_and_redirects(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://203.0.113.9:3128")
    monkeypatch.setenv("ALL_PROXY", "http://203.0.113.9:3128")
    client = OllamaHttpClient(SETTINGS, guard=FakeRuntimeGuard())
    assert client.trust_env is False
    assert client.follow_redirects is False
    assert client.base_url == httpx.URL("http://127.0.0.1:11434")


# --- Streams -----------------------------------------------------------------------------------


async def test_deltas_stream_in_order_and_the_last_chunk_stops():
    chunks = await collect(backend_answering(delta("Hel"), delta("lo"), done()))
    assert chunks == [
        StreamChunk("Hel"),
        StreamChunk("lo"),
        StreamChunk("", stop_reason=StopReason.STOP),
    ]


async def test_lines_split_across_network_chunks_are_reassembled():
    stream = delta("Hel") + delta("lo") + done("length")
    pieces = [stream[i : i + 7] for i in range(0, len(stream), 7)]
    chunks = await collect(backend_answering(*pieces))
    assert "".join(chunk.content for chunk in chunks) == "Hello"
    assert chunks[-1].stop_reason is StopReason.LENGTH


async def test_a_final_line_without_newline_is_still_read():
    chunks = await collect(backend_answering(delta("ok"), done().rstrip(b"\n")))
    assert chunks[-1].stop_reason is StopReason.STOP


async def test_blank_lines_are_skipped():
    chunks = await collect(backend_answering(b"\n", delta("ok"), b"  \n", done()))
    assert [chunk.content for chunk in chunks] == ["ok", ""]


async def test_tool_calls_are_parsed():
    call = {"id": "x1", "function": {"index": 0, "name": "clock.now", "arguments": {"city": "N"}}}
    (chunk,) = await collect(backend_answering(done(tool_calls=[call])))
    assert chunk.tool_calls == (ToolCall(name="clock.now", arguments={"city": "N"}),)


async def test_lines_after_the_last_chunk_are_not_read():
    chunks = await collect(backend_answering(done(), b"not json\n"))
    assert len(chunks) == 1


# --- Failures ----------------------------------------------------------------------------------


async def test_unreachable_runtimes_are_unavailable():
    assert "cannot be reached" in await failure(
        backend_raising(httpx.ConnectError), ModelUnavailableError
    )


async def test_broken_connections_are_unavailable():
    assert "cannot be reached" in await failure(
        backend_raising(httpx.ReadError), ModelUnavailableError
    )


@pytest.mark.parametrize("error", [httpx.ConnectTimeout, httpx.ReadTimeout, httpx.PoolTimeout])
async def test_slow_runtimes_time_out(error):
    assert "did not answer in time" in await failure(backend_raising(error), ModelTimeoutError)


async def test_missing_models_are_reported_as_not_installed():
    backend = backend_answering(line(error=f"model '{PRIVATE}' not found"), status=404)
    assert "no such model" in await failure(backend, ModelNotInstalledError)


@pytest.mark.parametrize(
    ("error", "expected", "problem"),
    [
        (httpx.DecodingError, ModelProtocolError, "unreadable response"),
        (httpx.TooManyRedirects, ModelProtocolError, "unreadable response"),
        (httpx.RemoteProtocolError, ModelUnavailableError, "cannot be reached"),
        (httpx.UnsupportedProtocol, ModelUnavailableError, "cannot be reached"),
    ],
)
async def test_every_other_http_failure_is_mapped(error, expected, problem):
    assert problem in await failure(backend_raising(error), expected)


@pytest.mark.parametrize("encoding", ["gzip", "deflate", "br", "zstd", " GZIP "])
async def test_compressed_responses_are_refused(encoding):
    backend = backend_answering(done(), headers={"Content-Encoding": encoding})
    assert "compressed response" in await failure(backend, ModelProtocolError)


async def test_identity_encoding_is_accepted():
    backend = backend_answering(done(), headers={"Content-Encoding": "identity"})
    assert len(await collect(backend)) == 1


@pytest.mark.parametrize("status", [307, 400, 500, 503])
async def test_other_statuses_are_protocol_errors(status):
    backend = backend_answering(line(error=PRIVATE), status=status)
    assert f"HTTP status {status}" in await failure(backend, ModelProtocolError)


@pytest.mark.parametrize(
    ("chunks", "problem"),
    [
        ((delta("a"), line(error=PRIVATE)), "reported an error"),
        ((delta("a"), f"{{{PRIVATE}\n".encode()), "malformed line"),
        ((line(message={"role": "assistant", "content": PRIVATE}),), "malformed line"),
        ((line(message={"role": "user", "content": PRIVATE}, done=False),), "malformed line"),
        ((line(message={"role": "assistant", "content": 5}, done=False),), "malformed line"),
        ((done(tool_calls=[{"function": {"name": "Bad Name", "arguments": {}}}]),), "malformed"),
        ((done(reason="load"),), "unknown reason"),
        ((b'{"done": false, "done": true}\n',), "malformed line"),
        ((b'{"message": {"role": "assistant", "content": "a"}, "done": NaN}\n',), "malformed"),
        (
            (done(tool_calls=[{"function": {"name": "a.b", "arguments": {"x": float("nan")}}}]),),
            "malformed",
        ),
        (
            (b'{"message": {"role": "assistant", "content": "\\ud800"}, "done": false}\n',),
            "malformed",
        ),
        ((b"\xff\xfe{}\n",), "malformed line"),
        ((b"[1, 2]\n",), "malformed line"),
        ((line(message={"role": "assistant", "content": "x"}, done=True),), "unknown reason"),
        ((delta("a"), delta("b")), "ended before it was complete"),
        ((), "ended before it was complete"),
    ],
)
async def test_streams_outside_the_protocol_are_refused(chunks, problem):
    assert problem in await failure(backend_answering(*chunks), ModelProtocolError)


async def test_oversized_lines_are_refused_before_they_end():
    endless = b"x" * (MAX_LINE_BYTES // 4)
    backend = backend_answering(*([endless] * 5))
    assert "oversized line" in await failure(backend, ModelProtocolError)


SCANNING_METHODS = (
    "split",
    "rsplit",
    "splitlines",
    "find",
    "rfind",
    "index",
    "rindex",
    "partition",
    "rpartition",
    "count",
    "strip",
    "lstrip",
    "rstrip",
    "startswith",
    "endswith",
    "replace",
    "__contains__",
)


def counting(base: type, work: list[int]) -> type:
    """Return a subclass of `base` that adds to `work` the length of every scan and copy of it."""

    def tallied(name: str):
        original = getattr(base, name)

        def method(self, *args, **kwargs):
            work.append(len(self))
            return original(self, *args, **kwargs)

        return method

    def copy(self) -> bytes:
        work.append(len(self))
        return bytes(memoryview(self))

    namespace = {name: tallied(name) for name in SCANNING_METHODS}
    return type(f"Counting{base.__name__}", (base,), {**namespace, "__bytes__": copy})


@pytest.mark.parametrize("chunk_size", [1, 7, 4096])
async def test_streamed_bytes_are_scanned_and_copied_a_bounded_number_of_times(
    chunk_size, monkeypatch
):
    """Rescanning or recopying a growing buffer per chunk is quadratic: a slow-drip denial of
    service. Counting the bytes every scan and copy touches proves linearity without timing."""
    stream = b"x" * 5_000 + b"\n" + b"y" * 3_000 + b"\n\n" + b"z" * 2_000
    chunk_work: list[int] = []
    buffer_work: list[int] = []
    monkeypatch.setattr(ollama, "bytearray", counting(bytearray, buffer_work), raising=False)
    chunk_type = counting(bytes, chunk_work)

    async def chunks():
        for start in range(0, len(stream), chunk_size):
            yield chunk_type(stream[start : start + chunk_size])

    lines = [line async for line in _lines(chunks())]

    assert lines == [b"x" * 5_000, b"y" * 3_000, b"z" * 2_000]
    assert sum(chunk_work) == len(stream)
    assert sum(buffer_work) <= len(stream)


async def test_the_work_counter_sees_a_buffer_that_is_rescanned():
    work: list[int] = []
    buffer = counting(bytearray, work)()
    for _ in range(3):
        buffer += b"ab"
        buffer.find(b"\n")
    assert sum(work) == 2 + 4 + 6


async def test_lines_spanning_many_chunks_keep_their_bytes():
    async def chunks():
        yield b"ab"
        yield b"c\nde"
        yield b"\n\nf"

    assert [line async for line in _lines(chunks())] == [b"abc", b"de", b"f"]


async def test_oversized_complete_lines_are_refused():
    huge = b'{"pad": "' + b"x" * MAX_LINE_BYTES + b'"}\n'
    assert "oversized line" in await failure(backend_answering(huge), ModelProtocolError)
