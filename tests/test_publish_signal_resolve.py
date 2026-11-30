# coding=utf-8
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from console.publish_api import build_publish_content
from public import publish_log
from signals import trade_signal_publish as tsp


class TestPublishSignalResolve(unittest.TestCase):
    def test_parse_signal_hints_from_bracket_template(self):
        hints = tsp.parse_signal_hints_from_text("", "【GRIFFAIN】做多 · 开仓/入场\n跟随节奏。")
        self.assertEqual(hints.get("symbol"), "GRIFFAINUSDT")
        self.assertEqual(hints.get("direction"), "做多")

    def test_lookup_signal_by_content_ref(self):
        cref = "body:deadbeefcafe"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(publish_log, "_LOG_DIR", root / "publish_logs"):
                with mock.patch.object(publish_log, "_PROJECT_ROOT", root):
                    publish_log.log_event(
                        "run_start",
                        content_ref=cref,
                        channel="华尔街女王",
                        symbol="GRIFFAINUSDT",
                        direction="做多",
                        cardId="3249",
                        cardOpenedAt="2026-11-29T20:05:51.000Z",
                    )
                    found = publish_log.lookup_signal_by_content_ref(cref)
                    self.assertEqual(found.get("channel"), "华尔街女王")
                    self.assertEqual(found.get("symbol"), "GRIFFAINUSDT")
                    self.assertEqual(found.get("card_id"), "3249")

    def test_resolve_fills_from_card_and_content_ref(self):
        card = {
            "author": "Test KOL",
            "created_at": "2026-11-29T20:05:51+00:00",
            "cards_api_id": 3249,
            "signal": {"coins": ["GRIFFAIN"], "direction": "long"},
        }
        title = ""
        content = "【GRIFFAIN】做多 · 解读正文"
        cref = publish_log.content_ref_from_body(title, content)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(publish_log, "_LOG_DIR", root / "publish_logs"):
                with mock.patch.object(publish_log, "_PROJECT_ROOT", root):
                    publish_log.log_event(
                        "platform_ok",
                        content_ref=cref,
                        channel="ignored",
                        symbol="OLD",
                        direction="做空",
                        card_id="1",
                    )
        with mock.patch(
            "signals.card_db.db_find_recent_trade_card",
            return_value=card,
        ), mock.patch(
            "signals.push.resolve_channel",
            return_value={"channelName": "华尔街女王"},
        ), mock.patch(
            "signals.push._is_binance_square_card",
            return_value=False,
        ):
            row = tsp.resolve_publish_signal_fields(
                {"content": content, "content_ref": cref},
                job_id="job97f5975380ea",
            )
        self.assertEqual(row.get("channel"), "华尔街女王")
        self.assertEqual(row.get("symbol"), "GRIFFAINUSDT")
        self.assertEqual(row.get("direction"), "做多")
        self.assertEqual(str(row.get("cardId")), "3249")

    def test_build_publish_content_attaches_recovered_fields(self):
        card = {
            "author": "KOL",
            "created_at": "2026-11-29T20:05:51+00:00",
            "cards_api_id": 88,
            "signal": {"coins": ["BTC"], "direction": "short"},
        }
        body = {"content": "【BTC】做空\n观点", "platforms": ["gate"]}
        with mock.patch(
            "signals.card_db.db_find_recent_trade_card",
            return_value=card,
        ), mock.patch(
            "signals.push.resolve_channel",
            return_value={"channelName": "频道A"},
        ), mock.patch(
            "signals.push._is_binance_square_card",
            return_value=False,
        ):
            content = build_publish_content(body)
        self.assertEqual(content.get("channel"), "频道A")
        self.assertEqual(content.get("symbol"), "BTCUSDT")
        self.assertEqual(content.get("direction"), "做空")
        self.assertEqual(str(content.get("cardId")), "88")

    def test_log_run_start_after_resolve_has_signal_fields(self):
        card = {
            "author": "KOL",
            "created_at": "2026-11-29T12:00:00+00:00",
            "cards_api_id": 42,
            "signal": {"coins": ["ETH"], "direction": "long"},
        }
        text = "【ETH】做多\n测试"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(publish_log, "_LOG_DIR", root / "publish_logs"):
                with mock.patch.object(publish_log, "_PROJECT_ROOT", root):
                    with mock.patch(
                        "signals.card_db.db_find_recent_trade_card",
                        return_value=card,
                    ), mock.patch(
                        "signals.push.resolve_channel",
                        return_value={"channelName": "以太频道"},
                    ), mock.patch(
                        "signals.push._is_binance_square_card",
                        return_value=False,
                    ):
                        resolved = tsp.resolve_publish_signal_fields({"content": text})
                        sig = publish_log.signal_fields_from_content(resolved)
                        publish_log.log_run_start(
                            platform_ids=["gate"],
                            job_id="92cc9bc258e8",
                            content_ref=publish_log.content_ref_from_body("", text),
                            channel=sig.get("channel") or "",
                            symbol=sig.get("symbol") or "",
                            direction=sig.get("direction") or "",
                            card_id=sig.get("card_id") or "",
                            card_opened_at=sig.get("card_opened_at") or "",
                        )
                        line = publish_log.default_log_file().read_text(encoding="utf-8").strip()
                        rec = json.loads(line)
        self.assertEqual(rec["event"], "run_start")
        self.assertEqual(rec["channel"], "以太频道")
        self.assertEqual(rec["symbol"], "ETHUSDT")
        self.assertEqual(rec["cardId"], "42")


if __name__ == "__main__":
    unittest.main()