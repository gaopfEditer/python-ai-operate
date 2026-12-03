# coding=utf-8
"""CDP 发布焦点：默认不 activateTarget，导航优先后台 CDP。"""
from __future__ import annotations

import os
import unittest
from unittest import mock

from public.platforms import cdp_common


class _StubNav:
    navigations: list[tuple[str, str]] = []

    def navigate(self, target_id: str, url: str) -> None:
        self.__class__.navigations.append((target_id, url))

    def href(self, target_id: str) -> str:
        return ""


class _TinyDriver:
    current_window_handle = "abcd"
    window_handles = ["abcd"]

    def execute_cdp_cmd(self, cmd: str, params: dict):
        self.last_cdp = (cmd, params)
        if cmd == "Target.activateTarget":
            raise AssertionError("不应调用 Target.activateTarget")
        return {}


class TestActivateTabPolicy(unittest.TestCase):
    def test_no_activate_target_by_default(self):
        driver = _TinyDriver()
        driver.execute_cdp_cmd = mock.Mock(
            side_effect=lambda cmd, params: {"targetId": "x"} if cmd != "Target.activateTarget" else (_ for _ in ()).throw(RuntimeError("activate"))
        )
        with mock.patch.object(cdp_common, "_list_page_targets", return_value=[{"targetId": "abcd", "url": "https://x.com"}]):
            cdp_common._activate_driver_tab_for_input(driver)
        for call in driver.execute_cdp_cmd.call_args_list:
            self.assertNotEqual(call.args[0], "Target.activateTarget")

    def test_activate_target_when_env_enabled(self):
        driver = _TinyDriver()
        calls: list[str] = []
        driver.execute_cdp_cmd = lambda cmd, params: calls.append(cmd) or {}
        with mock.patch.dict(os.environ, {"CDP_ACTIVATE_TAB_FOR_INPUT": "1"}):
            with mock.patch.object(
                cdp_common, "_list_page_targets", return_value=[{"targetId": "abcd", "url": "https://x.com"}]
            ):
                cdp_common._activate_driver_tab_for_input(driver)
        self.assertIn("Target.activateTarget", calls)


class TestBackgroundNavigate(unittest.TestCase):
    def test_navigate_target_uses_bg_without_switch(self):
        _StubNav.navigations.clear()
        driver = _TinyDriver()
        driver.switch_to = mock.Mock()
        with mock.patch(
            "public.platforms.cdp_bg_nav.get_background_navigator",
            return_value=_StubNav(),
        ):
            ok = cdp_common._navigate_target_background(driver, "TID001", "https://www.bitget.com/zh-CN/insights")
        self.assertTrue(ok)
        self.assertEqual(_StubNav.navigations, [("TID001", "https://www.bitget.com/zh-CN/insights")])
        driver.switch_to.window.assert_not_called()


if __name__ == "__main__":
    unittest.main()