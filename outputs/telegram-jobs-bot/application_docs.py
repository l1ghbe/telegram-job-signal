"""On-demand document pair, isolated from job polling and application workers."""
import fcntl
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import subprocess
import threading
import urllib.request
import urllib.parse
import uuid
import sys
sys.path.append(str(Path('/Users/lighbe/Documents/Codex/2026-11-18/linkedin/work/application-documents')))
from matching import assess, percent

BASE = Path('/Users/lighbe/Documents/Codex/2026-11-18/linkedin')
PYTHON = '/Users/lighbe/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3'
RENDER = BASE / 'work/application-documents/render.py'
INFLIGHT = set()
LOCK = threading.Lock()

class Text(HTMLParser):
    def __init__(self):
        super().__init__(); self.skip=0; self.parts=[]
    def handle_starttag(self, tag, attrs):
        if tag in ('script','style'): self.skip+=1
    def handle_endtag(self, tag):
        if tag in ('script','style'): self.skip=max(0,self.skip-1)
    def handle_data(self, data):
        if not self.skip: self.parts.append(data)

def read(url):
    parsed=urllib.parse.urlsplit(url)
    if parsed.scheme!='https' or not parsed.hostname or parsed.username:
        raise ValueError('Public HTTPS job URL required')
    import ipaddress, socket
    for info in socket.getaddrinfo(parsed.hostname,443,type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(info[4][0]).is_global: raise ValueError('Public address required')
    req=urllib.request.Request(url,headers={'User-Agent':'Mozilla/5.0'})
    with urllib.request.urlopen(req,timeout=25) as response:
        data=response.read(3_000_001)
        if len(data)>3_000_000: raise ValueError('Job page too large')
        return data.decode('utf-8',errors='replace')

def description(job):
    from job_description import get
    return get(job, read)

def send_pdf(config,path):
    boundary='docs-'+uuid.uuid4().hex
    name=path.name.replace('"','')
    body=('--'+boundary+'\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n'+str(config['chat_id'])+'\r\n--'+boundary+'\r\nContent-Disposition: form-data; name="document"; filename="'+name+'"\r\nContent-Type: application/pdf\r\n\r\n').encode()+path.read_bytes()+('\r\n--'+boundary+'--\r\n').encode()
    request=urllib.request.Request('https://api.telegram.org/bot'+config['token']+'/sendDocument',data=body,headers={'Content-Type':'multipart/form-data; boundary='+boundary})
    with urllib.request.urlopen(request,timeout=45) as response: result=json.load(response)
    if not result.get('ok'): raise RuntimeError('Document delivery rejected')
    return result['result']['message_id']

def prepare(job,out,kind="cv"):
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    job=dict(job,description=description(job))
    inp=out/'job.json';inp.write_text(json.dumps(job,ensure_ascii=True))
    result=subprocess.run([PYTHON,str(RENDER),str(inp),str(out),"--kind",kind],capture_output=True,text=True,timeout=60)
    if result.returncode: raise RuntimeError('PDF preparation failed')
    manifest=json.loads((out/'manifest.json').read_text())
    if len(manifest['files'])!=1: raise RuntimeError('Single document expected')
    for filename in manifest['files']:
        p=Path(filename).resolve()
        if p.parent!=out.resolve() or p.suffix!='.pdf' or not p.exists(): raise ValueError('Invalid generated file')
    return manifest

def card_metrics(job, facts=None):
    jd = job.get('description', '')
    if len(jd.strip()) < 300:
        state = job.get('description_status', '')
        reason = ('Объявление недоступно или закрыто, полное описание не сохранено.' if state == 'closed'
                  else 'Полное описание не удалось загрузить с сайта.' if state == 'unavailable'
                  else 'Полное описание вакансии ещё не загружено.')
        return '\n\n📊 ATS-ориентир CV: ' + reason + '\nЭто не 0% соответствия; для процента нужны требования вакансии.'
    try:
        if facts is None:
            from matching import SOURCE
            facts = json.loads(SOURCE.read_text())
        from cv_scoring import score
        m=score(job, facts)
    except (OSError, ValueError, KeyError, TypeError):
        return '\n\n📊 ATS-ориентир CV: не удалось прочитать профиль CV.\nОписание вакансии есть; требуется восстановить доступ к CV, а не прислать описание заново.'
    if not m:
        return '\n\n📊 ATS-ориентир CV: в описании нет терминов, которые умеет проверять текущая методика.\nЧисловая оценка не рассчитана; это не 0% соответствия.'
    return ('\n\n📊 ATS-ориентир CV: '+str(round(m['percent']))+'% ('+str(len(m['supported']))+'/'+str(len(m['terms']))+')'
            +'\nНе подтверждены: '+(', '.join(m['missing'][:8]) or 'нет среди проверенных терминов')
            + ('\nCV: ' + str(facts['source_version']) if facts.get('source_version') else '')
            + ('\nМало проверяемых терминов: прочие требования этим процентом не оценены.' if len(m['terms']) < 5 else '')
            +'\nЛокальное покрытие терминов; не оценка ATS работодателя.')


def quality(manifest, kind):
    m=manifest['metrics']; terms=m['terms_in_jd']
    before=percent(m['before'],terms); after=percent(m['after'] if kind=='cv' else m['cover'],terms)
    if after is None:
        return False, 'Недостаточно данных для оценки. Файл не отправлен.'
    threshold=90 if kind=='cv' else 70
    if after < threshold:
        return False, ('Порог '+str(threshold)+'% не достигнут: '+str(round(after,1))+'%. '
                       +'Не подтверждено исходным CV: '+(', '.join(m['unconfirmed']) or 'нужна проверка формулировок')
                       +'. Не буду добавлять выдуманный опыт. Файл не отправлен; нужны подтверждённые сведения о недостающих навыках.')
    if kind=='cv' and after <= before and len(m['summary_after']) <= len(m['summary_before']):
        return False, 'CV уже покрывает '+str(round(before,1))+'% проверенных терминов. Измеримого улучшения не получилось — повторный файл не отправляю.'
    return True, ''


def metrics_message(manifest):
    m=manifest['metrics'];n=len(m['terms_in_jd']);kind=manifest.get('kind','cv')
    def value(key):
        return str(round(100*len(m[key])/n,1))+'%' if n else 'нет оценки'
    if kind=='cover':
        result='Cover letter: '+value('cover')+' · порог 70%'
    else:
        result='CV: '+value('before')+' → '+value('after')+' · порог 90%'
        result+='\nТермины в Profile: '+str(len(m['summary_before']))+' → '+str(len(m['summary_after']))
        if m['before']==m['after']:
            result+='\nОбщее покрытие не выросло; изменены акценты в Profile и порядок релевантных пунктов.'
    return ('📊 '+result+'\nНе подтверждено: '+(', '.join(m['unconfirmed']) or 'нет среди проверенных терминов')
            +'\nМетод: покрытие терминов из описания вакансии. Это не оценка ATS работодателя и не вероятность найма.'
            +'\nПроверь PDF перед отправкой работодателю.')


def request(bot, config, sender, row, kind='cv'):
    if kind not in ('cv','cover'): raise ValueError('Unknown document kind')
    jid=row['id'];job=json.loads(row['data']);key=(jid,kind)
    with LOCK:
        if key in INFLIGHT:
            sender(config['token'],'sendMessage',chat_id=config['chat_id'],text='Этот документ уже готовится.')
            return
        INFLIGHT.add(key)
    label='CV' if kind=='cv' else 'cover letter'
    try:
        sender(config['token'],'sendMessage',chat_id=config['chat_id'],text='Готовлю '+label+' на английском и проверяю порог '+('90%' if kind=='cv' else '70%')+'.')
    except Exception:
        with LOCK: INFLIGHT.discard(key)
        raise
    def run():
        try:
            folder=BASE/'outputs/application-documents'/jid/kind
            folder.mkdir(parents=True,exist_ok=True)
            with (folder/'.lock').open('a') as lock:
                try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError: return
                manifest=prepare(job,folder,kind)
                ok,reason=quality(manifest,kind)
                if not ok:
                    sender(config['token'],'sendMessage',chat_id=config['chat_id'],text=reason)
                    return
                receipts=[send_pdf(config,Path(filename)) for filename in manifest['files']]
                (folder/'delivery.json').write_text(json.dumps({'message_ids':receipts}))
            sender(config['token'],'sendMessage',chat_id=config['chat_id'],text=metrics_message(manifest))
        except Exception as error:
            print('Application document failed:',type(error).__name__,flush=True)
            sender(config['token'],'sendMessage',chat_id=config['chat_id'],text='Не удалось подготовить или доставить '+label+'. Полное описание может быть недоступно. Пришли текст вакансии в чат Codex — проверю причину.')
        finally:
            with LOCK: INFLIGHT.discard(key)
    threading.Thread(target=run,name='application-'+kind,daemon=True).start()
