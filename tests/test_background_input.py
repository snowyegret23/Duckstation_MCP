from contextlib import ExitStack
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from duckstation_mcp import background_input as backend


class FakeX360:
    def __init__(self):
        self.reports = []
        self.fail_at = set()
        self.reset()

    def press_button(self, button):
        self.buttons.add(button)

    def release_button(self, button):
        self.buttons.discard(button)

    def left_trigger_float(self, value_float):
        self.triggers["left"] = value_float

    def right_trigger_float(self, value_float):
        self.triggers["right"] = value_float

    def left_joystick_float(self, x_value_float, y_value_float):
        self.sticks["left"] = (x_value_float, y_value_float)

    def right_joystick_float(self, x_value_float, y_value_float):
        self.sticks["right"] = (x_value_float, y_value_float)

    def reset(self):
        self.buttons = set()
        self.triggers = {"left": 0.0, "right": 0.0}
        self.sticks = {"left": (0.0, 0.0), "right": (0.0, 0.0)}

    def update(self):
        attempt = len(self.reports) + 1
        self.reports.append((set(self.buttons), dict(self.triggers), dict(self.sticks)))
        if attempt in self.fail_at:
            raise RuntimeError("VIGEM_ERROR_TARGET_NOT_PLUGGED_IN")


class BackgroundGamepadTests(TestCase):
    def setUp(self):
        patches = ExitStack()
        self.addCleanup(patches.close)
        self.device = backend.BackgroundGamepad()
        self.pad = FakeX360()
        self.factory = Mock(return_value=self.pad)
        enum = SimpleNamespace(**{attr: attr for attr in backend._BUTTON_ATTRIBUTES.values()})
        self.import_module = patches.enter_context(patch.object(backend.importlib, "import_module",
            return_value=SimpleNamespace(VX360Gamepad=self.factory, XUSB_BUTTON=enum)))
        patches.enter_context(patch.object(backend.sys, "platform", "win32"))
        patches.enter_context(patch.object(backend, "gamepad", self.device))
        patches.enter_context(patch.object(backend.time, "sleep"))
        self.addCleanup(self.device.close)

    def test_button_tap_preserves_held_button_and_analog_direction(self):
        self.device.set_buttons({"cross": True})
        self.device.press("circle", duration_ms=1)
        self.device.set_analog(-0.5, 0.75, "right")
        self.assertIn("XUSB_GAMEPAD_A", self.pad.reports[-1][0])
        self.assertNotIn("XUSB_GAMEPAD_B", self.pad.reports[-1][0])
        self.assertIn("XUSB_GAMEPAD_B", self.pad.reports[1][0])
        self.assertEqual(self.pad.reports[-1][2]["right"], (-0.5, 0.75))
        self.assertEqual(self.factory.call_count, 1)

    def test_close_neutralizes_device_and_snapshot(self):
        self.device.set_buttons({"cross": True})
        self.device.set_analog(1, -1)
        self.device.close()
        self.assertFalse(self.device.status()["connected"])
        self.assertFalse(any(self.device.status()["buttons"].values()))
        self.assertEqual(self.device.status()["sticks"]["left"], (0.0, 0.0))
        self.assertEqual(self.pad.reports[-1][0], set())

    def test_failed_release_invalidates_pad_and_next_call_reconnects(self):
        self.pad.fail_at.add(2)
        with self.assertRaisesRegex(backend.BackgroundInputError, "VIGEM_ERROR_TARGET_NOT_PLUGGED_IN"):
            self.device.press("cross", duration_ms=1)
        self.assertFalse(self.device.status()["connected"])
        self.assertFalse(any(self.device.status()["buttons"].values()))
        self.assertEqual(self.pad.reports[-1][0], set())
        self.assertIn("TARGET_NOT_PLUGGED_IN", self.device.status()["error"])
        self.factory.return_value = FakeX360()
        self.device.set_buttons({"circle": True})
        self.assertEqual(self.factory.call_count, 2)
        self.assertTrue(self.device.status()["buttons"]["circle"])
        self.assertIsNone(self.device.status()["error"])

    def test_import_time_driver_error_falls_back_and_is_visible(self):
        self.import_module.side_effect = RuntimeError("Error: VIGEM_ERROR_BUS_NOT_FOUND")
        selected, reason = backend.choose_backend("auto")
        self.assertEqual(selected, "keyboard")
        self.assertIn("VIGEM_ERROR_BUS_NOT_FOUND", reason)
        self.assertIn("VIGEM_ERROR_BUS_NOT_FOUND", self.device.status()["error"])
        with self.assertRaisesRegex(backend.BackgroundInputError, "VIGEM_ERROR_BUS_NOT_FOUND"):
            backend.choose_backend("xinput")
        self.factory.assert_not_called()

    def test_missing_optional_package_message(self):
        self.import_module.side_effect = ModuleNotFoundError("No module named 'vgamepad'", name="vgamepad")
        with self.assertRaisesRegex(backend.BackgroundInputError, r"install .*\[xinput\]"):
            self.device.ensure()

    def test_non_windows_does_not_import_linux_uinput_backend(self):
        with patch.object(backend.sys, "platform", "linux"):
            self.assertFalse(backend.xinput_module_available())
            self.assertEqual(backend.choose_backend("auto")[0], "keyboard")
            with self.assertRaisesRegex(backend.BackgroundInputError, "only supported on Windows"):
                backend.choose_backend("xinput")
        self.import_module.assert_not_called()

    def test_l2_and_r2_use_the_analog_trigger_channels(self):
        self.device.set_buttons({"l2": True, "r2": True, "l1": True})
        self.assertEqual(self.pad.reports[-1][1], {"left": 1.0, "right": 1.0})
        self.assertEqual(self.pad.reports[-1][0], {"XUSB_GAMEPAD_LEFT_SHOULDER"})
        self.device.reset()
        self.assertEqual(self.pad.reports[-1][1], {"left": 0.0, "right": 0.0})
