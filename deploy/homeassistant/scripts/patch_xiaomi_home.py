"""Local fixes for the Xiaomi Home integration (applied after install/upgrade).

    docker exec homeassistant python3 /opt/xiaoqi-scripts/patch_xiaomi_home.py
    docker restart homeassistant

1. miot_client.set_prop_async: when the cloud reports a device offline it did
   `create_task(await refresh(...))`, awaiting the coroutine and handing its
   `None` result to create_task. On Python 3.14 that raises TypeError, so HA
   answered 500 instead of the integration's "device offline" error.

2. Reconcile missed online events while connected. Fail closed on source drift.
"""

from pathlib import Path

CLIENT = Path("/config/custom_components/xiaomi_home/miot/miot_client.py")

FIXES = [
    (
        CLIENT,
        "self._main_loop.create_task(\n"
        "                        await self.__refresh_cloud_device_with_dids_async(",
        "self._main_loop.create_task(\n"
        "                        self.__refresh_cloud_device_with_dids_async(",
    ),
]


START = "        _LOGGER.info('init_async, %s, %s', self._uid, self._cloud_server)"
STOP = "    async def deinit_async(self) -> None:\n"
FIXES.extend([
    (CLIENT, START, """        from .xiaomi_recovery import monitor
        self._xiaoqi_monitor = self._main_loop.create_task(monitor(
            self, lambda did: self.__on_cloud_device_state_changed(
                did, MIoTDeviceState.ONLINE, None)))
""" + START),
    (CLIENT, STOP, STOP + """        task = getattr(self, '_xiaoqi_monitor', None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self._xiaoqi_monitor = None
"""),
])


def main():
    source = CLIENT.read_text(encoding="utf-8")
    for _, old, new in FIXES:
        if new in source:
            continue
        if old not in source or (old in (START, STOP) and source.count(old) != 1):
            raise RuntimeError("Unexpected miot_client.py, review upstream changes")
        source = source.replace(old, new)
    helper = Path(__file__).with_name("xiaomi_recovery.py")
    for path, data in [(CLIENT.with_name(helper.name), helper.read_bytes()),
                       (CLIENT, source.encode())]:
        compile(data, str(path), 'exec')
        if not path.exists() or path.read_bytes() != data:
            temp = path.with_suffix('.py.tmp')
            temp.write_bytes(data)
            temp.replace(path)
            print(f"patched {path.name}")


if __name__ == "__main__":
    main()
