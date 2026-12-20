"""Read-only reconciliation for missed Xiaomi Home online notifications."""
import asyncio
import logging

_LOGGER = logging.getLogger(__name__)


async def reconcile(client, notify, now, retries):
    def offline(did):
        return (did in client._device_list_cache
                and client._device_list_cache[did].get('online') is False
                and client._device_list_cloud.get(did, {}).get('online') is False)

    for did in list(retries):
        if not offline(did):
            del retries[did]
    if not client._network.network_status or not client._mips_cloud.mips_state:
        return
    due = [did for did in client._device_list_cache
           if offline(did) and retries.get(did, (0, 0))[0] <= now]
    if not due:
        return
    for did in due:
        delay = min(600, retries.get(did, (0, 30))[1] * 2)
        retries[did] = (now + delay, delay)
    devices = await asyncio.wait_for(
        client._http.get_devices_with_dids_async(dids=due), timeout=20)
    if devices is None:
        raise RuntimeError('empty Xiaomi response')
    for did in due:
        if not client._network.network_status or not client._mips_cloud.mips_state:
            return
        if offline(did) and devices.get(did, {}).get('online') is True:
            notify(did)
            retries.pop(did, None)
            _LOGGER.warning('Recovered missed Xiaomi online state for %s', did)


async def monitor(client, notify):
    retries = {}
    _LOGGER.info('Started Xiaomi offline reconciliation')
    while True:
        await asyncio.sleep(30)
        try:
            await reconcile(client, notify, client._main_loop.time(), retries)
        except Exception as exc:
            _LOGGER.warning('Xiaomi offline check failed: %s', type(exc).__name__)
