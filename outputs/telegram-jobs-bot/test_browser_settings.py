import json
from pathlib import Path
import tempfile
import unittest
import browser_settings


class BrowserSettingsTests(unittest.TestCase):
    def test_isolated_browser_has_no_desktop_dependency(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            server = root / 'browser/node_modules/@playwright/mcp/cli.js'
            server.parent.mkdir(parents=True)
            server.touch()
            args = browser_settings.codex_args(root)
            overrides = dict(value.split('=', 1) for value in args[1::2])
            server_args = json.loads(overrides['mcp_servers.job_browser.args'])
            self.assertIn('--headless', server_args)
            self.assertIn('--isolated', server_args)
            self.assertIn('--sandbox', server_args)
            self.assertNotIn('--no-sandbox', server_args)
            self.assertNotIn('--allow-unrestricted-file-access', server_args)
            self.assertEqual(overrides['mcp_servers.cua_repl.enabled'], 'false')
            self.assertEqual(json.loads(overrides['mcp_servers.job_browser.cwd']), str(root / 'exchange'))

    def test_missing_browser_fails_before_starting_an_application(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(RuntimeError, 'not installed'):
                browser_settings.codex_args(Path(d))


if __name__ == '__main__':
    unittest.main()
