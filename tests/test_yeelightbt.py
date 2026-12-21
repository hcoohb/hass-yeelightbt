"""Regression tests for issue #83: discovery must survive devices without a name."""
import unittest

from tests.helpers import FakeDevice, FakeScanner, load_yeelightbt

yb = load_yeelightbt()


class ModelFromNameTest(unittest.TestCase):
    def test_xmctd_is_bedside(self):
        self.assertEqual(yb.model_from_name("XMCTD_ab12"), yb.MODEL_BEDSIDE)

    def test_yeelight_ms_is_candela(self):
        self.assertEqual(yb.model_from_name("yeelight_ms_x"), yb.MODEL_CANDELA)

    def test_yl_candela_is_candela(self):
        self.assertEqual(yb.model_from_name("yl_candela"), yb.MODEL_CANDELA)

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


if __name__ == "__main__":
    unittest.main()
