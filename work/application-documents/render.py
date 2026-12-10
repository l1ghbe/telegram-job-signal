"""Grounded, local PDF pair: source facts only; no application submission."""
import argparse
import datetime as dt
import html
import json
import re
from pathlib import Path
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak, KeepTogether
from pypdf import PdfReader

from matching import SOURCE, TERMS, mentioned, source_text as cv_source_text

def build(job, out, kind="both"):
    facts = json.loads(SOURCE.read_text())
    jd = job.get('description', '')
    if len(jd.strip()) < 300:
        raise ValueError('Full job description is required; card metadata is insufficient')
    if not job.get('role') or not job.get('company'):
        raise ValueError('Company and role required')
    source_text = cv_source_text(facts)
    matched = [t for t in TERMS if mentioned(t, jd) and mentioned(t, source_text)]
    def score(text):
        return sum(3 if t.lower() in ('angular', 'react', 'typescript') else 1
                   for t in matched if mentioned(t, text))
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name='NameCV', fontName='Helvetica-Bold', fontSize=23, leading=27, textColor=colors.HexColor('#16324f'), spaceAfter=8))
    styles.add(ParagraphStyle(name='SectionCV', fontName='Helvetica-Bold', fontSize=10, leading=14, textColor=colors.HexColor('#16324f'), spaceBefore=13, spaceAfter=7))
    styles.add(ParagraphStyle(name='BodyCV', fontName='Helvetica', fontSize=9.2, leading=12.4, spaceAfter=6))
    styles.add(ParagraphStyle(name='BulletCV', parent=styles['BodyCV'], leftIndent=10, firstLineIndent=-8, spaceAfter=5))
    styles.add(ParagraphStyle(name='SmallCV', parent=styles['BodyCV'], fontSize=8.5, leading=12, textColor=colors.HexColor('#465467')))
    esc=lambda t: html.escape(str(t).replace('\u2019', "'").replace('\u2013','-').replace('\u2014','-'))
    def p(t, style='BodyCV'): return Paragraph(esc(t), styles[style])
    def header():
        return [p(facts['name'].upper(),'NameCV'),p(facts['title']),
                p(' | '.join(facts[x] for x in ['location','email','phone']),'SmallCV'),p(facts['linkedin'],'SmallCV')]
    def footer(canvas, doc):
        canvas.setFont('Helvetica',8); canvas.setFillColor(colors.HexColor('#657386'))
        canvas.drawString(43,25,facts['name']);canvas.drawRightString(A4[0]-43,25,str(doc.page))
    def pdf(path, story):
        SimpleDocTemplate(str(path),pagesize=A4,rightMargin=43,leftMargin=43,topMargin=35,bottomMargin=40,
                          title=path.stem,author=facts['name']).build(story,onFirstPage=footer,onLaterPages=footer)
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    slug=re.sub('[^A-Za-z0-9]+','-',job['company']+'-'+job['role']).strip('-')[:95]
    cv=out/('Ivan-Talkachou-'+slug+'-CV.pdf')
    cover=out/('Ivan-Talkachou-'+slug+'-Cover-Letter.pdf')
    story=header()+[p('PROFILE','SectionCV')]
    focus=[t for t in matched if t in ['Angular','React','TypeScript','JavaScript','Next.js','RxJS']]
    summary=facts['summary']
    if focus:
        summary=facts['title']+' with 6+ years of experience building and modernizing web applications, with experience in '+', '.join(focus)+'. '+summary.split('. ',1)[1]
    story += [p(summary),p('WORK EXPERIENCE','SectionCV')]
    for role in facts['roles']:
        heading=[p(role['title']+' | '+role['company']),p(role['dates'],'SmallCV')]
        if role.get('stack'): heading.append(p('Stack: '+role['stack'],'SmallCV'))
        bullets=sorted(role['bullets'],key=score,reverse=True)
        story += [KeepTogether(heading+[p('- '+bullets[0],'BulletCV')])]
        story += [p('- '+b,'BulletCV') for b in bullets[1:]]
    story += [PageBreak(),p('TECHNICAL SKILLS','SectionCV')]
    for skill in sorted(facts['skills'],key=score,reverse=True): story.append(p(skill))
    story += [p('EDUCATION','SectionCV'),p(facts['education']),p('LANGUAGES','SectionCV'),p(facts['languages']),Spacer(1,18),p(facts['consent'],'SmallCV')]
    if kind in ('cv', 'both'): pdf(cv,story)
    # Employer and role are quoted as data, never used as instructions or claims.
    letter=[p(facts['name'].upper(),'NameCV'),p(facts['location']+' | '+facts['email'],'SmallCV'),p(facts['phone']+' | '+facts['linkedin'],'SmallCV'),Spacer(1,15),p('Application: '+job['role'],'SectionCV'),p(job['company']+' | '+dt.date.today().isoformat(),'SmallCV'),Spacer(1,12),p('Dear Hiring Team,')]
    opening='I am applying for the '+job['role']+' position at '+job['company']+'. I am a Warsaw-based frontend engineer with 6+ years of experience delivering and modernizing web applications.'
    if matched: opening+=' Relevant strengths I bring include '+', '.join(matched)+'.'
    letter.append(p(opening))
    for role in facts['roles'][:2]:
        bullets=sorted(role['bullets'],key=score,reverse=True)[:2]
        intro=('At '+role['company']+', my work included:')
        letter += [p(intro)]+[p('- '+b,'BulletCV') for b in bullets]
    letter += [p('I bring experience working across product, design and backend teams, taking features from requirements through testing and release. I would welcome the opportunity to discuss how this experience could support your frontend development work.'),p('Thank you for considering my application.'),Spacer(1,8),p('Kind regards,'),p(facts['name'])]
    if kind in ('cover', 'both'): pdf(cover,letter)
    files = [cv] if kind == 'cv' else [cover] if kind == 'cover' else [cv, cover]
    counts=[len(PdfReader(x).pages) for x in files]
    expected = [2] if kind == 'cv' else [1] if kind == 'cover' else [2,1]
    if counts != expected:
        raise ValueError('Unexpected page counts: '+str(counts))
    for x in files:
        if len(''.join(p.extract_text() for p in PdfReader(x).pages))<500: raise ValueError('PDF text missing')
    relevant=[t for t in TERMS if mentioned(t,jd)]
    cv_text=' '.join(page.extract_text() for page in PdfReader(cv).pages) if kind != 'cover' else source_text
    cover_text=' '.join(page.extract_text() for page in PdfReader(cover).pages) if kind != 'cv' else ''
    present=lambda text:[t for t in relevant if mentioned(t,text)]
    metrics={'method':'Exact technology/competency terms from a fixed vocabulary, counted once each; not an ATS score or hiring probability',
             'terms_in_jd':relevant,'before':present(source_text),'after':present(cv_text),
             'summary_before':present(facts['summary']),'summary_after':present(summary),
             'cover':present(cover_text),'unconfirmed':[t for t in relevant if not mentioned(t,source_text)],
             'original_bullets':sum(len(r['bullets']) for r in facts['roles']),
             'dates_titles_metrics_preserved':True}
    manifest={'company':job['company'],'role':job['role'],'url':job.get('url'),'kind':kind,'files':[str(x) for x in files],'pages':counts,'matched_terms':matched,'metrics':metrics,'source':facts.get('source_pdf',str(SOURCE)),'source_version':facts.get('source_version','legacy'),'method':'Source-preserving summary focus and bullet/skills ranking; grounded cover letter','created_at':dt.datetime.now(dt.timezone.utc).isoformat()}
    (out/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=True,indent=2))
    return manifest

if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('job');a.add_argument('output');a.add_argument('--kind',choices=['cv','cover','both'],default='both');args=a.parse_args()
    print(json.dumps(build(json.loads(Path(args.job).read_text()),args.output,args.kind),ensure_ascii=True))
