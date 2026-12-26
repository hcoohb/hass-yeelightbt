"""Tests of the connection handling of Lamp, with a fake BLE client."""
import asyncio
import struct
import unittest

from tests.helpers import FakeDevice, load_yeelightbt

yb = load_yeelightbt()

PAIR = bytes(struct.pack("BBB15x", yb.COMMAND_STX, yb.CMD_PAIR, yb.CMD_PAIR_ON))
POWER_ON = bytes(struct.pack("BBB15x", yb.COMMAND_STX, yb.CMD_POWER, yb.CMD_POWER_ON))
GET_STATE = bytes(
    struct.pack("BBB15x", yb.COMMAND_STX, yb.CMD_GETSTATE, yb.CMD_GETSTATE_SEC)
)


class BleakClientBlueZDBus:
    """Stands for the BlueZ backend: Lamp recognises it by its class name."""


BleakClientBlueZDBus.__module__ = "bleak.backends.bluezdbus.client"


class FakeClient:
    """A connected BLE client that records what is written to it."""

    def __init__(self, disconnected_callback, bluez=True):
        self.is_connected = True
        self.writes = []
        # True: the link is dead but nobody was told yet, so writes fail
        self.zombie = False
        self.notify_handler = None
        self.on_write = None
        self._disconnected_callback = disconnected_callback
        self._backend = BleakClientBlueZDBus() if bluez else object()

    async def write_gatt_char(self, uuid, data):
        if not self.is_connected or self.zombie:
            raise yb.BleakError("[org.bluez.Error.Failed] Not connected")
        self.writes.append(bytes(data))
        if self.on_write:
            self.on_write(self, bytes(data))

    async def start_notify(self, uuid, handler):
        self.notify_handler = handler

    async def disconnect(self):
        self.drop()

    def drop(self):
        """Lose the connection, the way bleak reports it."""
        if self.is_connected:
            self.is_connected = False
            self._disconnected_callback(self)


class LampTestCase(unittest.IsolatedAsyncioTestCase):
    NAME = "yeelight_ms"
    BLUEZ = True

    def setUp(self):
        self.clients = []
        self.fail_connects = 0
        self.on_connect = None
        self._saved = {
            name: getattr(yb, name)
            for name in (
                "establish_connection",
                "UNAVAILABLE_GRACE",
                "RECONNECT_DELAYS",
                "PAIR_TIMEOUT",
                "CANDELA_FIRST_PAIR_WAIT",
                "CANDELA_PAIR_WAIT",
            )
        }
        yb.establish_connection = self._establish_connection
        yb.UNAVAILABLE_GRACE = 0.3
        yb.RECONNECT_DELAYS = (0.01, 0.05)
        yb.PAIR_TIMEOUT = 0.1
        yb.CANDELA_FIRST_PAIR_WAIT = 0.05
        yb.CANDELA_PAIR_WAIT = 0.01
        self.lamp = yb.Lamp(FakeDevice(self.NAME))
        self.availability = []
        self.lamp.add_callback_on_state_changed(
            lambda: self.availability.append(self.lamp.available)
        )

    async def asyncTearDown(self):
        await self.lamp.disconnect()
        for name, value in self._saved.items():
            setattr(yb, name, value)

    async def _establish_connection(self, client_class, device, name, **kwargs):
        if self.fail_connects:
            self.fail_connects -= 1
            self.clients.append(None)
            raise yb.BleakError("Device not found")
        client = FakeClient(kwargs["disconnected_callback"], bluez=self.BLUEZ)
        self.clients.append(client)
        if self.on_connect:
            self.on_connect(client)
        return client

    @property
    def client(self):
        return self.clients[-1]

    async def wait_until(self, condition, timeout=2.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while not condition():
            if asyncio.get_running_loop().time() > deadline:
                self.fail("condition not reached in time")
            await asyncio.sleep(0.005)


class CandelaTest(LampTestCase):
    async def test_connect_pairs_and_becomes_available(self):
        await self.lamp.connect()
        self.assertTrue(self.lamp.available)
        self.assertEqual(self.client.writes, [PAIR])
        self.assertEqual(self.availability, [True])

    async def test_poll_does_not_write_to_the_lamp(self):
        await self.lamp.connect()
        for _ in range(3):
            await self.lamp.get_state()
        self.assertEqual(self.client.writes, [PAIR])
        self.assertEqual(len(self.clients), 1)

    async def test_poll_connects_a_disconnected_lamp(self):
        await self.lamp.get_state()
        await self.wait_until(lambda: self.lamp.available)
        self.assertEqual(len(self.clients), 1)

    async def test_long_pairing_wait_only_on_first_connection(self):
        yb.CANDELA_FIRST_PAIR_WAIT = 0.2
        loop = asyncio.get_running_loop()
        start = loop.time()
        await self.lamp.connect()
        self.assertGreaterEqual(loop.time() - start, 0.2)
        self.client.drop()
        start = loop.time()
        await self.wait_until(lambda: len(self.clients) == 2 and self.lamp.available)
        self.assertLess(loop.time() - start, 0.15)

    async def test_overlapping_calls_use_one_connection(self):
        results = await asyncio.gather(
            self.lamp.turn_on(),
            self.lamp.set_brightness(50),
            self.lamp.get_state(),
            self.lamp.connect(),
        )
        self.assertEqual(results[:2], [True, True])
        self.assertEqual(len(self.clients), 1)
        self.assertEqual(self.client.writes[0], PAIR)
        self.assertEqual(len(self.client.writes), 3)

    async def test_command_is_sent_again_on_a_new_connection(self):
        await self.lamp.connect()
        first = self.client
        first.zombie = True
        self.assertTrue(await self.lamp.turn_on())
        self.assertEqual(len(self.clients), 2)
        self.assertFalse(first.is_connected)
        self.assertEqual(self.client.writes, [PAIR, POWER_ON])
        self.assertTrue(self.lamp.available)
        # the short loss was not reported to Home Assistant
        self.assertNotIn(False, self.availability)

    async def test_command_fails_if_the_lamp_cannot_be_reached(self):
        await self.lamp.connect()
        self.client.zombie = True
        self.fail_connects = 1000
        self.assertFalse(await self.lamp.turn_on())
        self.assertFalse(self.lamp.available)
        self.assertFalse(self.lamp.is_on)
        self.assertEqual(self.availability, [True, False])

    async def test_short_drop_is_not_reported(self):
        await self.lamp.connect()
        self.client.drop()
        await self.wait_until(lambda: len(self.clients) == 2 and self.lamp.available)
        await asyncio.sleep(yb.UNAVAILABLE_GRACE + 0.1)
        self.assertEqual(self.client.writes, [PAIR])
        self.assertNotIn(False, self.availability)

    async def test_long_drop_is_reported_and_recovers(self):
        await self.lamp.connect()
        self.fail_connects = 1000
        self.client.drop()
        await self.wait_until(lambda: not self.lamp.available)
        self.assertEqual(self.availability, [True, False])
        self.fail_connects = 0
        await self.wait_until(lambda: self.lamp.available)
        self.assertEqual(self.availability, [True, False, True])

    async def test_connection_lost_while_pairing_is_not_available(self):
        self.on_connect = lambda client: asyncio.get_running_loop().call_later(
            0.02, client.drop
        )
        await self.lamp.connect()
        self.assertFalse(self.lamp.available)
        self.assertEqual(self.availability, [])

    async def test_callback_of_a_replaced_client_is_ignored(self):
        await self.lamp.connect()
        first = self.client
        first.zombie = True
        await self.lamp.turn_on()
        first._disconnected_callback(first)
        self.assertTrue(self.lamp.available)
        self.assertEqual(len(self.clients), 2)
        await asyncio.sleep(0.1)
        self.assertEqual(len(self.clients), 2)

    async def test_state_survives_a_reconnection(self):
        await self.lamp.turn_on()
        await self.lamp.set_brightness(40)
        self.client.drop()
        await self.wait_until(lambda: len(self.clients) == 2 and self.lamp.available)
        self.assertTrue(self.lamp.is_on)
        self.assertEqual(self.lamp.brightness, 40)

    async def test_disconnect_stops_reconnecting(self):
        await self.lamp.connect()
        await self.lamp.disconnect()
        self.assertFalse(self.lamp.available)
        self.assertEqual(self.availability, [True, False])
        await asyncio.sleep(0.2)
        await self.lamp.get_state()
        await asyncio.sleep(0.2)
        self.assertEqual(len(self.clients), 1)

    async def test_disconnect_during_reconnection(self):
        await self.lamp.connect()
        self.fail_connects = 1000
        self.client.drop()
        await asyncio.sleep(0.05)
        await self.lamp.disconnect()
        attempts = len(self.clients)
        await asyncio.sleep(0.2)
        self.assertEqual(len(self.clients), attempts)
        self.assertFalse(self.lamp.available)

    async def test_current_ble_device_is_used(self):
        newer = FakeDevice(self.NAME)
        seen = []

        async def establish(client_class, device, name, **kwargs):
            seen.append((device, kwargs["ble_device_callback"]()))
            return FakeClient(kwargs["disconnected_callback"])

        yb.establish_connection = establish
        lamp = yb.Lamp(FakeDevice(self.NAME), lambda: newer)
        await lamp.connect()
        self.assertEqual(seen, [(newer, newer)])
        await lamp.disconnect()


class BedsideTest(LampTestCase):
    NAME = "XMCTD_1234"

    @staticmethod
    def _notify(client, payload):
        asyncio.get_running_loop().call_soon(client.notify_handler, 33, payload)

    def _answering(self, pair_result):
        """A lamp that answers the pairing request and reports its state."""

        def on_write(client, data):
            if data == PAIR and pair_result is not None:
                self._notify(
                    client,
                    bytearray(
                        struct.pack("BBB15x", yb.COMMAND_STX, yb.RES_PAIR, pair_result)
                    ),
                )
            if data == GET_STATE:
                self._notify(
                    client,
                    bytearray(
                        struct.pack(
                            ">BBBBBBBBBhx6x",
                            yb.COMMAND_STX,
                            yb.RES_GETSTATE,
                            yb.CMD_POWER_ON,
                            yb.Lamp.MODE_WHITE,
                            0,
                            0,
                            0,
                            0,
                            80,
                            4000,
                        )
                    ),
                )

        def on_connect(client):
            client.on_write = on_write

        return on_connect

    async def test_pairs_and_reads_state(self):
        self.on_connect = self._answering(0x02)
        await self.lamp.connect()
        self.assertTrue(self.lamp.available)
        self.assertTrue(self.lamp.has_state_feedback)
        self.assertTrue(self.lamp.is_on)
        self.assertEqual(self.lamp.brightness, 80)
        self.assertEqual(self.lamp.temperature, 4000)
        self.assertEqual(self.client.writes[:2], [PAIR, GET_STATE])

    async def test_poll_asks_for_the_state(self):
        self.on_connect = self._answering(0x04)
        await self.lamp.connect()
        writes = len(self.client.writes)
        await self.lamp.get_state()
        self.assertEqual(self.client.writes[writes:], [GET_STATE])

    async def test_no_pairing_answer_does_not_block_for_ever(self):
        self.on_connect = self._answering(None)
        await asyncio.wait_for(self.lamp.connect(), 2)
        self.assertFalse(self.lamp.available)
        self.assertFalse(self.client.is_connected)

    async def test_refused_pairing_is_not_available(self):
        self.on_connect = self._answering(0x03)
        await self.lamp.connect()
        self.assertFalse(self.lamp.available)
        self.assertFalse(self.client.is_connected)


if __name__ == "__main__":
    unittest.main()
