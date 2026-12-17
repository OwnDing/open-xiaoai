import os
import unittest
from pathlib import Path
from unittest.mock import patch
from home_rules.ha import HomeAssistant, HAError
from tv_control.tv import TV, TVError
from xiaoqi_music.server import music_play


class PolicyIntegration(unittest.TestCase):
    @patch("urllib.request.urlopen")
    def test_real_adapters_block_before_transport(self, send):
        with patch.dict(
            os.environ, {"XIAOQI_POLICY": str(Path("../policy.example.json").resolve())}
        ):
            ha = HomeAssistant("http://ha.invalid", "test")
            with self.assertRaises(HAError):
                ha.call("lock", "unlock", {"entity_id": "lock.demo"})
            with self.assertRaises(HAError):
                ha.save_config("automation", "a", {})
            tv = TV(helper_url="http://tv.invalid", helper_token="test", ha=ha)
            with self.assertRaises(TVError):
                tv.helper("POST", "/type", {"text": "denied"})
            send.assert_not_called()
            send.return_value.__enter__.return_value.read.return_value = b"[]"
            ha.call("light", "turn_on", {"entity_id": "light.demo"})
            send.assert_called_once()
            with patch.dict(os.environ, {"XIAOQI_POLICY": "/missing"}):
                self.assertFalse(music_play("no")["ok"])
            send.assert_called_once()
