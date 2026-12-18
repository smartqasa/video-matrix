"""C88CS transport, status validation and HA source selection."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from custom_components.video_matrix.const import DOMAIN
from custom_components.video_matrix.drivers.base import (
    MatrixCommandError,
    MatrixConnectionError,
    MatrixProtocolError,
)
from custom_components.video_matrix.drivers.blustream import BlustreamDriver, parse_status

CAPTURE = (Path(__file__).parent / "fixtures/c88cs_outsta.txt").read_bytes().splitlines()
BANNER = CAPTURE[0] + b"\r\n"
BODY = b"\r\n".join(CAPTURE[2:-1]) + b"\r\n"
STATUS = b"\r\n".join(CAPTURE[1:]) + b"\r\n"


def test_snapshot_and_power():
    snapshot = parse_status(BODY)
    assert snapshot.routes == (1, 2, 3, 4, 1, 1, 1, 1)
    assert snapshot.powered_on
    assert snapshot.output_names[-1] == "Output 8"
    assert snapshot.input_names[0] == "Input 1"
    assert not parse_status(BODY.replace(b"\nON ", b"\nOFF ")).powered_on
    rows = BODY.splitlines()
    rows[-2], rows[-3] = rows[-3], rows[-2]
    assert parse_status(b"\n".join(rows)) == snapshot


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b"C88CS", b"C66CS"),
        (b"\nON ", b"\n?? "),
        (b"FromIn", b"OutputEn"),
        (b"08         01", b"07         01"),
        (b"08         01", b"09         01"),
        (b"08         01", b"08         09"),
        (b"08         01", b"08         00"),
        (b"08         01", b"08         XX"),
        (CAPTURE[-3], b""),
        (CAPTURE[-3], b"08 01"),
        (b"HDMIcon", b"\xff"),
    ],
)
def test_reject_bad_status(old, new):
    with pytest.raises(MatrixProtocolError):
        parse_status(BODY.replace(old, new))


@pytest.mark.parametrize(
    ("output", "source"), [(0, 1), (9, 1), (1, 0), (1, 9), (True, 1), (1, 2.0)]
)
async def test_no_broadcast_or_invalid_routes(output, source):
    with pytest.raises(MatrixCommandError):
        await BlustreamDriver(None, "matrix.test").async_select_source(output, source)


@pytest.mark.usefixtures("socket_enabled")
async def test_configure_switch_external_change_and_recovery(hass):
    commands = []
    status = STATUS

    async def handle(reader, writer):
        nonlocal status
        try:
            writer.write(BANNER)
            command = await reader.readuntil(b"\r")
            commands.append(command)
            if command == b"OUT08FR02\r":
                status = STATUS.replace(b"08         01", b"08         02")
                writer.write(b"[SUCCESS]Set output 08 connect from input 02.\r\n")
            elif command == b"OUTSTA\r":
                # Force segmentation inside the closing separator.
                writer.write(status[:-15])
                await asyncio.sleep(0.001)
                writer.write(status[-15:])
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(handle, "127.0.0.1", 0) as server:
        host, port = server.sockets[0].getsockname()
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        flow = hass.config_entries.flow.async_configure
        form = await flow(result["flow_id"], {"driver": "blustream"})
        defaults = form["data_schema"]({"host": host})
        assert defaults["model"] == "C88CS"
        assert defaults["port"] == 23
        result = await flow(form["flow_id"], {**defaults, "port": port})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        entry = result["result"]
        entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        assert len(entities) == 8
        entity = next(e.entity_id for e in entities if e.unique_id.endswith("_output_8"))
        assert hass.states.get(entity).attributes["source"] == "Input 1"
        assert commands == [b"OUTSTA\r"] * 2
        await hass.services.async_call(
            "media_player",
            "select_source",
            {"entity_id": entity, "source": "Input 2"},
            blocking=True,
        )
        assert commands[2:] == [b"OUT08FR02\r", b"OUTSTA\r"]
        assert hass.states.get(entity).attributes["source"] == "Input 2"
        status = STATUS[:-20]
        await entry.runtime_data.async_refresh()
        assert all(hass.states.get(e.entity_id).state == "unavailable" for e in entities)
        status = STATUS
        await entry.runtime_data.async_refresh()
        assert hass.states.get(entity).attributes["source"] == "Input 1"
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.usefixtures("socket_enabled")
@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (b"Wrong device\r\n", MatrixProtocolError),
        (BANNER + b"Error\r\n", MatrixProtocolError),
        (BANNER + STATUS[:66] + b"x" * 9000, MatrixProtocolError),
        (BANNER + STATUS[:400], MatrixConnectionError),
    ],
)
async def test_malformed_frame(reply, error):
    async def handle(reader, writer):
        writer.write(reply)
        if reply.startswith(BANNER):
            await reader.readuntil(b"\r")
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_server(handle, "127.0.0.1", 0) as server:
        driver = BlustreamDriver(None, *server.sockets[0].getsockname())
        with pytest.raises(error):
            await driver.async_get_routes()


@pytest.mark.usefixtures("socket_enabled")
@pytest.mark.parametrize("cancel", [False, True])
async def test_stalled_read_closes_socket(cancel):
    ready = asyncio.Event()
    closed = asyncio.Event()

    async def handle(reader, writer):
        writer.write(BANNER)
        await reader.readuntil(b"\r")
        ready.set()
        await reader.read()
        writer.close()
        await writer.wait_closed()
        closed.set()

    async with await asyncio.start_server(handle, "127.0.0.1", 0) as server:
        driver = BlustreamDriver(
            None, *server.sockets[0].getsockname(), timeout=1 if cancel else 0.1
        )
        task = asyncio.create_task(driver.async_get_routes())
        await asyncio.wait_for(ready.wait(), timeout=2)
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else MatrixConnectionError):
            await task
        await asyncio.wait_for(closed.wait(), timeout=2)


def test_wrong_model():
    with pytest.raises(MatrixProtocolError):
        BlustreamDriver(None, "matrix.test", model="C66CS")


@pytest.mark.parametrize(
    "reply",
    [
        b"[ERROR]Invalid command.\r\n",
        b"[SUCCESS]Set output 08 connect from input 01.\r\n",
    ],
)
async def test_failed_or_mismatched_acknowledgement(reply):
    device = BlustreamDriver(None, "matrix.test")
    device._request = AsyncMock(return_value=reply)
    with pytest.raises(MatrixCommandError):
        await device.async_select_source(8, 2)
    device._request.assert_awaited_once_with(b"OUT08FR02")
