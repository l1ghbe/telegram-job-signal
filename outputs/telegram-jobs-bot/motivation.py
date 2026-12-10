"""Draft motivation from a saved job and verified CV; no employer contact."""
import json
import re

def build(job):
    import application_docs
    from matching import SOURCE, assess, mentioned
    jd=application_docs.description(job)
    facts=json.loads(SOURCE.read_text())
    m=assess(jd,facts)
    if not m:
        raise ValueError('Insufficient job description')
    text=jd.lower()
    themes=[]
    if re.search(r'ai.driven decisions|non.technical users|making.*ai.*legible',text):
        themes.append('making AI-driven information clear and actionable for people who are not technical specialists')
    if re.search(r'real.time|complex state|large datasets|data.heavy',text):
        themes.append('building intuitive interfaces around complex data and state')
    if re.search(r'design system|component librar|reusable component',text):
        themes.append('developing reusable components that improve consistency across the product')
    if re.search(r'payment|fintech|financial',text):
        themes.append('building reliable user experiences for financial products where clarity and trust matter')
    if not themes:
        themes=['turning product requirements into accessible, reliable web experiences']
    skills=[t for t in m['supported'] if t in ('React','Angular','TypeScript','Next.js','RxJS','JavaScript')][:3]
    opening="I'm interested in "+job['company']+" because the role focuses on "+themes[0]+"."
    middle=("My background"+(" in "+", ".join(skills) if skills else " in web development")
            +" and delivering production web applications is a strong match for this work.")
    closing="I'd like to help build a product that makes complex workflows easier to understand and use."
    sentences=[opening,middle,closing]
    result=" ".join(sentences)
    while len(result)>600 and len(sentences)>1:
        sentences.pop();result=" ".join(sentences)
    return result

def request(bot,config,sender,row):
    def run():
        try:
            job=json.loads(row['data'])
            text=build(job)
        except Exception as error:
            print('Motivation draft failed:',type(error).__name__,flush=True)
            text='Для точного ответа нужно полное описание вакансии. Пришли его в чат Codex.'
        sender(config['token'],'sendMessage',chat_id=config['chat_id'],text=text)
    import threading
    threading.Thread(target=run,name='job-motivation',daemon=True).start()
