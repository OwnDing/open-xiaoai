"""Loopback only. Run in a clean test environment with LOG_LEVEL=WARNING."""

import asyncio
import json
import resource
from time import perf_counter

import opuslib_next
from test_gateway import TestProtocolE2E


async def bench(label, delay):
    test = TestProtocolE2E()
    await test.asyncSetUp()
    try:

        async def identify(*args):
            await asyncio.sleep(delay)

        test.app.voiceprint.enabled = delay is not None
        test.app.voiceprint.identify = identify
        ws, _ = await test._connect("02:76:74:00:00:01")
        enc = opuslib_next.Encoder(16000, 1, opuslib_next.APPLICATION_VOIP)
        frame = enc.encode(bytes(1920), 960)
        first, stop = [], []
        async with ws:
            for _ in range(31):
                await ws.send('{"type":"listen","state":"start"}')
                await ws.send(frame)
                start = perf_counter()
                await ws.send('{"type":"listen","state":"stop"}')
                packet = None
                while True:
                    data = await asyncio.wait_for(ws.recv(), 2)
                    if isinstance(data, bytes):
                        if packet is None:
                            packet = perf_counter()
                            first.append((packet - start) * 1000)
                            await ws.send('{"type":"abort"}')
                    elif json.loads(data).get("state") == "stop":
                        stop.append((perf_counter() - packet) * 1000)
                        break

        def stats(values):
            samples = sorted(values[1:])
            return [round(samples[i], 2) for i in (14, 28)]

        print(
            label,
            "first_ms",
            stats(first),
            "abort_ms",
            stats(stop),
            "maxrss",
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        )
    finally:
        await test.asyncTearDown()


if __name__ == "__main__":
    for mode, delay in (("off", None), ("quick", 0), ("slow", 0.1)):
        asyncio.run(bench(mode, delay))
