"""Helpers to test yeelightbt.py without Home Assistant, bleak or hardware."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest import mock

MODULE_PATH = (
    Path(__file__).resolve().parent.parent
    / "custom_components"
    / "yeelight_bt"
    / "yeelightbt.py"
)

_STUBBED = (
    "bleak",
    "bleak.backends",
    "bleak.backends.client",
    "bleak.backends.device",
    "bleak.exc",
    "bleak_retry_connector",
)


def load_yeelightbt():
    """Load yeelightbt.py directly, with bleak stubbed out if not installed.

    Importing the package would run __init__.py, which needs Home Assistant.
    """
    for name in _STUBBED:
        if name not in sys.modules:
            try:
                __import__(name)
            except ImportError:
                sys.modules[name] = mock.MagicMock()
    if isinstance(sys.modules["bleak"], mock.MagicMock):
        # `except BleakError` needs a real exception class
        sys.modules["bleak"].BleakError = type("BleakError", (Exception,), {})
    spec = importlib.util.spec_from_file_location("yeelightbt_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeDevice:
    """Minimal stand-in for a bleak BLEDevice."""

    def __init__(self, name, address="AA:BB:CC:DD:EE:FF"):
        self.name = name
        self.address = address
        self.details = {}


class FakeScanner:
    """Scanner whose discover() returns a fixed list of devices."""

    def __init__(self, devices):
        self._devices = devices

    async def discover(self):
        return self._devices
