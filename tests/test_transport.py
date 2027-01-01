import base64
import secrets
from typing import Any

import anyio
import httpcore
import httpx
import pytest
import wsproto
from anyio import CancelScope, ClosedResourceError, create_task_group
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket

from httpx_ws import (
    AsyncWebSocketSession,
    WebSocketDisconnect,
    WebSocketUpgradeError,
    aconnect_ws,
)
from httpx_ws.transport import (
    ASGIWebSocketAsyncNetworkStream,
    ASGIWebSocketTransport,
    Receive,
    Scope,
    Send,
    UnhandledASGIMessageType,
    UnhandledWebSocketEvent,
)


def _message_event(
    text: str, *, binary: bool, message_finished: bool = True
) -> wsproto.events.TextMessage | wsproto.events.BytesMessage:
    if binary:
        return wsproto.events.BytesMessage(
            text.encode(), message_finished=message_finished
        )
    return wsproto.events.TextMessage(text, message_finished=message_finished)


@pytest.fixture
def websocket_request_headers() -> dict[str, str]:
    return {
        "connection": "upgrade",
        "upgrade": "websocket",
        "sec-websocket-key": base64.b64encode(secrets.token_bytes(16)).decode("utf-8"),
        "sec-websocket-version": "13",
    }


@pytest.fixture
def scope(websocket_request_headers: dict[str, str]) -> Scope:
    return {
        "type": "websocket",
        "path": "/ws",
        "raw_path": "/ws",
        "root_path": "/",
        "scheme": "ws",
        "headers": [
            ("host", "localhost"),
            *websocket_request_headers.items(),
        ],
        "subprotocols": [],
        "server": ("localhost", 8000),
    }


@pytest.mark.anyio
class TestASGIWebSocketAsyncNetworkStream:
    async def test_write(self, scope: Scope):
        received_messages = []

        async def app(scope, receive, send):
            await send({"type": "websocket.accept"})
            message = await receive()
            received_messages.append(message)
            while message["type"] != "websocket.disconnect":
                message = await receive()
                received_messages.append(message)

        connection = wsproto.connection.Connection(wsproto.connection.CLIENT)
        async with (
            create_task_group() as tg,
            ASGIWebSocketAsyncNetworkStream(app, scope, tg) as (stream, _),
        ):
            text_event = wsproto.events.TextMessage("CLIENT_MESSAGE")
            await stream.write(connection.send(text_event))

            bytes_event = wsproto.events.BytesMessage(b"CLIENT_MESSAGE")
            await stream.write(connection.send(bytes_event))

            close_event = wsproto.events.CloseConnection(1000)
            await stream.write(connection.send(close_event))

            # Add a small delay to ensure the app has processed all messages
            await anyio.sleep(0.1)

        assert received_messages == [
            {"type": "websocket.connect"},
            {"type": "websocket.receive", "text": "CLIENT_MESSAGE"},
            {"type": "websocket.receive", "bytes": b"CLIENT_MESSAGE"},
            {"type": "websocket.disconnect", "code": 1000, "reason": ""},
        ]

    async def test_write_unhandled_event(self, scope: Scope):
        async def app(scope, receive, send):
            await send({"type": "websocket.accept"})
            await receive()

        connection = wsproto.connection.Connection(wsproto.connection.CLIENT)
        async with (
            create_task_group() as tg,
            ASGIWebSocketAsyncNetworkStream(app, scope, tg) as (stream, _),
        ):
            with pytest.raises(UnhandledWebSocketEvent):
                ping_event = wsproto.events.Ping(b"PING")
                await stream.write(connection.send(ping_event))

    @pytest.mark.parametrize("binary", [False, True])
    @pytest.mark.parametrize("chunk_size", [1, 4096])
    @pytest.mark.parametrize("empty_first_fragment", [False, True])
    async def test_write_fragmented_messages(
        self, scope: Scope, binary: bool, chunk_size: int, empty_first_fragment: bool
    ):
        received_messages = []
        finished = anyio.Event()

        async def app(scope, receive, send):
            await receive()
            await send({"type": "websocket.accept"})
            while True:
                message = await receive()
                if message["type"] == "websocket.disconnect":
                    finished.set()
                    return
                received_messages.append(message)

        fragments = ["", "안녕", "🌍"] if empty_first_fragment else ["안", "녕", "🌍"]
        key = "bytes" if binary else "text"
        expected = "안녕🌍".encode() if binary else "안녕🌍"
        empty = b"" if binary else ""
        connection = wsproto.connection.Connection(wsproto.connection.CLIENT)
        async with (
            create_task_group() as tg,
            ASGIWebSocketAsyncNetworkStream(app, scope, tg) as (stream, _),
        ):
            events = [
                _message_event(
                    fragment,
                    binary=binary,
                    message_finished=index == len(fragments) - 1,
                )
                for index, fragment in enumerate(fragments)
            ]
            events.extend(
                [
                    _message_event("", binary=binary),
                    _message_event("안녕🌍", binary=binary),
                ]
            )
            for event in events:
                data = connection.send(event)
                for offset in range(0, len(data), chunk_size):
                    await stream.write(data[offset : offset + chunk_size])
            await stream.write(connection.send(wsproto.events.CloseConnection(1000)))
            with anyio.fail_after(1):
                await finished.wait()

        assert received_messages == [
            {"type": "websocket.receive", key: expected},
            {"type": "websocket.receive", key: empty},
            {"type": "websocket.receive", key: expected},
        ]

    @pytest.mark.parametrize(
        "fields,code,reason",
        [
            ({}, 1000, ""),
            ({"code": 1001}, 1001, ""),
            ({"reason": "bye"}, 1000, "bye"),
            ({"code": 1001, "reason": "bye"}, 1001, "bye"),
        ],
    )
    async def test_read(self, scope, fields, code, reason):
        async def app(scope, receive, send):
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.send", "text": "SERVER_MESSAGE"})
            await send({"type": "websocket.send", "bytes": b"SERVER_MESSAGE"})
            await send({"type": "websocket.close", **fields})

        connection = wsproto.connection.Connection(wsproto.connection.CLIENT)
        events = []
        async with (
            create_task_group() as tg,
            ASGIWebSocketAsyncNetworkStream(app, scope, tg) as (stream, _),
        ):
            for _ in range(3):
                data = await stream.read(4096)
                connection.receive_data(data)

        events = list(connection.events())
        assert events == [
            wsproto.events.TextMessage("SERVER_MESSAGE"),
            wsproto.events.BytesMessage(bytearray(b"SERVER_MESSAGE")),
            wsproto.events.CloseConnection(code, reason),
        ]

    async def test_read_during_and_after_close(self, scope: Scope) -> None:
        async def app(scope: Scope, receive: Receive, send: Send) -> None:
            await receive()
            await send({"type": "websocket.accept"})
            await receive()

        received: list[bytes | httpcore.ReadError] = []
        with anyio.fail_after(5):
            async with (
                create_task_group() as tg,
                ASGIWebSocketAsyncNetworkStream(app, scope, tg) as (stream, _),
            ):

                async def read() -> None:
                    try:
                        received.append(await stream.read(4096))
                    except httpcore.ReadError as exc:
                        received.append(exc)

                tg.start_soon(read)
                await anyio.wait_all_tasks_blocked()
                await stream.aclose()
                with pytest.raises(httpcore.ReadError):
                    await stream.read(4096)

        assert len(received) == 1
        assert received[0] == b"" or isinstance(received[0], httpcore.ReadError)

    async def test_read_unhandled_asgi_message(self, scope):
        async def app(scope, receive, send):
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.foo"})

        async with (
            create_task_group() as tg,
            ASGIWebSocketAsyncNetworkStream(app, scope, tg) as (stream, _),
        ):
            with pytest.raises(UnhandledASGIMessageType):
                await stream.read(4096)

    @pytest.mark.parametrize(
        "fields,code,reason",
        [({}, 1000, ""), ({"reason": "bye"}, 1000, "bye"), ({"code": 1001}, 1001, "")],
    )
    async def test_close_immediately(self, scope, fields, code, reason):
        async def app(scope, receive, send):
            await send({"type": "websocket.close", **fields})

        with pytest.raises(ExceptionGroup) as excinfo:
            async with (
                create_task_group() as tg,
                ASGIWebSocketAsyncNetworkStream(app, scope, tg),
            ):
                pass
        error = excinfo.value.exceptions[0]
        assert isinstance(error, WebSocketDisconnect)
        assert error.code == code
        assert error.reason == reason

    async def test_denial_response(self, scope):
        async def app(scope, receive, send):
            await send(
                {"type": "websocket.http.response.start", "status": 401, "headers": []}
            )
            await send(
                {"type": "websocket.http.response.body", "body": b"Unauthorized"}
            )

        with pytest.raises(ExceptionGroup) as excinfo:
            async with (
                create_task_group() as tg,
                ASGIWebSocketAsyncNetworkStream(app, scope, tg),
            ):
                pass
        error = excinfo.value.exceptions[0]
        assert isinstance(error, WebSocketUpgradeError)
        assert error.response.status_code == 401
        assert error.response.content == b"Unauthorized"

    async def test_exception(self, scope):
        async def app(scope, receive, send):
            raise RuntimeError("Error")

        with pytest.raises(ExceptionGroup) as excinfo:
            async with (
                create_task_group() as tg,
                ASGIWebSocketAsyncNetworkStream(app, scope, tg),
            ):
                pass
        error = excinfo.value.exceptions[0]
        assert isinstance(error, WebSocketDisconnect)
        assert error.code == 1011
        assert error.reason == "Error"

    async def test_never_accepts(self, scope: Scope):
        async def app(scope, receive, send):
            return

        with pytest.raises(ExceptionGroup) as excinfo:
            async with (
                create_task_group() as tg,
                ASGIWebSocketAsyncNetworkStream(app, scope, tg),
            ):
                pass

        assert excinfo.group_contains(RuntimeError)

    async def test_app_exception_with_closed_send_queue(self, scope: Scope):
        async def app(scope, receive, send):
            await send({"type": "websocket.accept"})
            await receive()
            raise RuntimeError("App error")

        async with (
            create_task_group() as tg,
            ASGIWebSocketAsyncNetworkStream(app, scope, tg) as (stream, _),
        ):
            await stream._send_queue.aclose()
            await stream.send({"type": "websocket.receive", "text": "trigger"})


@pytest.fixture
def test_app() -> Starlette:
    async def http_endpoint(request):
        return PlainTextResponse("Hello, world!")

    async def websocket_endpoint(websocket: WebSocket):
        await websocket.accept()
        await websocket.receive_text()
        await websocket.close()

    routes = [
        Route("/http", endpoint=http_endpoint),
        WebSocketRoute("/ws", endpoint=websocket_endpoint),
    ]

    return Starlette(routes=routes)


@pytest.mark.anyio
class TestASGIWebSocketTransport:
    async def test_preserves_raw_accept_headers(
        self, websocket_request_headers: dict[str, str]
    ):
        headers = [(b"x-label", b"caf\xe9"), (b"x-label", b"region: \xc3\xa9")]

        async def app(scope: Scope, receive: Receive, send: Send):
            await receive()
            await send({"type": "websocket.accept", "headers": headers})

        async with ASGIWebSocketTransport(app=app) as transport:
            request = httpx.Request(
                "GET", "ws://localhost/ws", headers=websocket_request_headers
            )
            response = await transport.handle_async_request(request)
            assert [h for h in response.headers.raw if h[0] == b"x-label"] == headers

    async def test_http(self, test_app: Starlette):
        async with ASGIWebSocketTransport(app=test_app) as transport:
            request = httpx.Request("GET", "http://localhost:8000/http")
            response = await transport.handle_async_request(request)
            assert response.status_code == 200

    @pytest.mark.parametrize(
        "url,headers",
        [
            ("ws://localhost:8000/ws", {}),
            ("wss://localhost:8000/ws", {}),
            ("http://localhost:8000/ws", {"upgrade": "websocket"}),
        ],
    )
    async def test_websocket(
        self,
        url: str,
        headers: dict[str, Any],
        test_app: Starlette,
        websocket_request_headers: dict[str, str],
    ):
        async with ASGIWebSocketTransport(app=test_app) as transport:
            request = httpx.Request(
                "GET", url, headers={**websocket_request_headers, **headers}
            )
            response = await transport.handle_async_request(request)
            assert response.status_code == 101

            assert isinstance(
                response.extensions["network_stream"], ASGIWebSocketAsyncNetworkStream
            )

    @pytest.mark.parametrize("stream_count", [1, 3])
    async def test_transport_exit_closes_stream_queues(
        self,
        stream_count: int,
        test_app: Starlette,
        websocket_request_headers: dict[str, str],
    ):
        async with ASGIWebSocketTransport(app=test_app) as transport:
            streams = []
            for _ in range(stream_count):
                request = httpx.Request(
                    "GET",
                    "ws://localhost:8000/ws",
                    headers=websocket_request_headers,
                )
                response = await transport.handle_async_request(request)
                streams.append(response.extensions["network_stream"])

        for stream in streams:
            with pytest.raises(ClosedResourceError):
                await stream._receive_queue.send({})
            with pytest.raises(ClosedResourceError):
                await stream._send_queue.send({})

    async def test_aclose_after_transport_exit_does_not_raise(
        self,
        test_app: Starlette,
        websocket_request_headers: dict[str, str],
    ):
        async with ASGIWebSocketTransport(app=test_app) as transport:
            request = httpx.Request(
                "GET", "ws://localhost:8000/ws", headers=websocket_request_headers
            )
            response = await transport.handle_async_request(request)
            stream = response.extensions["network_stream"]

        await stream.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("concurrent", [False, True])
async def test_websocket_request_scopes_are_independent(concurrent):
    async def app(scope, receive, send):
        assert (await receive())["type"] == "websocket.connect"
        await send({"type": "websocket.accept"})
        await send(
            {
                "type": "websocket.send",
                "text": "|".join(
                    (
                        scope["path"],
                        scope["query_string"].decode(),
                        dict(scope["headers"])[b"x-test-name"].decode(),
                    )
                ),
            }
        )
        await receive()

    results = {}
    names = ["first", "second", "third", "fourth"]
    async with httpx.AsyncClient(
        transport=ASGIWebSocketTransport(app), base_url="http://test"
    ) as client:

        async def connect(name):
            async with aconnect_ws(
                f"/{name}?name={name}", client, headers={"x-test-name": name}
            ) as websocket:
                results[name] = await websocket.receive_text()

        if concurrent:
            async with create_task_group() as task_group:
                for name in names:
                    task_group.start_soon(connect, name)
        else:
            for name in names:
                await connect(name)

    assert results == {name: f"/{name}|name={name}|{name}" for name in names}


@pytest.mark.anyio
async def test_subprotocol_support():
    async def websocket_endpoint(websocket: WebSocket):
        await websocket.accept("custom_protocol")
        assert websocket.scope.get("subprotocols") == ["custom_protocol"]
        await websocket.send_text("SERVER_MESSAGE")
        await websocket.close()

    app = Starlette(
        routes=[
            WebSocketRoute("/ws", endpoint=websocket_endpoint),
        ]
    )

    async with (
        httpx.AsyncClient(transport=ASGIWebSocketTransport(app)) as client,
        aconnect_ws(
            "ws://localhost:8000/ws", client, subprotocols=["custom_protocol"]
        ) as ws,
    ):
        await ws.receive_text()
        assert ws.subprotocol == "custom_protocol"


@pytest.mark.anyio
async def test_keepalive_ping_disabled():
    async def websocket_endpoint(websocket: WebSocket):
        await websocket.accept()
        await websocket.receive_text()
        await websocket.close()

    app = Starlette(
        routes=[
            WebSocketRoute("/ws", endpoint=websocket_endpoint),
        ]
    )

    async with (
        httpx.AsyncClient(transport=ASGIWebSocketTransport(app)) as client,
        aconnect_ws("ws://localhost:8000/ws", client) as ws,
    ):
        assert ws._keepalive_ping_interval_seconds is None


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["text", "binary"])
async def test_receive_fragmented_json(mode):
    async def websocket_endpoint(websocket: WebSocket):
        await websocket.accept()
        message = await websocket.receive_json(mode=mode)
        await websocket.send_json(message, mode=mode)
        await websocket.close()

    app = Starlette(routes=[WebSocketRoute("/ws", endpoint=websocket_endpoint)])
    binary = mode == "binary"
    with anyio.fail_after(1):
        async with (
            httpx.AsyncClient(transport=ASGIWebSocketTransport(app)) as client,
            aconnect_ws("ws://localhost:8000/ws", client) as ws,
        ):
            await ws.send(
                _message_event('{"message":', binary=binary, message_finished=False)
            )
            await ws.send(_message_event(' "안녕🌍"}', binary=binary))
            assert await ws.receive_json(mode=mode) == {"message": "안녕🌍"}


@pytest.mark.anyio
async def test_cancel_scope_integrity():
    async def websocket_endpoint(websocket: WebSocket):
        await websocket.accept()
        await websocket.receive_text()
        await websocket.close()

    app = Starlette(
        routes=[
            WebSocketRoute("/ws", endpoint=websocket_endpoint),
        ]
    )

    async with httpx.AsyncClient(transport=ASGIWebSocketTransport(app)) as client:
        with CancelScope():
            async with aconnect_ws("ws://localhost:8000/ws", client):
                pass


@pytest.mark.anyio
async def test_connect_timeout_tells_the_app_and_lets_the_client_leave():
    messages: list[str] = []

    async def app(scope, receive, send):
        await receive()
        messages.append((await receive())["type"])

    with anyio.fail_after(5):
        transport = ASGIWebSocketTransport(app, initial_receive_timeout=0.1)
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(
                RuntimeError, match="didn't accept the connection in time"
            ):
                async with aconnect_ws("ws://localhost:8000/ws", client):
                    pass

    assert messages == ["websocket.disconnect"]


@pytest.mark.anyio
async def test_cancelled_connect_tells_the_app_and_lets_the_client_leave():
    messages: list[str] = []

    async def app(scope, receive, send):
        await receive()
        messages.append((await receive())["type"])

    with anyio.fail_after(5):
        transport = ASGIWebSocketTransport(app, initial_receive_timeout=10)
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(TimeoutError):
                with anyio.fail_after(0.1):
                    async with aconnect_ws("ws://localhost:8000/ws", client):
                        pass

    assert messages == ["websocket.disconnect"]


@pytest.mark.anyio
async def test_receive():
    messages: list[str] = []

    async def websocket_endpoint(websocket: WebSocket):
        await websocket.accept()
        messages.append(await websocket.receive_text())
        await websocket.close()

    app = Starlette(
        routes=[
            WebSocketRoute("/ws", endpoint=websocket_endpoint),
        ]
    )

    async with (
        httpx.AsyncClient(transport=ASGIWebSocketTransport(app)) as client,
        aconnect_ws("ws://localhost:8000/ws", client) as ws,
    ):
        await ws.send_text("RESULT")

    assert len(messages) == 1
    assert messages[0] == "RESULT"


@pytest.mark.anyio
async def test_close_session_from_another_task() -> None:
    async def websocket_endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.receive()

    app = Starlette(routes=[WebSocketRoute("/ws", endpoint=websocket_endpoint)])
    exit_requested = anyio.Event()
    with anyio.fail_after(5):
        async with httpx.AsyncClient(
            transport=ASGIWebSocketTransport(app), base_url="http://test"
        ) as client:

            async def connection(
                *, task_status: anyio.abc.TaskStatus[AsyncWebSocketSession]
            ) -> None:
                async with aconnect_ws("/ws", client) as websocket:
                    task_status.started(websocket)
                    await exit_requested.wait()

            async with create_task_group() as task_group:
                websocket = await task_group.start(connection)
                await anyio.wait_all_tasks_blocked()
                await websocket.close()
                await anyio.wait_all_tasks_blocked()
                exit_requested.set()
