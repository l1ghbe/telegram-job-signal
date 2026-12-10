"""Read-only browser test executed by the same background worker as applications."""
import datetime as dt
import json
import subprocess
from pathlib import Path
import browser_settings
import progress

SCHEMA = {'type': 'object', 'additionalProperties': False,
          'required': ['ok', 'title', 'location', 'fields', 'submit_visible', 'error'],
          'properties': {'ok': {'type': 'boolean'}, 'title': {'type': 'string'},
                         'location': {'type': 'string'}, 'fields': {'type': 'array', 'items': {'type': 'string'}},
                         'submit_visible': {'type': 'boolean'}, 'error': {'type': 'string'}}}


def run(runtime, workspace, codex, path, data):
    data.update(status='running', started_at=progress.timestamp())
    progress.save(path, data)
    folder = runtime / 'exchange/browser-tests'
    folder.mkdir(parents=True, exist_ok=True)
    schema = folder / 'schema.json'
    schema.write_text(json.dumps(SCHEMA))
    output = folder / (path.stem + '.result.json')
    prompt = ('This is a read-only browser preflight, not a job application. Use only job_browser MCP tools. '
              'Navigate to ' + data['url'] + ' and open the Application tab if present. '
              'Return actual job title, location, required field labels and whether Submit is visible, '
              'matching the output schema. Never fill fields, upload, submit, sign in, read candidate '
              'profile or CV, or use desktop browser hosts. Do not bypass warnings or solve CAPTCHA. '
              'If the browser fails, report the actual error. Close the browser before finishing.')
    try:
        command = [codex, 'exec', '--skip-git-repo-check', '--approve-for-me',
                   '-C', str(workspace), '--add-dir', str(runtime / 'exchange'),
                   *browser_settings.codex_args(runtime), '--json', '--output-schema', str(schema), '-o', str(output), '-']
        result = progress.run(command, prompt, folder / (path.stem + '.events.json'),
                              {'job_id': 'read-only-preflight', 'company': 'Browser test', 'role': 'No application'}, timeout=180)
        if result.returncode != 0:
            raise RuntimeError('Codex exit code ' + str(result.returncode))
        data['result'] = json.loads(output.read_text())
        data['status'] = 'processed'
    except Exception as error:
        data.update(status='needs_review', error_type=type(error).__name__)
    data['completed_at'] = progress.timestamp()
    progress.save(path, data)
