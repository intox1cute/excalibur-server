import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from bh_server.__main__ import load_config


class DiscordConfig(unittest.TestCase):
    def test_service_and_console(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = root / "discord.env"
            (root / "config.json").write_text('{"web_port":7911}')
            self.assertFalse(load_config(root, {}).get("discord_client_secret"))
            (root / "config.local.json").write_text(json.dumps({"discord_env_file": str(env)}))
            self.assertEqual(load_config(root, {"BH_DISCORD_CLIENT_SECRET":"service"})["discord_client_secret"], "service")
            with self.assertRaises(FileNotFoundError):
                load_config(root, {})
            for data in ["", "BH_DISCORD_CLIENT_SECRET=", "BH_DISCORD_CLIENT_SECRET=x\nBH_DISCORD_CLIENT_SECRET=y"]:
                env.write_text(data)
                with self.assertRaises(ValueError):
                    load_config(root, {})
            for value in ["dummy_a", "dummy-b"]:
                env.write_text("# service\nBH_DISCORD_CLIENT_SECRET=" + value + "\nBH_PUBLIC_URL=https://ignored")
                cfg = load_config(root, {})
                self.assertEqual(cfg["discord_client_secret"], value)
                self.assertEqual(cfg["public_url"], "http://localhost:7911")
                self.assertNotIn("discord_env_file", cfg)
