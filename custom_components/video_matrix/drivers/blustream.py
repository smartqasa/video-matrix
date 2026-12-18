"""Blustream C88CS ASCII control over the matrix's Telnet port."""

import asyncio

from aiohttp import ClientSession

from .base import (
    MatrixCommandError,
    MatrixConnectionError,
    MatrixIdentity,
    MatrixProtocolError,
    RoutingSnapshot,
)

C88CS = MatrixIdentity("Blustream", "C88CS", 8, 8)
DEFAULT_PORT = 23
_BANNER = b"Please Input Your Command :"
_BORDER = b"=" * 64 + b"\r\n"
_MAX_FRAME = 8192


def parse_status(body: bytes) -> RoutingSnapshot:
    """Validate the table between the two OUTSTA separators."""
    try:
        rows = [line.split() for line in body.decode("ascii").splitlines() if line.strip()]
    except UnicodeDecodeError as err:
        raise MatrixProtocolError("Expected ASCII output status") from err
    if not rows or rows[0][:2] != [C88CS.model, "8x8"]:
        raise MatrixProtocolError("Expected a Blustream C88CS 8x8 matrix")

    # Power refers to the chassis. HDMIcon and OutputEn do not describe routing.
    if (
        len(rows) != 5 + C88CS.output_count
        or rows[1][:2] != ["FW", "Version:"]
        or rows[2][0] != "Power"
        or rows[3][0] not in ("ON", "OFF")
        or rows[4][:2] != ["Output", "FromIn"]
    ):
        raise MatrixProtocolError("Incomplete or unsupported C88CS status table")

    routes = {}
    for row in rows[5:]:
        if len(row) != len(rows[4]) or any(
            len(field) != 2 or not field.isdecimal() for field in row[:2]
        ):
            raise MatrixProtocolError("Invalid C88CS output row")
        output, source = map(int, row[:2])
        if not 1 <= output <= C88CS.output_count or output in routes:
            raise MatrixProtocolError("Unexpected or duplicate C88CS output")
        if not 1 <= source <= C88CS.input_count:
            raise MatrixProtocolError("Invalid C88CS input")
        routes[output] = source

    outputs = range(1, C88CS.output_count + 1)
    return RoutingSnapshot(
        routes=tuple(routes[i] for i in outputs),
        input_names=tuple(f"Input {i}" for i in range(1, C88CS.input_count + 1)),
        output_names=tuple(f"Output {i}" for i in outputs),
        powered_on=rows[3][0] == "ON",
    )


class BlustreamDriver:
    """Use one short-lived connection per request to isolate stale replies."""

    identity = C88CS

    def __init__(
        self,
        session: ClientSession,
        host: str,
        port: int = DEFAULT_PORT,
        model: str = C88CS.model,
        *,
        timeout: float = 5,
    ) -> None:
        if model != self.identity.model:
            raise MatrixProtocolError("Unsupported Blustream model")
        self._host = host
        self._port = port
        self._timeout = timeout
        self._lock = asyncio.Lock()

    async def _request(self, command: bytes) -> bytes:
        async with self._lock:
            try:
                async with asyncio.timeout(self._timeout):
                    reader, writer = await asyncio.open_connection(
                        self._host, self._port, limit=_MAX_FRAME
                    )
                    try:
                        if (await reader.readuntil(b"\n")).strip() != _BANNER:
                            raise MatrixProtocolError("Unexpected Blustream greeting")
                        writer.write(command + b"\r")
                        await writer.drain()
                        if command == b"OUTSTA":
                            if await reader.readuntil(b"\n") != _BORDER:
                                raise MatrixProtocolError("Missing C88CS status header")
                            return (await reader.readuntil(_BORDER))[: -len(_BORDER)]
                        # A switch reply is not proof of the route. The coordinator
                        # confirms it with a fresh, complete OUTSTA read.
                        return await reader.readuntil(b"\n")
                    finally:
                        writer.close()
                        await writer.wait_closed()
            except asyncio.LimitOverrunError as err:
                raise MatrixProtocolError("C88CS response exceeds the size limit") from err
            except (OSError, asyncio.IncompleteReadError) as err:
                raise MatrixConnectionError("Could not complete C88CS request") from err

    async def async_get_routes(self) -> RoutingSnapshot:
        return parse_status(await self._request(b"OUTSTA"))

    async def async_select_source(self, output: int, source: int) -> None:
        # Output 00 is a broadcast on Blustream equipment.
        if type(output) is not int or not 1 <= output <= self.identity.output_count:
            raise MatrixCommandError("Output is outside the model's zone range")
        if type(source) is not int or not 1 <= source <= self.identity.input_count:
            raise MatrixCommandError("Source is outside the model's input range")
        reply = await self._request(f"OUT{output:02d}FR{source:02d}".encode("ascii"))
        expected = f"[SUCCESS]Set output {output:02d} connect from input {source:02d}."
        if reply.strip() != expected.encode("ascii"):
            raise MatrixCommandError("Unexpected C88CS switch acknowledgement")

    async def async_close(self) -> None:
        """Requests close their own sockets, including on cancellation."""
