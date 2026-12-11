"""User-run macOS launch agent installer; no sudo required."""
import os
import json
from pathlib import Path
import plistlib
import subprocess
import sys
import shutil
import argparse

parser = argparse.ArgumentParser()
parser.add_argument('--multi-user', action='store_true', help='Enable separate user search profiles')
parser.add_argument('--migrate-owner', action='store_true', help='Import the existing personal inbox and search defaults')
args = parser.parse_args()

source = Path(__file__).resolve().parent
root = Path.home() / 'Library' / 'Application Support' / 'FrontendJobsBot'
if not (source / '.config.json').exists() and not (root / '.config.json').exists():
    raise SystemExit('Run bot.py setup first')
label = 'local.frontend-jobs.telegram'
if args.multi_user:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, '-m', 'pip', 'install', '--upgrade', '--target', str(root / '.cv-vendor'), '-r', str(source.parent.parent / 'requirements-runtime.txt')], check=True)
subprocess.run(['launchctl', 'bootout', 'gui/' + str(os.getuid()) + '/' + label],
               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
root.mkdir(parents=True, exist_ok=True)
os.chmod(root, 0o700)
shutil.copyfile(source / 'bot.py', root / 'bot.py')
shutil.copyfile(source / 'worker.py', root / 'worker.py')
shutil.copyfile(source / 'review.py', root / 'review.py')
shutil.copyfile(source / 'tracker.py', root / 'tracker.py')
shutil.copyfile(source / 'ui.py', root / 'ui.py')
shutil.copyfile(source / 'progress.py', root / 'progress.py')
shutil.copyfile(source / 'diagnostics.py', root / 'diagnostics.py')
shutil.copyfile(source / 'browser_settings.py', root / 'browser_settings.py')
shutil.copyfile(source / 'browser_preflight.py', root / 'browser_preflight.py')
shutil.copyfile(source / 'cancellation.py', root / 'cancellation.py')
for name in ['digest.py', 'collector.py', 'portals.py', 'browsing.py', 'rescue.py', 'job-sources.json', 'application_docs.py', 'matching.py', 'motivation.py', 'profiles.py', 'search_settings.py', 'search_match.py', 'discovery.py', 'product.py', 'job_description.py', 'metrics_backfill.py', 'cv_scoring.py', 'presentation.py', 'event_log.py', 'log_view.py', 'cv_extract.py', 'cv_pipeline.py', 'publication.py']:
    shutil.copyfile(source / name, root / name)
if args.multi_user:
    (root / '.multiuser.json').write_text(json.dumps({'enabled': True, 'migrate_owner': args.migrate_owner}))
(root / '.mode.json').write_text(json.dumps({'mode': 'notifications-only'}))
exchange = root / 'exchange'
for name in ['questions', 'answers', 'outbox', 'results', 'progress', 'cancellations']:
    (exchange / name).mkdir(parents=True, exist_ok=True)
rules = source.parent.parent / 'work' / 'candidate-rules.md'
if rules.exists():
    shutil.copyfile(rules, exchange / 'candidate-rules.md')
codex = shutil.which('codex') or '/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
for name in ['.config.json', '.state.json', '.control.json']:
    if not (root / name).exists() and (source / name).exists():
        shutil.copyfile(source / name, root / name)
        os.chmod(root / name, 0o600)
sys.path.insert(0, str(root))
from tracker import Store
database = Store(root / 'applications.sqlite3')
database.migrate(source.parent.parent / 'work', root)
from progress import save as save_progress
for answer in (exchange / 'answers').glob('*.json'):
    data = json.loads(answer.read_text())
    result = data.get('result')
    progress_path = exchange / 'progress' / answer.name
    if progress_path.exists() or not isinstance(result, dict) or not data.get('completed_at'):
        continue
    question = data.get('question', {})
    if not all(question.get(k) for k in ['company', 'role', 'url']):
        continue
    jid = database.upsert(question, data.get('job_id'))
    save_progress(progress_path, {'job_id': jid, 'company': question['company'], 'role': question['role'],
        'phase': result['status'], 'started_at': data.get('started_at') or data['answered_at'],
        'heartbeat_at': data['completed_at'], 'finished_at': data['completed_at'],
        'detail': result.get('report', '')})
print('Tracker ready. Records:', database.rows()[1])
control_path = root / '.control.json'
if control_path.exists():
    control = json.loads(control_path.read_text())
    question_state = root / '.question-state.json'
    if not question_state.exists():
        question_state.write_text(json.dumps({key: control[key] for key in
            ['sent_questions', 'question_messages'] if key in control}))
        os.chmod(question_state, 0o600)
    control.pop('stop_pending', None)
    temp = root / '.control.tmp'
    temp.write_text(json.dumps(control))
    os.chmod(temp, 0o600)
    temp.replace(control_path)
path = Path.home() / 'Library' / 'LaunchAgents' / (label + '.plist')
path.parent.mkdir(parents=True, exist_ok=True)
with path.open('wb') as stream:
    plistlib.dump({'Label': label,
                  'ProgramArguments': [sys.executable, str(root / 'bot.py'), 'run'],
                  'WorkingDirectory': str(root), 'RunAtLoad': True,
                  'EnvironmentVariables': {
                      'FRONTEND_JOBS_OUTBOX': str(source.parent.parent / 'work' / 'telegram-outbox'),
                      'FRONTEND_JOBS_WORKSPACE': str(source.parent.parent),
                      'FRONTEND_JOBS_CODEX': codex},
                  'KeepAlive': True, 'ThrottleInterval': 30,
                  'StandardOutPath': str(root / 'bot.log'),
                  'StandardErrorPath': str(root / 'bot.log')}, stream)
subprocess.run(['launchctl', 'bootout', 'gui/' + str(os.getuid()) + '/' + label],
               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
subprocess.run(['launchctl', 'enable', 'gui/' + str(os.getuid()) + '/' + label], check=True)
subprocess.run(['launchctl', 'bootstrap', 'gui/' + str(os.getuid()), str(path)], check=True)
print('Installed and started:', path)
