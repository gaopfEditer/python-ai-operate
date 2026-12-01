# coding=utf-8
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from signals.binance_copy_trading.cards_sync import record_to_card
from signals.binance_copy_trading.parse import enrich_record
from signals.binance_copy_trading.store import load_config, save_config
from signals.push import enrich_card_channel


class TestBinanceCopyLeadFlags(unittest.TestCase):
    def test_save_config_preserves_favorite_autotrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "binance_copy_trading_signals.yaml"
            payload = {
                "leads": [
                    {
                        "id": "5221328836951983617",
                        "name": "Eth孙满仓",
                        "tip1": "定比",
                        "url": "https://www.binance.com/zh-CN/copy-trading/lead-details/5221328836951983617",
                        "enabled": True,
                        "favorite": True,
                        "autotrade": True,
                    },
                    {
                        "id": "5256864043517141504",
                        "name": "阿哲实记",
                        "tip1": "定比跟单",
                        "enabled": True,
                        "favorite": True,
                    },
                ],
            }
            with mock.patch(
                "signals.binance_copy_trading.store.CONFIG_PATH", cfg_path
            ):
                saved = save_config(payload)
                self.assertTrue(saved["leads"][0]["favorite"])
                self.assertTrue(saved["leads"][0]["autotrade"])
                self.assertTrue(saved["leads"][1]["favorite"])
                self.assertFalse(saved["leads"][1]["autotrade"])
                text = cfg_path.read_text(encoding="utf-8")
                self.assertIn("favorite: true", text)
                self.assertIn("autotrade: true", text)
                self.assertEqual(text.count("autotrade: true"), 1)
                loaded = load_config()
                self.assertTrue(loaded["leads"][0]["autotrade"])
                self.assertFalse(loaded["leads"][1]["autotrade"])
                self.assertEqual(loaded["leads"][0]["tip1"], "定比")

    def test_record_to_card_carries_flags(self):
        record = enrich_record(
            {
                "id": "5241753281755337728",
                "name": "短线的king",
                "favorite": True,
                "autotrade": True,
            },
            {
                "body": "开多 BTC",
                "time_label": "1分钟前",
                "action_type": "开多",
            },
        )
        with mock.patch(
            "signals.binance_copy_trading.store.load_config",
            return_value={
                "leads": [
                    {
                        "id": "5241753281755337728",
                        "name": "短线的king",
                        "favorite": True,
                        "autotrade": True,
                    }
                ]
            },
        ):
            card = record_to_card(record)
        self.assertEqual(card["copy_lead_id"], "5241753281755337728")
        self.assertTrue(card["favorite"])
        self.assertTrue(card["autotrade"])
        self.assertEqual(card["copy_lead_name"], "短线的king")

    def test_enrich_card_channel_stamps_from_yaml(self):
        card = {
            "source_mode": "binance_copy_trading",
            "list_id": "binance:copy:5256864043517141504",
            "user_handle": "copy-5256864043517141504",
            "author": "阿哲实记",
            "channel": {"channelName": "阿哲实记"},
        }
        fake_cfg = {
            "leads": [
                {
                    "id": "5256864043517141504",
                    "name": "阿哲实记",
                    "favorite": True,
                    "autotrade": False,
                }
            ]
        }
        with mock.patch(
            "signals.binance_copy_trading.store.load_config", return_value=fake_cfg
        ):
            out = enrich_card_channel(card, {})
        self.assertTrue(out["favorite"])
        self.assertFalse(out["autotrade"])
        self.assertEqual(out["copy_lead_id"], "5256864043517141504")
        self.assertTrue(out["channel"]["favorite"])


if __name__ == "__main__":
    unittest.main()