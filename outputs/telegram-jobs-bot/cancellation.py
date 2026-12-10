"""Cancel only the selected unsubmitted application; preserve audit records."""
import json
import tracker
import progress
import ui


def blocked(root, job_id=None, url=None):
    if job_id and (root / 'exchange/cancellations' / (job_id + '.json')).exists():
        return True
    if url:
        for path in (root / 'exchange/cancellations').glob('*.json'):
            if json.loads(path.read_text()).get('url') == url:
                return True
    return False


def request(root, jid):
    db = tracker.Store(root / 'applications.sqlite3')
    row = db.get(jid)
    if not row:
        return 'Запись не найдена.'
    if row['submitted_at'] or row['status'] in ('submitted', 'interview', 'rejected', 'offer'):
        return 'Заявка уже отмечена как отправленная. Остановкой процесса отозвать её у работодателя нельзя.'
    stamp = progress.timestamp()
    progress.save(root / 'exchange/cancellations' / (jid + '.json'),
                  {'job_id': jid, 'url': row['url'], 'requested_at': stamp, 'reason': 'Отменено пользователем'})
    state_path = root / '.review.json'
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    state.setdefault('decisions', {})[jid] = 'cancelled'
    progress.save(state_path, state)
    active = False
    for path in (root / 'exchange/answers').glob('*.json'):
        data = json.loads(path.read_text())
        if data.get('question', {}).get('url') != row['url']:
            continue
        if data.get('status') in ('queued', 'running', 'cancelling'):
            active |= data.get('status') in ('running', 'cancelling')
            data.update(status='cancelling' if data.get('status') in ('running', 'cancelling') else 'cancelled',
                        cancelled_at=stamp)
            progress.save(path, data)
    for path in (root / 'exchange/questions').glob('*.json'):
        question = json.loads(path.read_text())
        if question.get('url') == row['url']:
            question.update(cancelled=True, cancelled_at=stamp)
            progress.save(path, question)
    phase = 'cancelling' if active else 'cancelled'
    db.status(jid, phase, 'manual', 'Отклик отменён пользователем; новые ответы не возобновляют заявку')
    progress.save(root / 'exchange/progress' / ('cancel-' + jid + '.json'), {
        'job_id': jid, 'attempt_id': 'cancel-' + jid, 'company': row['company'], 'role': row['role'],
        'phase': phase, 'started_at': stamp, 'heartbeat_at': stamp,
        'history': [{'at': stamp, 'phase': phase}],
        **({} if active else {'finished_at': stamp}),
        'detail': ('Остановка исполнителя запрошена. Если отправка уже происходила, итог требует проверки.'
                   if active else 'Заявка не отправлена. Вопросы закрыты; продолжение заблокировано.')})
    return ('⏹ ' + row['company'] + ' · ' + row['role'] + '\n\n'
            + ('Останавливаю текущий запуск.' if active else 'Отклик отменён. Заявка не отправлена.')
            + '\nСтарые ответы на вопросы не возобновят эту заявку.')


def complete(root, jid, detail, submitted=False):
    path = root / 'exchange/progress' / ('cancel-' + jid + '.json')
    phase = 'submitted' if submitted else 'cancelled'
    progress.finish(path, phase, detail)
    tracker.Store(root / 'applications.sqlite3').status(jid, phase, 'manual', detail)


def callback(bot, config, query, sender):
    if (query.get('from', {}).get('id') != config['chat_id']
        or query.get('message', {}).get('chat', {}).get('id') != config['chat_id']
        or query.get('message', {}).get('chat', {}).get('type') != 'private'):
        return
    jid = query.get('data', '').split(':', 1)[-1]
    reply = request(bot.ROOT, jid)
    sender(config['token'], 'answerCallbackQuery', callback_query_id=query['id'], text='Запрос обработан')
    ui.panel(bot, config, sender, reply, {'inline_keyboard': [
        [{'text': 'Нужно моё действие', 'callback_data': 'track:list:actions:0'}]]},
        query.get('message', {}).get('message_id'))
