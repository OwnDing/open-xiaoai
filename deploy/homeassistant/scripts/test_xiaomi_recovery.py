import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

from xiaomi_recovery import reconcile


class RecoveryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        states = dict(a=False, b=False, c=True, d=None)
        self.fetch = AsyncMock(return_value={'a': {'online': True}})
        self.client = NS(
            _network=NS(network_status=True), _mips_cloud=NS(mips_state=True),
            _http=NS(get_devices_with_dids_async=self.fetch),
            _device_list_cache={k: dict(online=v) for k, v in states.items()},
            _device_list_cloud={k: dict(online=v) for k, v in states.items()})
        self.notify = Mock()
        self.retry = {}

    async def check(self, now=0):
        await reconcile(self.client, self.notify, now, self.retry)

    async def test_partial_result_and_backoff(self):
        await self.check()
        self.fetch.assert_awaited_once_with(dids=['a', 'b'])
        self.notify.assert_called_once_with('a')
        self.client._device_list_cache['a']['online'] = True
        await self.check(30)
        self.assertEqual(self.fetch.await_count, 1)
        self.fetch.return_value = {'b': {'online': False}}
        await self.check(60)
        self.assertEqual(self.retry['b'], (180, 120))
        self.notify.assert_called_once()

    async def test_disconnect_and_race(self):
        self.client._mips_cloud.mips_state = False
        await self.check()
        self.fetch.assert_not_awaited()
        self.client._mips_cloud.mips_state = True

        async def push(dids):
            self.client._device_list_cloud['a']['online'] = True
            return {'a': {'online': True}}
        self.fetch.side_effect = push
        await self.check()
        self.notify.assert_not_called()

    async def test_error_then_recovery(self):
        self.fetch.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            await self.check()
        self.notify.assert_not_called()
        self.fetch.side_effect = None
        await self.check(60)
        self.notify.assert_called_once_with('a')
