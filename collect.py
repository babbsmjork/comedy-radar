"""Comedy Radar: initial SeatEngine venue collector. Run from repository root."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

SOURCES = {
    'magoobys': 'https://www.magoobysjokehouse.com/events',
    'loft': 'https://www.dccomedyloft.com/events',
}
ET = ZoneInfo('America/New_York')
UA = 'ComedyRadarPersonalCalendar/1.0'
DATE = re.compile(r'\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[,\s]+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(\d{1,2})[,]?\s+(20\d{2})\b', re.I)
TIME = re.compile(r'\b\d{1,2}:\d{2}\s*[AP]M\b', re.I)
EXCLUDE = re.compile(r'\b(?:open\s*mic|new talent|comedian of the year|comedy school|murder mystery|jazz|concert|karaoke|magic show|trivia|podcast|improv jam|showcase|comedy competition|comedy contest|back outside comedy show|yolks on you|idiot.s guide to wine|comedy brunch)\b', re.I)
COMEDY = re.compile(r'\b(?:stand[\s-]*up|comedian|comic|comedy)\b', re.I)

def get(url):
    session = requests.Session()
    session.headers['User-Agent'] = UA
    parts = urlsplit(url)
    robots_url = f'{parts.scheme}://{parts.netloc}/robots.txt'
    response = session.get(robots_url, timeout=25)
    if response.status_code not in (404, 410):
        response.raise_for_status()
        rp = RobotFileParser()
        rp.parse(response.text.splitlines())
        if not rp.can_fetch(UA, url):
            raise RuntimeError('Calendar access disallowed by robots.txt')
    response = session.get(url, timeout=45)
    response.raise_for_status()
    return response.text


def parse_seatengine(html, url, venue, today):
    soup = BeautifulSoup(html, 'html.parser')
    # Event links are numeric /events/ IDs in the venue's upcoming-events page.
    headings = []
    for h in soup.find_all(['h2', 'h3', 'h4']):
        a = h.find('a', href=True)
        if a and re.fullmatch(r'/events/\d+/?', urlsplit(urljoin(url, a['href'])).path):
            headings.append((h, a))
    if not headings:
        raise RuntimeError('No recognizable event headings; check calendar layout')
    # Match by tag identity rather than structural equality.
    boundaries = {id(h) for h, _ in headings}
    rows = []
    dated = 0
    for h, a in headings:
        title = ' '.join(a.stripped_strings)
        dates = set()
        current = None
        shows = set()
        content = []
        for node in h.next_elements:
            if id(node) != id(h) and id(node) in boundaries:
                break
            if getattr(node, 'name', None) in ('script', 'style'):
                continue
            if getattr(node, 'name', None) in ('h6', 'h5', 'time'):
                s = node.get_text(' ', strip=True)
                m = DATE.search(s)
                if m:
                    current = datetime.strptime(' '.join(m.groups()), '%b %d %Y').date().isoformat()
                    dates.add(current)
                    for t in TIME.findall(s):
                        if current >= today:
                            shows.add((current, t.upper()))
            if getattr(node, 'name', None) == 'a' and current:
                s = node.get_text(' ', strip=True)
                if current >= today and TIME.fullmatch(s):
                    shows.add((current, s.upper()))
            if isinstance(node, str) and node.parent.name not in ('script', 'style'):
                content.append(str(node))
        if dates:
            dated += 1
        future = sorted(d for d in dates if d >= today)
        if not title or not future or EXCLUDE.search(title):
            continue
        text = ' '.join(content)
        # Magooby's explicitly labels show type; the Loft supplies performer bios.
        if venue == 'magoobys':
            if not re.search(r'Show Type\s*:\s*Stand[\s-]*Up', text, re.I):
                continue
        elif not COMEDY.search(text):
            continue
        # Retain named solo acts (including single-word stage names) and named bills.
        if re.search(r'\b(?:comedy night|comedy show|comedy club|comedy festival)\b', title, re.I) and not re.search(r'\b(?:with|featuring|presents|starring)\b|:', title, re.I):
            continue
        if title.isupper() and len(title) > 3:
            title = title.title()
        # Only publish actual dates, not inferred showtimes or ticket prices.
        rows.append({'venue': venue, 'title': title, 'performer': title,
                     'date': future[0], 'end_date': future[-1],
                     'url': urljoin(url, a['href']),
                     'showtimes': [], 'id': f'{venue}:{urlsplit(urljoin(url,a["href"])).path}'})
    if not dated:
        raise RuntimeError('Event headings found, but no show dates parsed')
    if not rows:
        raise RuntimeError('No eligible upcoming listings parsed; retaining prior results')
    return list({r['id']: r for r in rows}.values())


def main():
    path = Path('events.json')
    old = json.loads(path.read_text()) if path.exists() else {'events': [], 'sources': {}}
    now = datetime.now(timezone.utc).isoformat()
    today = datetime.now(ET).date().isoformat()
    prior = {r.get('id'): r for r in old['events']}
    events = [r for r in old['events'] if r.get('end_date', r['date']) >= today]
    status = dict(old.get('sources', {}))
    for venue, url in SOURCES.items():
        try:
            rows = parse_seatengine(get(url), url, venue, today)
            for row in rows:
                row['first_seen'] = prior.get(row['id'], {}).get('first_seen', now)
            events = [r for r in events if r['venue'] != venue] + rows
            status[venue] = {'last_success': now, 'count': len(rows)}
            print(f'{venue}: {len(rows)} listings', flush=True)
        except Exception as exc:
            status[venue] = {**status.get(venue, {}), 'error': str(exc)[:250]}
            print(f'{venue}: FAILED: {exc}', flush=True)
    events.sort(key=lambda r: (r['date'], r['title'], r['venue']))
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps({'updated_at': now, 'sources': status, 'events': events}, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    tmp.replace(path)

if __name__ == '__main__':
    main()
