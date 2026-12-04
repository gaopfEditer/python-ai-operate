# coding=utf-8
"""CDP 发布导航：句柄大小写、切页失败时不误跳当前页、新建页签兜底。"""
from __future__ import annotations

import unittest
from unittest import mock

from public.platforms import cdp_common
from public.platforms.binance_square_publisher import BinanceSquarePublisher


class _SwitchTo:
    def __init__(self, driver: "_FakeDriver") -> None:
        self._driver = driver

    def window(self, handle: str) -> None:
        if handle not in self._driver.window_handles:
            raise RuntimeError(f"no such handle: {handle}")
        if handle in self._driver.switch_errors:
            raise RuntimeError(f"cannot switch to {handle}")
        self._driver.current_handle = handle
        self._driver.frame = "default"
        self._driver.switch_log.append(handle)

    def default_content(self) -> None:
        self._driver.frame = "default"
        self._driver.default_content_calls += 1


class _FakeDriver:
    def __init__(
        self,
        urls_by_handle: dict[str, str],
        current: str,
        *,
        unreadable: set[str] | None = None,
        switch_errors: set[str] | None = None,
    ) -> None:
        self.urls = dict(urls_by_handle)
        self.window_handles = list(urls_by_handle)
        self.current_handle = current
        self.frame = "default"
        self.unreadable = set(unreadable or ())
        self.switch_errors = set(switch_errors or ())
        self.switch_log: list[str] = []
        self.navigations: list[tuple[str, str]] = []
        self.created_targets: list[str] = []
        self.default_content_calls = 0
        self.switch_to = _SwitchTo(self)
        self._next_id = 0

    @property
    def current_url(self) -> str:
        if self.current_handle in self.unreadable or self.frame == "dead":
            raise RuntimeError("current_url unavailable")
        return self.urls.get(self.current_handle, "")

    def execute_script(self, script: str, *args):
        if "location.href" in script:
            if self.current_handle in self.unreadable or self.frame == "dead":
                raise RuntimeError("detached frame")
            return self.urls.get(self.current_handle, "")
        if "window.open" in script:
            hid = self._alloc("about:blank")
            self.window_handles.append(hid)
            return hid
        return None

    def execute_cdp_cmd(self, cmd: str, params: dict):
        if cmd == "Page.navigate":
            url = str((params or {}).get("url") or "")
            self.urls[self.current_handle] = url
            self.navigations.append((self.current_handle, url))
            return {"frameId": "f"}
        if cmd == "Target.createTarget":
            hid = self._alloc("about:blank")
            self.window_handles.append(hid)
            self.created_targets.append(hid)
            return {"targetId": hid}
        raise RuntimeError(f"unexpected cdp cmd {cmd}")

    def get(self, url: str) -> None:
        self.urls[self.current_handle] = url
        self.navigations.append((self.current_handle, url))

    def _alloc(self, url: str) -> str:
        self._next_id += 1
        hid = f"newtab{self._next_id:032d}"[-32:]
        # keep 32 chars-ish
        hid = f"{self._next_id:032x}"
        self.urls[hid] = url
        return hid


def _json_tabs(*pairs: tuple[str, str]) -> list[dict]:
    """(id, url) as Chrome /json would list them (uppercase ids)."""
    out = []
    for tid, url in pairs:
        out.append({"targetId": tid, "id": tid, "url": url})
    return out


class TestTargetIdMatch(unittest.TestCase):
    def test_case_and_cdwindow_prefix(self):
        tid = "13A1B4160101ABCD13A1B4160101ABCD"
        self.assertTrue(cdp_common._target_ids_equal(tid.lower(), tid))
        self.assertTrue(cdp_common._target_ids_equal(f"CDwindow-{tid.lower()}", tid))
        self.assertTrue(cdp_common._target_ids_equal(tid, tid.lower()))
        self.assertFalse(cdp_common._target_ids_equal("77AA3808A504000077AA3808A5040000", tid))


class TestHrefOnSite(unittest.TestCase):
    def test_binance_and_bitget_paths(self):
        bn = BinanceSquarePublisher(platform_id="binance_square", platform_name="币安广场")
        self.assertTrue(bn._href_on_site("https://www.binance.com/zh-CN/square?tab=Home"))
        self.assertTrue(bn._href_on_site("https://www.binance.com/zh-CN/square"))
        self.assertFalse(bn._href_on_site(""))
        self.assertFalse(
            bn._href_on_site(
                "https://www.binance.com/zh-CN/copy-trading/lead-details/5241753281755337728"
            )
        )
        bg = BinanceSquarePublisher(platform_id="bitget", platform_name="Bitget")
        self.assertTrue(bg._href_on_site("https://www.bitget.com/zh-CN/insights"))
        self.assertFalse(bg._href_on_site("https://www.bitget.com/zh-CN/spot/BGBUSDT"))


class TestEnsureSiteNavigation(unittest.TestCase):
    def test_waits_until_new_tab_has_href(self):
        """新建页签后直到 href 可读且落在目标站才返回成功。"""
        url = "https://www.binance.com/zh-CN/square"
        okx = "https://www.okx.com/zh-hans/orbit"
        okx_tid = "77aa3808a504000077aa3808a5040000"
        driver = _FakeDriver({okx_tid: okx}, current=okx_tid)
        tabs = _json_tabs((okx_tid.upper(), okx))

        def _create_then_land(drv, target_url: str):
            hid = drv._alloc("about:blank")
            drv.window_handles.append(hid)
            drv.current_handle = hid

            def delayed_nav(*_a, **_k):
                drv.urls[drv.current_handle] = target_url

            import threading

            threading.Timer(0.08, delayed_nav).start()
            return hid

        with mock.patch.object(cdp_common, "_list_page_targets", return_value=tabs), mock.patch.object(
            cdp_common, "_http_list_tabs", return_value=tabs
        ), mock.patch.object(cdp_common, "_create_site_tab", side_effect=_create_then_land):
            ok, href = cdp_common.ensure_site_navigation(
                driver, url, navigate_timeout=1.0, land_timeout=4.0
            )
        self.assertTrue(ok)
        self.assertIn("/square", href)
        self.assertNotEqual(driver.current_handle, okx_tid)

    def test_recovers_stuck_on_prior_platform_tab(self):
        square = "https://www.binance.com/zh-CN/square"
        okx = "https://www.okx.com/zh-hans/orbit"
        square_tid = "13a1b4160101abcd13a1b4160101abcd"
        okx_tid = "77aa3808a504000077aa3808a5040000"
        driver = _FakeDriver(
            {okx_tid: okx, square_tid: square},
            current=okx_tid,
        )
        tabs = _json_tabs((square_tid.upper(), square), (okx_tid.upper(), okx))
        with mock.patch.object(cdp_common, "_list_page_targets", return_value=tabs), mock.patch.object(
            cdp_common, "_http_list_tabs", return_value=tabs
        ):
            ok, href = cdp_common.ensure_site_navigation(driver, square, land_timeout=3.0)
        self.assertTrue(ok)
        self.assertEqual(driver.current_handle, square_tid)
        self.assertIn("/square", href)


class TestNavigateOrActivate(unittest.TestCase):
    def test_reuses_tab_when_handle_case_differs(self):
        tid = "13a1b4160101abcd13a1b4160101abcd"
        json_id = tid.upper()
        url = "https://www.binance.com/zh-CN/square"
        okx = "https://www.okx.com/zh-hans/orbit"
        driver = _FakeDriver(
            {
                "77aa3808a504000077aa3808a5040000": okx,
                tid: url,
            },
            current="77aa3808a504000077aa3808a5040000",
        )
        tabs = _json_tabs((json_id, url), ("77AA3808A504000077AA3808A5040000", okx))
        with mock.patch.object(cdp_common, "_list_page_targets", return_value=tabs), mock.patch.object(
            cdp_common, "_http_list_tabs", return_value=tabs
        ):
            reused = cdp_common.navigate_or_activate(driver, url)
        self.assertTrue(reused)
        self.assertEqual(driver.current_handle, tid)
        self.assertEqual(driver.navigations, [])
        self.assertEqual(driver.urls["77aa3808a504000077aa3808a5040000"], okx)

    def test_does_not_navigate_current_tab_when_switch_fails(self):
        square_tid = "13a1b4160101abcd13a1b4160101abcd"
        okx_tid = "77aa3808a504000077aa3808a5040000"
        square = "https://www.binance.com/zh-CN/square"
        okx = "https://www.okx.com/zh-hans/orbit"
        driver = _FakeDriver(
            {okx_tid: okx, square_tid: square},
            current=okx_tid,
            switch_errors={square_tid},
        )
        tabs = _json_tabs((square_tid.upper(), square), (okx_tid.upper(), okx))
        with mock.patch.object(cdp_common, "_list_page_targets", return_value=tabs), mock.patch.object(
            cdp_common, "_http_list_tabs", return_value=tabs
        ):
            reused = cdp_common.navigate_or_activate(driver, square)
        # switch to square failed; must create a new tab, not rewrite OKX
        self.assertFalse(reused)
        self.assertEqual(driver.urls[okx_tid], okx)
        self.assertTrue(driver.created_targets)
        self.assertEqual(driver.urls[driver.current_handle], square)
        self.assertNotEqual(driver.current_handle, okx_tid)

    def test_skips_unreadable_then_uses_second_square_tab(self):
        dead = "c271b9a3ac7f0000c271b9a3ac7f0000"
        live = "13a1b4160101abcd13a1b4160101abcd"
        okx = "77aa3808a504000077aa3808a5040000"
        square = "https://www.binance.com/zh-CN/square"
        driver = _FakeDriver(
            {
                okx: "https://www.okx.com/zh-hans/orbit",
                dead: square,
                live: square,
            },
            current=okx,
            unreadable={dead},
        )
        # /json lists the dead tab first (higher iteration order, same score)
        tabs = _json_tabs(
            (dead.upper(), square),
            (live.upper(), square),
            (okx.upper(), "https://www.okx.com/zh-hans/orbit"),
        )
        with mock.patch.object(cdp_common, "_list_page_targets", return_value=tabs), mock.patch.object(
            cdp_common, "_http_list_tabs", return_value=tabs
        ):
            reused = cdp_common.navigate_or_activate(driver, square)
        self.assertTrue(reused)
        self.assertEqual(driver.current_handle, live)
        self.assertEqual(driver.urls[okx], "https://www.okx.com/zh-hans/orbit")
        self.assertEqual(driver.created_targets, [])

    def test_publish_reuses_insights_tab_without_new_tab(self):
        square = "https://www.bitget.com/zh-CN/insights"
        okx = "https://www.okx.com/zh-hans/orbit"
        bg_tid = "13a1b4160101abcd13a1b4160101abcd"
        okx_tid = "77aa3808a504000077aa3808a5040000"
        driver = _FakeDriver({bg_tid: square, okx_tid: okx}, current=okx_tid)
        tabs = _json_tabs((bg_tid.upper(), square), (okx_tid.upper(), okx))

        def _fake_refresh(drv, url, *, target_id=""):
            drv.navigations.append((target_id or drv.current_handle, f"reload:{url}"))

        with mock.patch.object(cdp_common, "_list_page_targets", return_value=tabs), mock.patch.object(
            cdp_common, "_http_list_tabs", return_value=tabs
        ), mock.patch.object(cdp_common, "refresh_publish_tab", side_effect=_fake_refresh):
            reused = cdp_common.navigate_or_activate(
                driver,
                square,
                for_publish=True,
                refresh_on_reuse=True,
            )
        self.assertTrue(reused)
        self.assertEqual(driver.current_handle, bg_tid)
        self.assertEqual(driver.created_targets, [])

    def test_publish_does_not_hijack_copy_trading_tab(self):
        copy_tid = "228a7929dfec0000228a7929dfec0000"
        okx_tid = "77aa3808a504000077aa3808a5040000"
        copy_url = "https://www.binance.com/zh-CN/copy-trading/lead-details/5241753281755337728"
        square = "https://www.binance.com/zh-CN/square"
        okx = "https://www.okx.com/zh-hans/orbit"
        driver = _FakeDriver({copy_tid: copy_url, okx_tid: okx}, current=okx_tid)
        tabs = _json_tabs((copy_tid.upper(), copy_url), (okx_tid.upper(), okx))
        with mock.patch.object(cdp_common, "_list_page_targets", return_value=tabs), mock.patch.object(
            cdp_common, "_http_list_tabs", return_value=tabs
        ):
            reused = cdp_common.navigate_or_activate(
                driver, square, for_publish=True, refresh_on_reuse=False
            )
        self.assertFalse(reused)
        self.assertEqual(driver.urls[copy_tid], copy_url)
        self.assertTrue(driver.created_targets)

    def test_does_not_hijack_copy_trading_tab(self):
        copy_tid = "228a7929dfec0000228a7929dfec0000"
        okx_tid = "77aa3808a504000077aa3808a5040000"
        copy_url = "https://www.binance.com/zh-CN/copy-trading/lead-details/5241753281755337728"
        square = "https://www.binance.com/zh-CN/square"
        okx = "https://www.okx.com/zh-hans/orbit"
        driver = _FakeDriver({copy_tid: copy_url, okx_tid: okx}, current=okx_tid)
        tabs = _json_tabs((copy_tid.upper(), copy_url), (okx_tid.upper(), okx))
        with mock.patch.object(cdp_common, "_list_page_targets", return_value=tabs), mock.patch.object(
            cdp_common, "_http_list_tabs", return_value=tabs
        ):
            reused = cdp_common.navigate_or_activate(driver, square)
        self.assertFalse(reused)
        self.assertEqual(driver.urls[copy_tid], copy_url)
        self.assertEqual(driver.urls[okx_tid], okx)
        self.assertTrue(driver.created_targets)
        self.assertEqual(driver.urls[driver.current_handle], square)

    def test_resets_dead_frame_before_reading_href(self):
        tid = "13a1b4160101abcd13a1b4160101abcd"
        url = "https://www.binance.com/zh-CN/square"
        driver = _FakeDriver({tid: url}, current=tid)
        driver.frame = "dead"
        href = cdp_common.current_href(driver)
        self.assertEqual(href, url)
        self.assertGreaterEqual(driver.default_content_calls, 1)


if __name__ == "__main__":
    unittest.main()
