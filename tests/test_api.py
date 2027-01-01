import concurrent.futures
import queue
import sys
import threading
import time
from unittest.mock import MagicMock, call, patch

import anyio
import httpcore
import httpx
import pytest
import wsproto
from httpcore import AsyncNetworkStream, NetworkStream
from starlette.websockets import WebSocket
from starlette.websockets import WebSocketDisconnect as StarletteWebSocketDisconnect

from httpx_ws import (
    AsyncWebSocketClient,
    AsyncWebSocketSession,
    JSONMode,
    WebSocketClient,
    WebSocketDisconnect,
    WebSocketInvalidTypeReceived,
    WebSocketNetworkError,
    WebSocketSession,
    WebSocketUpgradeError,
    aconnect_ws,
    connect_ws,
)
from tests.conftest import ServerFactoryFixture


@pytest.mark.anyio
async def test_upgrade_error():
    def handler(request):
        return httpx.Response(400)

    with (
        httpx.Client(
            base_url="http://localhost:8000", transport=httpx.MockTransport(handler)
        ) as client,
        pytest.raises(WebSocketUpgradeError),
        connect_ws("http://socket/ws", client),
    ):
        pass

    async with httpx.AsyncClient(
        base_url="http://localhost:8000", transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(WebSocketUpgradeError):
            async with aconnect_ws("http://socket/ws", client):
                pass


@pytest.mark.anyio
class TestSend:
    async def test_send_error(self):
        class MockNetworkStream(NetworkStream):
            def __init__(self) -> None:
                self.connection = wsproto.connection.Connection(
                    wsproto.connection.ConnectionType.SERVER
                )
                self._should_close = False

            def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
                while not self._should_close:
                    time.sleep(0.1)
                raise httpcore.ReadError()

            def write(self, buffer: bytes, timeout: float | None = None) -> None:
                raise httpcore.WriteError()

            def close(self) -> None:
                self._should_close = True

        stream = MockNetworkStream()
        with (
            pytest.raises(WebSocketNetworkError),
            WebSocketSession(stream) as websocket_session,
        ):
            websocket_session.send(wsproto.events.Ping())

    async def test_async_send_error(self):
        class AsyncMockNetworkStream(AsyncNetworkStream):
            def __init__(self) -> None:
                self.connection = wsproto.connection.Connection(
                    wsproto.connection.ConnectionType.SERVER
                )
                self._should_close = False

            async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
                while not self._should_close:
                    await anyio.sleep(0.1)
                raise httpcore.ReadError()

            async def write(self, buffer: bytes, timeout: float | None = None) -> None:
                raise httpcore.WriteError()

            async def aclose(self) -> None:
                self._should_close = True

        stream = AsyncMockNetworkStream()
        with pytest.RaisesGroup(WebSocketNetworkError):
            async with AsyncWebSocketSession(stream) as websocket_session:
                await websocket_session.send(wsproto.events.Ping())

    async def test_send(
        self,
        server_factory: ServerFactoryFixture,
        on_receive_message: MagicMock,
    ):
        async def websocket_endpoint(websocket: WebSocket):
            await websocket.accept()

            message = await websocket.receive_text()
            on_receive_message(message)

            await websocket.close()

        with server_factory(websocket_endpoint) as socket:
            with (
                httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
                connect_ws("http://socket/ws", client) as ws,
            ):
                ws.send(wsproto.events.TextMessage(data="CLIENT_MESSAGE"))

            async with (
                httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=socket)
                ) as aclient,
                aconnect_ws("http://socket/ws", aclient) as aws,
            ):
                await aws.send(wsproto.events.TextMessage(data="CLIENT_MESSAGE"))

        on_receive_message.assert_has_calls(
            [call("CLIENT_MESSAGE"), call("CLIENT_MESSAGE")]
        )

    async def test_send_text(
        self,
        server_factory: ServerFactoryFixture,
        on_receive_message: MagicMock,
    ):
        async def websocket_endpoint(websocket: WebSocket):
            await websocket.accept()

            message = await websocket.receive_text()
            on_receive_message(message)

            await websocket.close()

        with server_factory(websocket_endpoint) as socket:
            with (
                httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
                connect_ws("http://socket/ws", client) as ws,
            ):
                ws.send_text("CLIENT_MESSAGE")

            async with (
                httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=socket)
                ) as aclient,
                aconnect_ws("http://socket/ws", aclient) as aws,
            ):
                await aws.send_text("CLIENT_MESSAGE")

        on_receive_message.assert_has_calls(
            [call("CLIENT_MESSAGE"), call("CLIENT_MESSAGE")]
        )

    async def test_send_bytes(
        self,
        server_factory: ServerFactoryFixture,
        on_receive_message: MagicMock,
    ):
        async def websocket_endpoint(websocket: WebSocket):
            await websocket.accept()

            message = await websocket.receive_bytes()
            on_receive_message(message)

            await websocket.close()

        with server_factory(websocket_endpoint) as socket:
            with (
                httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
                connect_ws("http://socket/ws", client) as ws,
            ):
                ws.send_bytes(b"CLIENT_MESSAGE")

            async with (
                httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=socket)
                ) as aclient,
                aconnect_ws("http://socket/ws", aclient) as aws,
            ):
                await aws.send_bytes(b"CLIENT_MESSAGE")

        on_receive_message.assert_has_calls(
            [call(b"CLIENT_MESSAGE"), call(b"CLIENT_MESSAGE")]
        )

    @pytest.mark.parametrize("mode", ["text", "binary"])
    async def test_send_json(
        self,
        mode: JSONMode,
        server_factory: ServerFactoryFixture,
        on_receive_message: MagicMock,
    ):
        async def websocket_endpoint(websocket: WebSocket):
            await websocket.accept()

            message = await websocket.receive_json(mode=mode)
            on_receive_message(message)

            await websocket.close()

        with server_factory(websocket_endpoint) as socket:
            with (
                httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
                connect_ws("http://socket/ws", client) as ws,
            ):
                ws.send_json({"message": "CLIENT_MESSAGE"}, mode=mode)

            async with (
                httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=socket)
                ) as aclient,
                aconnect_ws("http://socket/ws", aclient) as aws,
            ):
                await aws.send_json({"message": "CLIENT_MESSAGE"}, mode=mode)

        on_receive_message.assert_has_calls(
            [call({"message": "CLIENT_MESSAGE"}), call({"message": "CLIENT_MESSAGE"})]
        )


@pytest.mark.anyio
class TestReceive:
    async def test_receive_error(self):
        class MockNetworkStream(NetworkStream):
            def __init__(self) -> None:
                self.connection = wsproto.connection.Connection(
                    wsproto.connection.ConnectionType.SERVER
                )

            def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
                raise httpcore.ReadError()

            def write(self, buffer: bytes, timeout: float | None = None) -> None:
                pass

            def close(self) -> None:
                pass

        stream = MockNetworkStream()
        with (
            pytest.raises(WebSocketNetworkError),
            WebSocketSession(stream) as websocket_session,
        ):
            websocket_session.receive()

    def test_receive_closed_socket(self):
        class MockNetworkStream(NetworkStream):
            def __init__(self) -> None:
                self.connection = wsproto.connection.Connection(
                    wsproto.connection.ConnectionType.SERVER
                )

            def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
                return b""

            def write(self, buffer: bytes, timeout: float | None = None) -> None:
                pass

            def close(self) -> None:
                pass

        stream = MockNetworkStream()
        with (
            pytest.raises(WebSocketNetworkError),
            WebSocketSession(stream) as websocket_session,
        ):
            websocket_session.receive()

    def test_receive_timeout(self):
        class MockNetworkStream(NetworkStream):
            def __init__(self) -> None:
                self.connection = wsproto.connection.Connection(
                    wsproto.connection.ConnectionType.SERVER
                )

            def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
                time.sleep(0.2)
                return b""

            def write(self, buffer: bytes, timeout: float | None = None) -> None:
                pass

            def close(self) -> None:
                pass

        stream = MockNetworkStream()
        with pytest.raises(TimeoutError), WebSocketSession(stream) as websocket_session:
            websocket_session.receive(timeout=0.1)

    async def test_async_receive_error(self):
        class AsyncMockNetworkStream(AsyncNetworkStream):
            def __init__(self) -> None:
                self.connection = wsproto.connection.Connection(
                    wsproto.connection.ConnectionType.SERVER
                )

            async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
                raise httpcore.ReadError()

            async def write(self, buffer: bytes, timeout: float | None = None) -> None:
                pass

            async def aclose(self) -> None:
                pass

        stream = AsyncMockNetworkStream()
        with pytest.RaisesGroup(WebSocketNetworkError):
            async with AsyncWebSocketSession(stream) as websocket_session:
                await websocket_session.receive()

    async def test_async_receive_closed_socket(self):
        class AsyncMockNetworkStream(AsyncNetworkStream):
            def __init__(self) -> None:
                self.connection = wsproto.connection.Connection(
                    wsproto.connection.ConnectionType.SERVER
                )

            async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
                return b""

            async def write(self, buffer: bytes, timeout: float | None = None) -> None:
                pass

            async def aclose(self) -> None:
                pass

        stream = AsyncMockNetworkStream()
        with pytest.RaisesGroup(WebSocketNetworkError):
            async with AsyncWebSocketSession(stream) as websocket_session:
                await websocket_session.receive()

    async def test_receive(self, server_factory: ServerFactoryFixture):
        async def websocket_endpoint(websocket: WebSocket):
            await websocket.accept()

            await websocket.send_text("SERVER_MESSAGE")

            await websocket.close()

        with server_factory(websocket_endpoint) as socket:
            with (
                httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
                connect_ws("http://socket/ws", client) as ws,
            ):
                event = ws.receive()
                assert isinstance(event, wsproto.events.TextMessage)
                assert event.data == "SERVER_MESSAGE"

            async with (
                httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=socket)
                ) as aclient,
                aconnect_ws("http://socket/ws", aclient) as aws,
            ):
                event = await aws.receive()
                assert isinstance(event, wsproto.events.TextMessage)
                assert event.data == "SERVER_MESSAGE"

    @pytest.mark.parametrize(
        "message_type, fragments, expected",
        [
            (wsproto.events.TextMessage, ["fr", "", "ag", "ment"], "fragment"),
            (wsproto.events.BytesMessage, [b"fr", b"", b"ag", b"ment"], b"fragment"),
        ],
    )
    async def test_receive_fragmented_message(self, message_type, fragments, expected):
        server = wsproto.connection.Connection(wsproto.ConnectionType.SERVER)
        frames = [
            server.send(message_type(data, message_finished=False))
            for data in fragments[:-1]
        ]
        frames.append(server.send(message_type(fragments[-1])))
        frames.append(server.send(wsproto.events.TextMessage("next")))
        frames.append(server.send(wsproto.events.CloseConnection(1000)))

        stream = MagicMock(spec=NetworkStream)
        stream.read.side_effect = frames
        with WebSocketSession(stream, keepalive_ping_interval_seconds=None) as session:
            assert session.receive(timeout=1) == message_type(expected)
            assert session.receive_text(timeout=1) == "next"

        async_stream = MagicMock(spec=AsyncNetworkStream)
        async_stream.read.side_effect = frames
        async with AsyncWebSocketSession(
            async_stream, keepalive_ping_interval_seconds=None
        ) as async_session:
            assert await async_session.receive(timeout=1) == message_type(expected)
            assert await async_session.receive_text(timeout=1) == "next"

    @pytest.mark.parametrize("limit", [1024, 4096])
    @pytest.mark.parametrize(
        "full_message,send_method",
        [
            pytest.param(b"A" * 1024 * 4, "send_bytes", id="bytes"),
            pytest.param("é" * 2048, "send_text", id="utf8-text"),
        ],
    )
    async def test_receive_message_size_limit(
        self,
        limit: int,
        full_message: str | bytes,
        send_method: str,
        server_factory: ServerFactoryFixture,
    ):
        async def websocket_endpoint(websocket: WebSocket):
            await websocket.accept()

            method = getattr(websocket, send_method)
            await method(full_message)

            await websocket.close()

        with server_factory(websocket_endpoint) as socket:
            with (
                httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
                connect_ws(
                    "http://socket/ws", client, max_message_size_bytes=limit
                ) as ws,
            ):
                if limit == 1024:
                    with pytest.raises(WebSocketDisconnect) as excinfo:
                        ws.receive(timeout=1)
                    assert excinfo.value.code == 1009
                else:
                    event = ws.receive(timeout=1)
                    assert isinstance(event, wsproto.events.Message)
                    assert event.data == full_message

            async with (
                httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=socket)
                ) as aclient,
                aconnect_ws(
                    "http://socket/ws", aclient, max_message_size_bytes=limit
                ) as aws,
            ):
                if limit == 1024:
                    with pytest.raises(WebSocketDisconnect) as excinfo:
                        await aws.receive(timeout=1)
                    assert excinfo.value.code == 1009
                else:
                    event = await aws.receive(timeout=1)
                    assert isinstance(event, wsproto.events.Message)
                    assert event.data == full_message

    async def test_receive_text(self, server_factory: ServerFactoryFixture):
        async def websocket_endpoint(websocket: WebSocket):
            await websocket.accept()

            await websocket.send_text("SERVER_MESSAGE")

            await websocket.close()

        with server_factory(websocket_endpoint) as socket:
            with (
                httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
                connect_ws("http://socket/ws", client) as ws,
            ):
                data = ws.receive_text()
                assert data == "SERVER_MESSAGE"

            async with (
                httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=socket)
                ) as aclient,
                aconnect_ws("http://socket/ws", aclient) as aws,
            ):
                data = await aws.receive_text()
                assert data == "SERVER_MESSAGE"

    async def test_receive_text_invalid_type(
        self, server_factory: ServerFactoryFixture
    ):
        async def websocket_endpoint(websocket: WebSocket):
            await websocket.accept()

            await websocket.send_bytes(b"SERVER_MESSAGE")

            await websocket.close()

        with server_factory(websocket_endpoint) as socket:
            with (
                httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
                connect_ws("http://socket/ws", client) as ws,
                pytest.raises(WebSocketInvalidTypeReceived),
            ):
                ws.receive_text()

            async with (
                httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=socket)
                ) as aclient,
                aconnect_ws("http://socket/ws", aclient) as aws,
            ):
                with pytest.raises(WebSocketInvalidTypeReceived):
                    await aws.receive_text()

    async def test_receive_bytes(self, server_factory: ServerFactoryFixture):
        async def websocket_endpoint(websocket: WebSocket):
            await websocket.accept()

            await websocket.send_bytes(b"SERVER_MESSAGE")

            await websocket.close()

        with server_factory(websocket_endpoint) as socket:
            with (
                httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
                connect_ws("http://socket/ws", client) as ws,
            ):
                data = ws.receive_bytes()
                assert isinstance(data, bytes)
                assert data == b"SERVER_MESSAGE"

            async with (
                httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=socket)
                ) as aclient,
                aconnect_ws("http://socket/ws", aclient) as aws,
            ):
                data = await aws.receive_bytes()
                assert isinstance(data, bytes)
                assert data == b"SERVER_MESSAGE"

    async def test_receive_bytes_invalid_type(
        self, server_factory: ServerFactoryFixture
    ):
        async def websocket_endpoint(websocket: WebSocket):
            await websocket.accept()

            await websocket.send_text("SERVER_MESSAGE")

            await websocket.close()

        with server_factory(websocket_endpoint) as socket:
            with (
                httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
                connect_ws("http://socket/ws", client) as ws,
                pytest.raises(WebSocketInvalidTypeReceived),
            ):
                ws.receive_bytes()

            async with (
                httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=socket)
                ) as aclient,
                aconnect_ws("http://socket/ws", aclient) as aws,
            ):
                with pytest.raises(WebSocketInvalidTypeReceived):
                    await aws.receive_bytes()

    @pytest.mark.parametrize("mode", ["text", "binary"])
    async def test_receive_json(
        self, mode: JSONMode, server_factory: ServerFactoryFixture
    ):
        async def websocket_endpoint(websocket: WebSocket):
            await websocket.accept()

            await websocket.send_json({"message": "SERVER_MESSAGE"}, mode=mode)

            await websocket.close()

        with server_factory(websocket_endpoint) as socket:
            with (
                httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
                connect_ws("http://socket/ws", client) as ws,
            ):
                data = ws.receive_json(mode=mode)
                assert data == {"message": "SERVER_MESSAGE"}

            async with (
                httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=socket)
                ) as aclient,
                aconnect_ws("http://socket/ws", aclient) as aws,
            ):
                data = await aws.receive_json(mode=mode)
                assert data == {"message": "SERVER_MESSAGE"}


@pytest.mark.anyio
class TestReceivePing:
    async def test_receive_ping(self):
        class MockNetworkStream(NetworkStream):
            def __init__(self) -> None:
                self.connection = wsproto.connection.Connection(
                    wsproto.connection.ConnectionType.SERVER
                )
                self.events_to_send = [
                    wsproto.events.Ping(b"SERVER_PING"),
                    wsproto.events.CloseConnection(1000),
                ]

            def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
                try:
                    event = self.events_to_send.pop(0)
                    return self.connection.send(event)
                except IndexError:
                    raise httpcore.ReadError()

            def write(self, buffer: bytes, timeout: float | None = None) -> None:
                self.connection.receive_data(buffer)

            def close(self) -> None:
                pass

        stream = MockNetworkStream()
        with WebSocketSession(stream):
            await anyio.sleep(0.1)

        received_events = list(stream.connection.events())
        assert received_events == [
            wsproto.events.Pong(b"SERVER_PING"),
            wsproto.events.CloseConnection(1000, ""),
        ]

    async def test_async_receive_ping(self):
        class MockAsyncNetworkStream(AsyncNetworkStream):
            def __init__(self) -> None:
                self.connection = wsproto.connection.Connection(
                    wsproto.connection.ConnectionType.SERVER
                )
                self.events_to_send = [
                    wsproto.events.Ping(b"SERVER_PING"),
                    wsproto.events.CloseConnection(1000),
                ]

            async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
                try:
                    event = self.events_to_send.pop(0)
                    return self.connection.send(event)
                except IndexError:
                    raise httpcore.ReadError()

            async def write(self, buffer: bytes, timeout: float | None = None) -> None:
                self.connection.receive_data(buffer)

            async def aclose(self) -> None:
                pass

        stream = MockAsyncNetworkStream()
        async with AsyncWebSocketSession(stream):
            await anyio.sleep(0.1)

        received_events = list(stream.connection.events())
        assert received_events == [
            wsproto.events.Pong(b"SERVER_PING"),
            wsproto.events.CloseConnection(1000, ""),
        ]

    async def test_async_receive_ping_with_buffered_messages(self):
        server = wsproto.connection.Connection(wsproto.ConnectionType.SERVER)
        stream = MagicMock(spec=AsyncNetworkStream)
        stream.read.side_effect = [
            server.send(wsproto.events.TextMessage("first")),
            server.send(wsproto.events.Ping(b"first")),
            server.send(wsproto.events.TextMessage("second")),
            server.send(wsproto.events.Ping(b"second")),
            server.send(wsproto.events.CloseConnection(1000)),
        ]
        stream.write.side_effect = server.receive_data

        async with AsyncWebSocketSession(
            stream, queue_size=1, keepalive_ping_interval_seconds=None
        ) as session:
            await anyio.wait_all_tasks_blocked()
            assert list(server.events()) == [wsproto.events.Pong(b"first")]
            assert await session.receive_text(timeout=1) == "first"

            await anyio.wait_all_tasks_blocked()
            assert list(server.events()) == [wsproto.events.Pong(b"second")]
            assert await session.receive_text(timeout=1) == "second"


@pytest.mark.anyio
class TestKeepalivePing:
    async def test_keepalive_ping(self):
        class MockNetworkStream(NetworkStream):
            def __init__(self) -> None:
                self.connection = wsproto.connection.Connection(
                    wsproto.connection.ConnectionType.SERVER
                )
                self._should_close = False
                self.ping_received = 0
                self.ping_answered = 0
                self.events_to_send: queue.Queue[wsproto.events.Event] = queue.Queue()

            def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
                while not self._should_close:
                    try:
                        event = self.events_to_send.get_nowait()
                        self.ping_answered += 1
                        return self.connection.send(event)
                    except queue.Empty:
                        pass
                raise httpcore.ReadError()

            def write(self, buffer: bytes, timeout: float | None = None) -> None:
                self.connection.receive_data(buffer)
                for event in self.connection.events():
                    if isinstance(event, wsproto.events.Ping):
                        self.ping_received += 1
                        self.events_to_send.put(event.response())

            def close(self) -> None:
                self._should_close = True

        stream = MockNetworkStream()
        with WebSocketSession(
            stream,
            keepalive_ping_interval_seconds=0.1,
            keepalive_ping_timeout_seconds=0.1,
        ):
            await anyio.sleep(0.2)

        assert stream.ping_received >= 1
        assert stream.ping_answered >= 1

    def test_keepalive_ping_exits_when_closing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        read_started = threading.Event()
        closed = threading.Event()
        writes: list[bytes] = []

        class MockNetworkStream(NetworkStream):
            def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
                read_started.set()
                assert closed.wait(5)
                return b""

            def write(self, buffer: bytes, timeout: float | None = None) -> None:
                writes.append(buffer)

            def close(self) -> None:
                closed.set()

        session = WebSocketSession(
            MockNetworkStream(), keepalive_ping_interval_seconds=0
        )
        ping = session.ping

        def ping_while_closing(payload: bytes = b"") -> threading.Event:
            assert read_started.wait(5)
            session.close()
            return ping(payload)

        monkeypatch.setattr(session, "ping", ping_while_closing)
        with session:
            assert closed.wait(5)

        assert len(writes) == 1

    async def test_keepalive_ping_timeout(self):
        class MockNetworkStream(NetworkStream):
            def __init__(self) -> None:
                self.connection = wsproto.connection.Connection(
                    wsproto.connection.ConnectionType.SERVER
                )
                self._should_close = False

            def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
                while not self._should_close:
                    time.sleep(0.1)
                raise httpcore.ReadError()

            def write(self, buffer: bytes, timeout: float | None = None) -> None:
                pass

            def close(self) -> None:
                self._should_close = True

        stream = MockNetworkStream()
        with (
            pytest.raises(WebSocketNetworkError),
            WebSocketSession(
                stream,
                keepalive_ping_interval_seconds=0.1,
                keepalive_ping_timeout_seconds=0.1,
            ) as websocket_session,
        ):
            websocket_session.receive()

    async def test_async_keepalive_ping(self):
        class MockAsyncNetworkStream(AsyncNetworkStream):
            def __init__(self) -> None:
                self.connection = wsproto.connection.Connection(
                    wsproto.connection.ConnectionType.SERVER
                )
                self._should_close = False
                self.ping_received = 0
                self.ping_answered = 0
                (
                    self.send_events,
                    self.receive_events,
                ) = anyio.create_memory_object_stream[wsproto.events.Event]()

            async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
                while not self._should_close:
                    try:
                        event = self.receive_events.receive_nowait()
                        self.ping_answered += 1
                        return self.connection.send(event)
                    except anyio.WouldBlock:
                        await anyio.sleep(0.1)
                raise httpcore.ReadError()

            async def write(self, buffer: bytes, timeout: float | None = None) -> None:
                self.connection.receive_data(buffer)
                for event in self.connection.events():
                    if isinstance(event, wsproto.events.Ping):
                        self.ping_received += 1
                        await self.send_events.send(event.response())

            async def aclose(self) -> None:
                self._should_close = True

        stream = MockAsyncNetworkStream()
        async with AsyncWebSocketSession(
            stream,
            keepalive_ping_interval_seconds=0.1,
            keepalive_ping_timeout_seconds=0.1,
        ):
            await anyio.sleep(0.3)

        assert stream.ping_received >= 1
        assert stream.ping_answered >= 1

    async def test_async_keepalive_ping_timeout(self):
        class MockAsyncNetworkStream(AsyncNetworkStream):
            def __init__(self) -> None:
                self.connection = wsproto.connection.Connection(
                    wsproto.connection.ConnectionType.SERVER
                )
                self._should_close = False

            async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
                while not self._should_close:
                    await anyio.sleep(0.1)
                raise httpcore.ReadError()

            async def write(self, buffer: bytes, timeout: float | None = None) -> None:
                pass

            async def aclose(self) -> None:
                self._should_close = True

        stream = MockAsyncNetworkStream()
        with pytest.RaisesGroup(WebSocketNetworkError):
            async with AsyncWebSocketSession(
                stream,
                keepalive_ping_interval_seconds=0.1,
                keepalive_ping_timeout_seconds=0.1,
            ) as websocket_session:
                await websocket_session.receive()


@pytest.mark.anyio
async def test_ping_pong(server_factory: ServerFactoryFixture):
    async def websocket_endpoint(websocket: WebSocket):
        await websocket.accept()
        try:
            await websocket.receive_text()
        except StarletteWebSocketDisconnect:
            pass

    with server_factory(websocket_endpoint) as socket:
        with (
            httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
            connect_ws("http://socket/ws", client) as ws,
        ):
            ping_callback = ws.ping()
            result = ping_callback.wait()
            assert result is True

        async with (
            httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(uds=socket)
            ) as aclient,
            aconnect_ws("http://socket/ws", aclient) as aws,
        ):
            aping_callback = await aws.ping()
            await aping_callback.wait()
            assert aping_callback.is_set()


@pytest.mark.anyio
async def test_send_close(
    server_factory: ServerFactoryFixture, on_receive_message: MagicMock
):
    async def websocket_endpoint(websocket: WebSocket):
        await websocket.accept()
        try:
            await websocket.receive_text()
        except StarletteWebSocketDisconnect as e:
            print(e)
            on_receive_message(e.code, e.reason)

    with server_factory(websocket_endpoint) as socket:
        with (
            httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
            connect_ws("http://socket/ws", client) as ws,
        ):
            ws.close(code=1001, reason="CLOSE_REASON")

        async with (
            httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(uds=socket)
            ) as aclient,
            aconnect_ws("http://socket/ws", aclient) as aws,
        ):
            await aws.close(code=1001, reason="CLOSE_REASON")

    on_receive_message.assert_has_calls(
        [call(1001, "CLOSE_REASON"), call(1001, "CLOSE_REASON")]
    )


@pytest.mark.anyio
async def test_receive_close(server_factory: ServerFactoryFixture):
    async def websocket_endpoint(websocket: WebSocket):
        await websocket.accept()
        await websocket.close()

    with server_factory(websocket_endpoint) as socket:
        with (
            httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
            connect_ws("http://socket/ws", client) as ws,
            pytest.raises(WebSocketDisconnect),
        ):
            ws.receive()

        async with (
            httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(uds=socket)
            ) as aclient,
            aconnect_ws("http://socket/ws", aclient) as aws,
        ):
            with pytest.raises(WebSocketDisconnect):
                await aws.receive()


@pytest.mark.anyio
async def test_default_httpx_client():
    with (
        patch("httpx_ws._api.WebSocketClient") as mock_client,
        connect_ws("http://socket/ws"),
    ):
        pass
    mock_client.return_value.connect.assert_called_once()
    httpx_client = mock_client.call_args[1]["client"]
    assert isinstance(httpx_client, httpx.Client)
    assert httpx_client.is_closed

    with patch("httpx_ws._api.AsyncWebSocketClient") as mock_async_client:
        async with aconnect_ws("http://socket/ws"):
            pass
    mock_async_client.return_value.connect.assert_called_once()
    httpx_client = mock_async_client.call_args[1]["client"]
    assert isinstance(httpx_client, httpx.AsyncClient)
    assert httpx_client.is_closed


@pytest.mark.anyio
async def test_subprotocol_and_response():
    def handler(request):
        assert (
            request.headers["sec-websocket-protocol"]
            == "custom_protocol, unsupported_protocol"
        )

        return httpx.Response(
            101,
            headers={"sec-websocket-protocol": "custom_protocol"},
            extensions={"network_stream": MagicMock(spec=NetworkStream)},
        )

    def async_handler(request):
        assert (
            request.headers["sec-websocket-protocol"]
            == "custom_protocol, unsupported_protocol"
        )

        return httpx.Response(
            101,
            headers={"sec-websocket-protocol": "custom_protocol"},
            extensions={"network_stream": MagicMock(spec=AsyncNetworkStream)},
        )

    with (
        httpx.Client(
            base_url="http://localhost:8000", transport=httpx.MockTransport(handler)
        ) as client,
        connect_ws(
            "http://socket/ws",
            client,
            subprotocols=["custom_protocol", "unsupported_protocol"],
        ) as ws,
    ):
        assert isinstance(ws.response, httpx.Response)
        assert ws.subprotocol == "custom_protocol"
        assert ws.response.headers["sec-websocket-protocol"] == ws.subprotocol

    async with (
        httpx.AsyncClient(
            base_url="http://localhost:8000",
            transport=httpx.MockTransport(async_handler),
        ) as client,
        aconnect_ws(
            "http://socket/ws",
            client,
            subprotocols=["custom_protocol", "unsupported_protocol"],
        ) as aws,
    ):
        assert isinstance(aws.response, httpx.Response)
        assert aws.subprotocol == "custom_protocol"
        assert aws.response.headers["sec-websocket-protocol"] == aws.subprotocol


@pytest.mark.anyio
async def test_threads_wont_hang(server_factory: ServerFactoryFixture) -> None:
    """
    Check that all threads spawned in WebSocketSession are properly terminated during
    a series of messages exchange. This used to be the cause of a memory leak in the
    connect_ws client, see https://github.com/frankie567/httpx-ws/issues/76.
    """

    async def websocket_endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        for _ in range(50):
            await websocket.send_text("SERVER_MESSAGE")
            await websocket.receive_text()
        await websocket.close()

    with (
        server_factory(websocket_endpoint) as socket,
        httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
    ):
        initial_threads_count = threading.active_count()
        with connect_ws(
            "http://socket/ws", client, keepalive_ping_interval_seconds=None
        ) as ws:
            for _ in range(50):
                ws.receive()
                ws.send_text("CLIENT_MESSAGE")
            await anyio.sleep(0.1)  # Let the websocket endpoint finish its handling.
            threads_count = threading.active_count()
            assert initial_threads_count + 2 == threads_count
        await anyio.sleep(0.1)
        final_threads_count = threading.active_count()
        assert initial_threads_count == final_threads_count


def test_exit_with_full_queue():
    class ObservedQueue(queue.Queue):
        def put(self, item, *args, **kwargs):
            if self.full():
                queue_full.set()
            super().put(item, *args, **kwargs)

    queue_full = threading.Event()
    connection = wsproto.connection.Connection(wsproto.ConnectionType.SERVER)
    stream = MagicMock(spec=NetworkStream)
    stream.read.return_value = b"".join(
        connection.send(wsproto.events.TextMessage(str(index))) for index in range(2)
    )
    session = WebSocketSession(stream, keepalive_ping_interval_seconds=None)
    session._events = ObservedQueue(maxsize=1)

    def run_session():
        with session:
            assert queue_full.wait(5)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        exit_task = executor.submit(run_session)
        try:
            exit_task.result(timeout=10)
        except TimeoutError:
            session.receive(timeout=1)
            pytest.fail("Exiting with a full event queue blocked")

    if sys.version_info >= (3, 13):
        with pytest.raises(WebSocketDisconnect):
            session.receive(timeout=1)


@pytest.mark.anyio
async def test_concurrency_write(server_factory: ServerFactoryFixture) -> None:
    """
    Check that there is no error because of two tasks trying to write the stream at the
    same time. Typically, this is when a background ping tries to send a ping while the
    main task is sending a message.

    See: https://github.com/frankie567/httpx-ws/issues/29
    """

    async def websocket_endpoint(websocket: WebSocket):
        await websocket.accept()
        while True:
            message = await websocket.receive_text()
            await websocket.send_text(message)

    with server_factory(websocket_endpoint) as socket:
        # Added for completeness, but were not able to reproduce the issue with the sync client
        with (
            httpx.Client(transport=httpx.HTTPTransport(uds=socket)) as client,
            connect_ws("http://socket/ws", client) as ws,
            concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor,
        ):
            for _ in range(10):
                executor.submit(ws.send_text, "CLIENT_MESSAGE")

        async with (
            httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(uds=socket)
            ) as aclient,
            aconnect_ws("http://socket/ws", aclient) as aws,
            anyio.create_task_group() as tg,
        ):
            for _ in range(10):
                tg.start_soon(aws.send_text, "CLIENT_MESSAGE")


@pytest.mark.anyio
async def test_client() -> None:
    def handler(request):
        return httpx.Response(
            101, extensions={"network_stream": MagicMock(spec=NetworkStream)}
        )

    def async_handler(request):
        return httpx.Response(
            101, extensions={"network_stream": MagicMock(spec=AsyncNetworkStream)}
        )

    with httpx.Client(
        base_url="http://localhost:8000", transport=httpx.MockTransport(handler)
    ) as client:
        ws_client = WebSocketClient(client)
        with ws_client.connect("http://socket/ws") as ws:
            assert isinstance(ws.response, httpx.Response)

    async with httpx.AsyncClient(
        base_url="http://localhost:8000", transport=httpx.MockTransport(async_handler)
    ) as client:
        async_ws_client = AsyncWebSocketClient(client)
        async with async_ws_client.connect("http://socket/ws") as aws:
            assert isinstance(aws.response, httpx.Response)
