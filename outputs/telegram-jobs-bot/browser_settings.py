"""Standalone isolated browser for background Codex; no desktop-session tokens."""
import json
from pathlib import Path

NODE = '/Users/lighbe/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node'


def codex_args(runtime):
    runtime = Path(runtime)
    server = runtime / 'browser/node_modules/@playwright/mcp/cli.js'
    if not server.exists():
        raise RuntimeError('Standalone browser is not installed')
    output = runtime / 'exchange/browser-output'
    output.mkdir(parents=True, exist_ok=True)
    args = [str(server), '--headless', '--isolated', '--browser', 'chrome', '--ignore-roots',
            '--sandbox', '--output-dir', str(output), '--timeout-navigation', '30000']
    return ['-c', 'mcp_servers.job_browser.command=' + json.dumps(NODE),
            '-c', 'mcp_servers.job_browser.args=' + json.dumps(args),
            '-c', 'mcp_servers.job_browser.cwd=' + json.dumps(str(runtime / 'exchange')),
            '-c', 'mcp_servers.job_browser.startup_timeout_sec=30',
            '-c', 'mcp_servers.job_browser.enabled=true',
            '-c', 'mcp_servers.cua_repl.command="/usr/bin/false"',
            '-c', 'mcp_servers.cua_repl.enabled=false',
            '-c', 'mcp_servers.node_repl.command="/usr/bin/false"',
            '-c', 'mcp_servers.node_repl.enabled=false']
