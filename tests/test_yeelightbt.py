"""Regression tests for issue #83: discovery must survive devices without a name."""
import asyncio
import unittest
from unittest import mock

from tests.helpers import FakeDevice, FakeScanner, load_yeelightbt

yb = load_yeelightbt()


class ModelFromNameTest(unittest.TestCase):
    def test_xmctd_is_bedside(self):
        self.assertEqual(yb.model_from_name("XMCTD_ab12"), yb.MODEL_BEDSIDE)

    def test_yeelight_ms_is_candela(self):
        self.assertEqual(yb.model_from_name("yeelight_ms_x"), yb.MODEL_CANDELA)

    def test_other_name_is_unknown(self):
        self.assertEqual(yb.model_from_name("Foo"), yb.MODEL_UNKNOWN)

    def test_empty_name_is_unknown(self):
        self.assertEqual(yb.model_from_name(""), yb.MODEL_UNKNOWN)

    def test_none_is_unknown(self):
        self.assertEqual(yb.model_from_name(None), yb.MODEL_UNKNOWN)


class DiscoverTest(unittest.IsolatedAsyncioTestCase):
    async def _discover(self, devices):
        return await yb.discover_yeelight_lamps(scanner=FakeScanner(devices))

    async def test_device_without_name_does_not_abort(self):
        self.assertEqual(await self._discover([FakeDevice(None)]), [])

    async def test_empty_name_is_ignored(self):
        self.assertEqual(await self._discover([FakeDevice("")]), [])

    async def test_xmctd_device_found(self):
        dev = FakeDevice("XMCTD_ab12", "11:11:11:11:11:11")
        result = await self._discover([dev])
        self.assertEqual(result, [{"ble_device": dev, "model": yb.MODEL_BEDSIDE}])

    async def test_yeelight_ms_device_found(self):
        dev = FakeDevice("yeelight_ms_x", "22:22:22:22:22:22")
        result = await self._discover([dev])
        self.assertEqual(result, [{"ble_device": dev, "model": yb.MODEL_CANDELA}])

    async def test_mixed_scan_returns_all_supported_lamps(self):
        a = FakeDevice("XMCTD_ab12", "11:11:11:11:11:11")
        b = FakeDevice("yeelight_ms_x", "22:22:22:22:22:22")
        c = FakeDevice("XMCTD_cd34", "33:33:33:33:33:33")
        devices = [FakeDevice(None), FakeDevice(""), a, b, FakeDevice("Foo"), c]
        result = await self._discover(devices)
        self.assertEqual([r["ble_device"] for r in result], [a, b, c])

    async def test_empty_scan_returns_empty_list(self):
        self.assertEqual(await self._discover([]), [])


class LampInitTest(unittest.TestCase):
    def test_lamp_with_unnamed_device_does_not_crash(self):
        lamp = yb.Lamp(FakeDevice(None))
        self.assertEqual(lamp._model, yb.MODEL_UNKNOWN)


class FakeClient:
    """Stand-in for a connected BleakClient; answers a pairing request.

    pair_answer: byte the lamp answers to a pairing request (0x02 = success,
    0x01 = "push the button", None = no answer).
    drop_on_getstate: lose the connection when the state is requested.
    """

    is_connected = True
    _backend = object()

    def __init__(self, lamp=None, pair_answer=0x02, drop_on_getstate=False):
        self.lamp = lamp
        self.pair_answer = pair_answer
        self.drop_on_getstate = drop_on_getstate
        self.writes = []

    async def start_notify(self, *args):
        pass

    async def disconnect(self):
        pass

    async def write_gatt_char(self, uuid, data):
        self.writes.append(bytes(data))
        if (
            self.lamp is not None
            and data[1] == yb.CMD_PAIR
            and self.pair_answer is not None
        ):
            answer = bytes([0, yb.RES_PAIR, self.pair_answer]) + bytes(15)
            self.lamp.notification_handler(0, answer)
        if self.drop_on_getstate and data[1] == yb.CMD_GETSTATE:
            self.is_connected = False
            self.lamp.diconnected_cb(self)


class ConnectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_connects_open_one_connection(self):
        lamp = yb.Lamp(FakeDevice("XMCTD_ab12"))
        real_sleep = asyncio.sleep
        calls = []

        async def fake_establish(*args, **kwargs):
            calls.append(1)
            for _ in range(3):
                await real_sleep(0)  # let the other caller run in between
            return FakeClient(lamp)

        async def fast_sleep(delay, *args):
            await real_sleep(0)

        with mock.patch.object(yb, "establish_connection", fake_establish), \
                mock.patch.object(yb.asyncio, "sleep", fast_sleep):
            await asyncio.gather(lamp.connect(), lamp.connect())
        self.assertEqual(len(calls), 1)
        self.assertTrue(lamp.available)

    async def test_pairing_without_answer_times_out(self):
        lamp = yb.Lamp(FakeDevice("XMCTD_ab12"))
        lamp._client = FakeClient(None)  # never answers
        lamp._conn = yb.Conn.UNPAIRED
        with mock.patch.object(yb, "PAIR_TIMEOUT", 0.05):
            await asyncio.wait_for(lamp.pair(), 2)
        self.assertFalse(lamp.available)

    async def test_connection_lost_during_setup_does_not_deadlock(self):
        lamp = yb.Lamp(FakeDevice("XMCTD_ab12"))
        real_sleep = asyncio.sleep

        async def fake_establish(*args, **kwargs):
            return FakeClient(lamp, drop_on_getstate=True)

        async def fast_sleep(delay, *args):
            await real_sleep(0)

        with mock.patch.object(yb, "establish_connection", fake_establish), \
                mock.patch.object(yb.asyncio, "sleep", fast_sleep):
            await asyncio.wait_for(lamp.connect(), 2)
            self.assertFalse(lamp.available)
            # the lock must be free again
            await asyncio.wait_for(lamp.connect(), 2)

    async def test_concurrent_callers_share_a_failed_attempt(self):
        lamp = yb.Lamp(FakeDevice("XMCTD_ab12"))
        real_sleep = asyncio.sleep
        calls = []

        async def fake_establish(*args, **kwargs):
            calls.append(1)
            return FakeClient(lamp, pair_answer=None)  # lamp never answers

        async def fast_sleep(delay, *args):
            await real_sleep(0)

        with mock.patch.object(yb, "establish_connection", fake_establish), \
                mock.patch.object(yb, "PAIR_TIMEOUT", 0.05), \
                mock.patch.object(yb.asyncio, "sleep", fast_sleep):
            await asyncio.wait_for(
                asyncio.gather(lamp.connect(), lamp.connect(), lamp.connect()), 2
            )
        self.assertEqual(len(calls), 1)

    async def test_connection_lost_while_pairing_ends_the_wait(self):
        lamp = yb.Lamp(FakeDevice("XMCTD_ab12"))
        real_sleep = asyncio.sleep
        client = FakeClient(lamp, pair_answer=None)

        async def fake_establish(*args, **kwargs):
            return client

        async def fast_sleep(delay, *args):
            await real_sleep(0)

        async def drop_soon():
            await real_sleep(0.05)
            client.is_connected = False
            lamp.diconnected_cb(client)

        with mock.patch.object(yb, "establish_connection", fake_establish), \
                mock.patch.object(yb.asyncio, "sleep", fast_sleep):
            # default PAIR_TIMEOUT (30 s) must not be needed
            await asyncio.wait_for(
                asyncio.gather(lamp.connect(), drop_soon()), 2
            )
        self.assertEqual(lamp._conn, yb.Conn.DISCONNECTED)

    async def test_disconnect_cancels_running_attempt(self):
        lamp = yb.Lamp(FakeDevice("XMCTD_ab12"))
        started = asyncio.Event()

        async def fake_establish(*args, **kwargs):
            started.set()
            await asyncio.sleep(60)  # stuck connecting

        with mock.patch.object(yb, "establish_connection", fake_establish):
            caller = asyncio.ensure_future(lamp.connect())
            await started.wait()
            await asyncio.wait_for(lamp.disconnect(), 2)
            self.assertTrue(lamp._connect_job.done())
            with self.assertRaises(asyncio.CancelledError):
                await caller

    async def test_candela_connection_lost_after_pairing_is_not_available(self):
        lamp = yb.Lamp(FakeDevice("yeelight_ms_x"))
        real_sleep = asyncio.sleep
        # a backend that looks like bleak's BlueZ backend
        bluez = type(
            "BleakClientBlueZDBus",
            (),
            {"__module__": "bleak.backends.bluezdbus.client"},
        )
        client = FakeClient(lamp, pair_answer=None)
        client._backend = bluez()

        async def fake_establish(*args, **kwargs):
            return client

        async def fast_sleep(delay, *args):
            if delay == 10:  # the long wait after the first pairing
                client.is_connected = False
                lamp.diconnected_cb(client)
            await real_sleep(0)

        with mock.patch.object(yb, "establish_connection", fake_establish), \
                mock.patch.object(yb.asyncio, "sleep", fast_sleep):
            await asyncio.wait_for(lamp.connect(), 2)
        self.assertFalse(lamp.available)
        self.assertEqual(lamp._conn, yb.Conn.DISCONNECTED)

    async def test_late_button_request_does_not_block_new_attempts(self):
        lamp = yb.Lamp(FakeDevice("XMCTD_ab12"))
        lamp._conn = yb.Conn.UNPAIRED
        # "push the button" arrives although nobody waits for pairing any more
        lamp.notification_handler(0, bytes([0, yb.RES_PAIR, 0x01]) + bytes(15))
        self.assertEqual(lamp._conn, yb.Conn.UNPAIRED)

    async def _connect_with_callback(self, callback):
        old = FakeDevice("XMCTD_ab12", "AA:AA:AA:AA:AA:AA")
        lamp = yb.Lamp(old, ble_device_callback=callback)
        real_sleep = asyncio.sleep
        seen = {}

        async def fake_establish(client_class, device, name, **kwargs):
            seen["device"] = device
            seen["callback"] = kwargs.get("ble_device_callback")
            return FakeClient(lamp)

        async def fast_sleep(delay, *args):
            await real_sleep(0)

        with mock.patch.object(yb, "establish_connection", fake_establish), \
                mock.patch.object(yb.asyncio, "sleep", fast_sleep):
            await asyncio.wait_for(lamp.connect(), 2)
        return old, seen

    async def test_connect_uses_the_newest_ble_device(self):
        new = FakeDevice("XMCTD_ab12", "AA:AA:AA:AA:AA:AA")  # e.g. another proxy
        old, seen = await self._connect_with_callback(lambda: new)
        self.assertIs(seen["device"], new)
        self.assertIsNot(seen["device"], old)

    async def test_retries_ask_for_the_newest_ble_device(self):
        newest = FakeDevice("XMCTD_ab12", "AA:AA:AA:AA:AA:AA")
        _, seen = await self._connect_with_callback(lambda: newest)
        # bleak-retry-connector calls this before every new attempt
        self.assertIs(seen["callback"](), newest)

    async def test_missing_ble_device_keeps_the_old_one(self):
        old, seen = await self._connect_with_callback(lambda: None)
        self.assertIs(seen["device"], old)
        self.assertIs(seen["callback"](), old)

    async def test_unanswered_button_request_allows_new_pairing(self):
        lamp = yb.Lamp(FakeDevice("XMCTD_ab12"))
        real_sleep = asyncio.sleep
        clients = [
            FakeClient(lamp, pair_answer=0x01),  # "push the button", then silence
            FakeClient(lamp, pair_answer=0x02),
        ]

        async def fake_establish(*args, **kwargs):
            return clients.pop(0)

        async def fast_sleep(delay, *args):
            await real_sleep(0)

        with mock.patch.object(yb, "establish_connection", fake_establish), \
                mock.patch.object(yb, "PAIR_TIMEOUT", 0.05), \
                mock.patch.object(yb.asyncio, "sleep", fast_sleep):
            await asyncio.wait_for(lamp.connect(), 2)
            self.assertFalse(lamp.available)
            self.assertEqual(lamp._conn, yb.Conn.UNPAIRED)
            await asyncio.wait_for(lamp.connect(), 2)
        self.assertTrue(lamp.available)


if __name__ == "__main__":
    unittest.main()
