"""Transparent local keyword coverage, never an employer ATS result."""
import json
import re
from pathlib import Path

LOCAL_SOURCE = Path(__file__).parent / '.owner-cv-source.json'
SOURCE = LOCAL_SOURCE if LOCAL_SOURCE.exists() else Path('/Users/lighbe/Documents/Codex/2026-11-18/linkedin/work/career-ops/config/application-source.json')
TERMS = ['Angular','React','TypeScript','JavaScript','Next.js','RxJS','Node.js','GraphQL','REST','Jest','Cypress','microfrontends','accessibility','WCAG','performance','testing','mentoring','AI','Nx','Java','Spring Boot','HTML','CSS','SCSS','Signals','Figma','Redux','NgRx','Playwright','Docker','Kubernetes','AWS','Azure','PostgreSQL','MongoDB','Vue','Svelte','Tailwind','Storybook','Git','CI/CD']

def mentioned(term, text):
    aliases = {'Next.js': r'next\.?js', 'Node.js': r'node\.?js', 'microfrontends': r'micro[ -]?frontends?', 'testing': r'test(?:ing|s)?', 'accessibility': r'accessib(?:ility|le)|WCAG', 'mentoring': r'mentor(?:ing)?'}
    return bool(re.search(r'(?<!\w)(?:' + aliases.get(term, re.escape(term)) + r')(?!\w)', text, re.I))

def source_text(facts):
    # Only content that appears in the source CV, not JSON keys or metadata.
    return '\n'.join([facts['summary'], *facts['skills'], *[r.get('stack','') for r in facts['roles']], *[b for r in facts['roles'] for b in r['bullets']]])

def percent(items, total):
    return 100 * len(items) / len(total) if total else None

def assess(jd, facts=None):
    if len(jd.strip()) < 300:
        return None
    facts = facts or json.loads(SOURCE.read_text())
    terms = [t for t in TERMS if mentioned(t, jd)]
    if not terms:
        return None
    supported = [t for t in terms if mentioned(t, source_text(facts))]
    return {'terms':terms, 'supported':supported, 'missing':[t for t in terms if t not in supported], 'percent':percent(supported, terms)}
