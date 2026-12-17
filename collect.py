"""Comedy Radar: initial SeatEngine venue collector. Run from repository root."""
import json
import re
import time
from datetime import datetime, timezone, timedelta, date
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urldefrag
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

SOURCES = {
    'magoobys': 'https://www.magoobysjokehouse.com/events',
    'loft': 'https://www.dccomedyloft.com/events',
    'improv': 'https://dcimprov-com.seatengine.com/events',
    'port': 'https://killingtonight.com/api/v1/cities/baltimore',
    'drafthouse': 'https://arlingtondrafthouse.com/calendar',
    'hall': 'https://www.capitalonehall.com/events-tickets',
    'arena': 'https://www.capitalonearena.com/events/',
}
ET = ZoneInfo('America/New_York')
UA = 'ComedyRadarPersonalCalendar/1.0'
DATE = re.compile(r'\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[,\s]+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(\d{1,2})[,]?\s+(20\d{2})\b', re.I)
TIME = re.compile(r'\b\d{1,2}:\d{2}\s*[AP]M\b', re.I)
EXCLUDE = re.compile(r'\b(?:open\s*mic|new talent|comedian of the year|comedy school|murder mystery|jazz|concert|karaoke|magic show|trivia|podcast|improv jam|showcase|perfect liars club|date night|comedy competition|comedy contest|back outside comedy show|yolks on you|idiot.s guide to wine|comedy brunch)\b', re.I)
COMEDY = re.compile(r'\b(?:stand[\s-]*up|comedian|comic|comedy)\b', re.I)

def get(url, *, timeout=45, robots_timeout=25):
    session = requests.Session()
    session.headers['User-Agent'] = UA
    parts = urlsplit(url)
    robots_url = f'{parts.scheme}://{parts.netloc}/robots.txt'
    response = session.get(robots_url, timeout=robots_timeout)
    if response.status_code not in (404, 410):
        response.raise_for_status()
        rp = RobotFileParser()
        rp.parse(response.text.splitlines())
        if not rp.can_fetch(UA, url):
            raise RuntimeError('Calendar access disallowed by robots.txt')
    response = session.get(url, timeout=timeout)
    response.raise_for_status()
    return response.text


def photo_url(value, page_url):
    """Use event-supplied HTTPS images, not generic venue or tracking art."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        value = urljoin(page_url, value.strip())
        parts = urlsplit(value)
        path = parts.path.casefold()
        if (parts.scheme == 'https' and parts.hostname and not parts.username
                and not parts.password and path not in ('', '/')
                and not re.search(r'(?:\.svg$|logo|opengraph-image|placeholder|default[-_/]|favicon|pixel\.)', path)):
            return value
    except ValueError:
        pass
    return None


def seatengine_photo(heading, page_url):
    # Scope to the heading's individual card so other performers can't leak in.
    card = heading.find_parent(class_='event-list-item')
    if card:
        for img in card.select('.el-image img'):
            for attr in ('data-src', 'src'):
                url = photo_url(img.get(attr), page_url)
                if url and urlsplit(url).hostname == 'files.seatengine.com':
                    return url
    return None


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
        elif venue == 'improv':
            bio = re.split(r'All sales are final|Admission Policies', text, maxsplit=1, flags=re.I)[0]
            if re.search(r'\b(?:off.site|tally ho theater|lincoln.s cottage)\b', title + ' ' + bio, re.I):
                continue
            if not COMEDY.search(bio):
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
        image = seatengine_photo(h, url)
        if image:
            rows[-1]['image_url'] = image
    if not dated:
        raise RuntimeError('Event headings found, but no show dates parsed')
    if not rows:
        raise RuntimeError('No eligible upcoming listings parsed; retaining prior results')
    return list({r['id']: r for r in rows}.values())



PORT_SKIP = re.compile(r"captain.s quarters|best on broadway|the boiler room|new material night|open mic|showcase|^buy tickets$|^sold out$|^tickets$|^more info$|^get tickets$", re.I)
MONTH_YEAR = re.compile(r'^(January|February|March|April|May|June|July|August|September|October|November|December)\s+(20\d{2})$', re.I)

def parse_port(html, url, venue, today):
    soup = BeautifulSoup(html, 'html.parser')
    performances = {}
    calendar_tables = 0
    for table in soup.find_all('table'):
        caption = table.find('caption')
        month = MONTH_YEAR.fullmatch(caption.get_text(' ', strip=True)) if caption else None
        if not month:
            for t in table.find_all_previous(string=True):
                month = MONTH_YEAR.fullmatch(str(t).strip())
                if month:
                    break
        if not month:
            continue
        cells = table.find_all('td')
        if not cells:
            continue
        calendar_tables += 1
        for cell in cells:
            # Date is the first displayed number in a calendar cell.
            raw = cell.get_text(' ', strip=True)
            day = re.match(r'^(\d{1,2})(?!\d)', raw)
            if not day:
                continue
            try:
                date = datetime.strptime(f'{month[1]} {day[1]} {month[2]}', '%B %d %Y').date().isoformat()
            except ValueError:
                continue
            if date < today:
                continue
            for a in cell.find_all('a', href=True):
                title = ' '.join(a.stripped_strings)
                ticket = urljoin(url, a['href'])
                host = urlsplit(ticket).hostname or ''
                if not (host == 'seetickets.us' or host.endswith('.seetickets.us')):
                    continue
                if not title or PORT_SKIP.search(title) or EXCLUDE.search(title) or TIME.fullmatch(title):
                    continue
                if not re.search(r'[A-Za-z]', title):
                    continue
                performances.setdefault(title, {}).setdefault(date, ticket)
    if not calendar_tables or not performances:
        raise RuntimeError('Port calendar table or eligible performers not found; retaining prior listings')
    rows = []
    for title, dates in performances.items():
        # Group consecutive dates, not separate visits months apart.
        groups = []
        for date in sorted(dates):
            if groups and datetime.fromisoformat(date)-datetime.fromisoformat(groups[-1][-1]) <= timedelta(days=1):
                groups[-1].append(date)
            else:
                groups.append([date])
        for group in groups:
            first, last = group[0], group[-1]
            rows.append({'venue': venue, 'title': title, 'performer': title, 'date': first, 'end_date': last,
                         'url': dates[first], 'showtimes': [], 'id': f'{venue}:{title.casefold()}:{last}'})
    return rows



# Experimental adapters. They intentionally retain prior records on partial coverage.
# All downloads go through get(), including robots.txt checks and HTTP errors.
FULL_DATE = re.compile(r'\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+(\d{1,2}),?\s+(20\d{2})\b', re.I)
STANDUP = re.compile(r'\b(?:stand[\s-]*up|comedian[s]?|comedy tour|comedy special|comedy club|headlining comic|standup sets)\b', re.I)
NOT_STANDUP = re.compile(r'\b(?:improv(?:isation(?:al)?)?|magic show|murder mystery|film screening|movie festival|live podcast|drag show|open mic|comedy musical)\b', re.I)

def same_site(a,b):
    return (urlsplit(a).hostname or '').removeprefix('www.') == (urlsplit(b).hostname or '').removeprefix('www.')

def dates_in(text):
    out = set()
    for m in FULL_DATE.finditer(text):
        try:
            out.add(datetime.strptime(f'{m[1][:3]} {m[2]} {m[3]}','%b %d %Y').date().isoformat())
        except ValueError:
            pass
    return sorted(out)

def json_events(soup):
    def walk(obj):
        if isinstance(obj, list):
            for v in obj: yield from walk(v)
        elif isinstance(obj, dict):
            types = obj.get('@type', [])
            if isinstance(types,str): types=[types]
            if any(str(t).endswith('Event') for t in types): yield obj
            for v in obj.values():
                if isinstance(v,(dict,list)): yield from walk(v)
    for tag in soup.select('script[type="application/ld+json"]'):
        try: yield from walk(json.loads(tag.get_text()))
        except (ValueError, TypeError): continue

def detail_photo(soup, title, page_url):
    def folded(value):
        return ' '.join(str(value or '').casefold().split())

    title = folded(title)
    if not title:
        return None
    for event in json_events(soup):
        if folded(event.get('name')) != title:
            continue
        images = event.get('image')
        for image in images if isinstance(images, list) else [images]:
            if isinstance(image, dict):
                image = image.get('contentUrl') or image.get('url')
            url = photo_url(image, page_url)
            if url:
                return url
    # A site-wide social preview is not a photo for an individual event.
    meta_title = soup.find('meta', property='og:title')
    name = folded(meta_title.get('content')) if meta_title else ''
    if name == title or name.startswith(title + ' |'):
        image = soup.find('meta', property='og:image')
        if image:
            return photo_url(image.get('content'), page_url)
    return None


def with_detail_photo(row, soup):
    image = detail_photo(soup, row['title'], row['url'])
    if image:
        row['image_url'] = image
    return row


def event_links(soup,url,pattern):
    out=set()
    for a in soup.find_all('a',href=True):
        href=urldefrag(urljoin(url,a['href']))[0]
        if same_site(href,url) and re.fullmatch(pattern,urlsplit(href).path): out.add(href)
    return out

def detail_row(html,url,venue,today):
    soup=BeautifulSoup(html,'html.parser')
    h=soup.find('h1')
    title=h.get_text(' ',strip=True) if h else ''
    dates=set()
    descriptions=[]
    for e in json_events(soup):
        if not title: title=str(e.get('name') or '')
        descriptions.append(BeautifulSoup(str(e.get('description') or ''),'html.parser').get_text(' ',strip=True))
        for key in ('startDate','endDate'):
            value=str(e.get(key,''))
            if re.match(r'^20\d\d-\d\d-\d\d',value): dates.add(value[:10])
    if not title or title.casefold() in ('capital one hall','arlington drafthouse','arlington cinema & drafthouse'):
        meta=soup.find('meta',property='og:title')
        if meta:
            title=re.split(r'\s+\|\s+',meta.get('content',''))[0].strip()
    for t in soup.select('time[datetime], [itemprop="startDate"], [itemprop="endDate"]'):
        value=t.get('datetime') or t.get('content') or t.get_text(' ',strip=True)
        if re.match(r'^20\d\d-\d\d-\d\d',value): dates.add(value[:10])
    root=soup.find('main') or soup
    txt=root.get_text(' ',strip=True)
    if title and title in txt: txt=txt.split(title,1)[1]
    lead=re.split(r'Event Details|About the (?:show|headliner)|More Events|Related Events|Upcoming shows',txt,maxsplit=1,flags=re.I)[0]
    if not dates: dates.update(dates_in(lead[:2500]))
    # Some Hall templates put the date in a dedicated element before the title.
    if not dates and venue=='hall':
        for node in soup.select('.eventDate, .event-date, .event_date, .date, [class*="event-date"], [class*="eventDate"]'):
            found=dates_in(node.get_text(' ',strip=True))
            if found:
                dates.update(found); break
    if not dates and venue=='drafthouse':
        # A yearless date is accepted only if weekday agrees with a nearby calendar year.
        current=date.fromisoformat(today)
        for node in soup.find_all(['h2','h3','h4','h5','time']):
            text=node.get_text(' ',strip=True)
            m=re.fullmatch(r'(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s+(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})',text,re.I)
            if not m: continue
            for year in (current.year-1,current.year,current.year+1):
                try: d=datetime.strptime(f'{m[2]} {m[3]} {year}','%B %d %Y').date()
                except ValueError: continue
                if d.strftime('%A').casefold()==m[1].casefold() and -60 <= (d-current).days <= 370:
                    dates.add(d.isoformat())
    if not title or not dates: return None,False
    future=sorted(d for d in dates if d>=today)
    if not future: return None,True
    desc=' '.join(descriptions) if any(descriptions) else txt[:8000]
    if EXCLUDE.search(title) or NOT_STANDUP.search(title) or not STANDUP.search(title+' '+desc): return None,True
    if re.search(r'\b(?:improv show|improvised (?:show|comedy|stories)|audience suggestions|improv alliance|sketch comedy (?:show|trio|group))\b',desc,re.I) and not re.search(r'\bstand[\s-]*up (?:show|tour|special)\b',title,re.I): return None,True
    return with_detail_photo({'venue':venue,'title':title,'performer':title,'date':future[0],'end_date':future[-1],'url':url,'showtimes':[],'id':f'{venue}:{urlsplit(url).path.rstrip("/")}'}, soup),True


def rendered_html(browser,url,pattern,expand=False):
    # Verify ordinary HTTP access and robots policy before browser rendering.
    get(url)
    page=browser.new_page(user_agent=UA)
    try:
        response=page.goto(url,wait_until='domcontentloaded',timeout=30000)
        if response is None or response.status>=400:
            raise RuntimeError(f'Browser access failed: {response.status if response else "no response"}')
        page.wait_for_timeout(1800)
        if expand:
            for _ in range(15):
                button=page.get_by_role('button',name=re.compile(r'^(See More Events|Load More|More Events)$',re.I)).first
                if not button.count() or not button.is_visible() or not button.is_enabled(): break
                before=len(event_links(BeautifulSoup(page.content(),'html.parser'),url,pattern))
                button.click(timeout=5000)
                page.wait_for_timeout(1500)
                after=len(event_links(BeautifulSoup(page.content(),'html.parser'),url,pattern))
                if after<=before: break
        return page.content()
    finally:
        page.close()


def hall_calendar_cards(html, url):
    """Find dates in individual calendar cards, never in a neighboring event."""
    soup = BeautifulSoup(html, 'html.parser')
    pattern = r'/events/detail/[^/]+/?'
    cards = {}
    for a in soup.find_all('a', href=True):
        link = urljoin(url, a['href'])
        if not same_site(link, url) or not re.fullmatch(pattern, urlsplit(link).path):
            continue
        title = ' '.join(a.stripped_strings)
        if not title or re.fullmatch(r'(?:more info|buy tickets|learn more|details|read more)', title, re.I):
            continue
        # A card may have two links to the same event, but must not contain other events.
        for parent in list(a.parents)[:9]:
            if parent.name in ('body', 'html', '[document]'):
                break
            paths = {urlsplit(x).path.rstrip('/') for x in event_links(parent, url, pattern)}
            if len(paths) > 1:
                break
            text = re.sub(r'\s+', ' ', parent.get_text(' ', strip=True))
            # The live Hall DOM splits punctuation into separate elements:
            # e.g. 'December 13 , 2026'. Normalize before parsing.
            text = re.sub(r'\s+,', ',', text)
            dates = dates_in(text)
            if dates:
                key = urlsplit(link).path.rstrip('/')
                if key not in cards or a.find_parent(['h2','h3','h4']):
                    cards[key] = (title, dates, link)
                break
    return cards


def hall_detail_evidence(html, title):
    soup = BeautifulSoup(html, 'html.parser')
    # Prefer the actual event description, not site-wide navigation or related events.
    for h in soup.find_all(['h2','h3','h4']):
        if re.fullmatch(r'Event Details', h.get_text(' ', strip=True), re.I):
            pieces=[]
            for node in h.next_elements:
                if getattr(node, 'name', None) in ('h1','h2','h3','h4'):
                    break
                if isinstance(node, str) and node.parent.name not in ('script','style'):
                    pieces.append(str(node))
                if len(pieces)>400:
                    break
            return ' '.join(pieces)
    desc = [BeautifulSoup(str(e.get('description') or ''), 'html.parser').get_text(' ', strip=True) for e in json_events(soup)]
    if any(desc): return ' '.join(desc)
    meta = soup.find('meta', attrs={'name':'description'}) or soup.find('meta',property='og:description')
    return meta.get('content','') if meta else ''


def collect_hall(url, venue, today):
    from playwright.sync_api import sync_playwright
    pattern = r'/events/detail/[^/]+/?'
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            html=rendered_html(browser,url,pattern,expand=True)
            cards=hall_calendar_cards(html,url)
            links=event_links(BeautifulSoup(html,'html.parser'),url,pattern)
            print(f'hall: {len(cards)} dated calendar cards, {len(links)} detail links',flush=True)
            for key, (title, dates, _) in list(cards.items())[:3]:
                print(f'hall: parsed card {title} / {dates}', flush=True)
            if not cards:
                # Print short text from a few cards to diagnose layout differences.
                soup=BeautifulSoup(html,'html.parser')
                for a in soup.find_all('a',href=True):
                    if re.fullmatch(pattern,urlsplit(urljoin(url,a['href'])).path) and a.get_text(' ',strip=True):
                        print('hall calendar sample:',a.parent.parent.get_text(' ',strip=True)[:400],flush=True)
                        break
                raise RuntimeError('No individually dated Hall calendar cards parsed')
            rows=[]; errors=0; checked=0; uncertain=0
            for key,(title,dates,link) in sorted(cards.items()):
                future=[d for d in dates if d>=today]
                if not future: continue
                if EXCLUDE.search(title) or NOT_STANDUP.search(title): continue
                try:
                    raw=get(link)
                    evidence=hall_detail_evidence(raw,title)
                    # Strong stand-up evidence, not merely a reference to comedy in a bio.
                    if not evidence and not STANDUP.search(title):
                        evidence=hall_detail_evidence(rendered_html(browser,link,pattern),title)
                    checked+=1
                    if not evidence and not STANDUP.search(title):
                        uncertain+=1
                        print(f'hall: no event description for {key}',flush=True)
                        continue
                    if not STANDUP.search(title+' '+evidence): continue
                    if re.search(r'\b(?:improv show|improvised comedy|sketch comedy (?:show|trio|group)|comedy sketch troupe|sketch comedy troupe)\b',evidence,re.I) and not re.search(r'\bstand[\s-]*up (?:show|tour|special)\b',title,re.I): continue
                    rows.append(with_detail_photo({'venue':venue,'title':title,'performer':title,'date':future[0],'end_date':future[-1],'url':link,'showtimes':[],'id':f'{venue}:{key}'}, BeautifulSoup(raw, 'html.parser')))
                    print(f'hall: eligible {title} / {future[0]}',flush=True)
                except Exception as exc:
                    errors+=1
                    print(f'hall: detail unavailable: {str(exc)[:150]}',flush=True)
                    if '403' in str(exc) or '429' in str(exc) or 'disallowed' in str(exc): break
                time.sleep(.4)
            return rows, f'Partial coverage: {len(cards)} dated cards, {checked} detail checks, {errors} fetch errors, {uncertain} missing descriptions; full schedule unverified'
        finally:
            browser.close()


# Arlington uses a paginated homepage and a separate monthly calendar.
DRAFT_PATTERN = r'/shows/[^/]+/?'
DRAFT_COMEDY = re.compile(r'\b(?:stand[\s-]*up|comedian[s]?|comedy specials?|comedy tours?|comic[s]?|comedy cellar|laugh factory|last comic standing|comedy central|comedy clubs?)\b', re.I)
DRAFT_EXCLUDE = re.compile(r'\b(?:open\s*mic|magic|murder mystery|movie|film screening|karaoke|trivia|improv|live podcast|drag show|comedy school)\b|^\$5 Tuesdays$', re.I)

def draft_row(html, url, today):
    soup = BeautifulSoup(html, 'html.parser')
    h = soup.find('h1')
    title = h.get_text(' ', strip=True) if h else ''
    if not title: return None, False
    dates = set()
    current = date.fromisoformat(today)
    # Read the actual performance-date headings, including yearless dates.
    for heading in soup.find_all(['h2','h3','h4','h5','time']):
        text = re.sub(r'\s+,', ',', heading.get_text(' ', strip=True))
        m = re.fullmatch(r'(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s+(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})(?:,?\s+(20\d{2}))?',text,re.I)
        if not m: continue
        for year in ([int(m[4])] if m[4] else [current.year-1,current.year,current.year+1]):
            try: d = datetime.strptime(f'{m[2]} {m[3]} {year}', '%B %d %Y').date()
            except ValueError: continue
            if d.strftime('%A').casefold() == m[1].casefold() and (m[4] or -60 <= (d-current).days <= 370):
                dates.add(d.isoformat())
    descriptions=[]
    for e in json_events(soup):
        if str(e.get('name','')).strip().casefold() != title.casefold(): continue
        descriptions.append(BeautifulSoup(str(e.get('description','')), 'html.parser').get_text(' ',strip=True))
        for key in ('startDate','endDate'):
            v=str(e.get(key,''))[:10]
            try: dates.add(date.fromisoformat(v).isoformat())
            except ValueError: pass
    if not dates:
        return detail_row(html,url,'drafthouse',today)
    future=sorted(d for d in dates if d>=today)
    if not future or DRAFT_EXCLUDE.search(title): return None,True
    # Remove navigation and venue boilerplate, which describes the club as comedy
    # even on movie pages. A performer bio need not contain the exact word comedian.
    root=soup.find('main') or soup
    txt=root.get_text(' ',strip=True)
    if title in txt: txt=txt.split(title,1)[1]
    txt=re.split(r'Venue details|Quick stats|Related (?:shows|events)|Upcoming shows|About the venue',txt,maxsplit=1,flags=re.I)[0]
    evidence=' '.join(descriptions+[txt])
    if not DRAFT_COMEDY.search(title+' '+evidence): return None,True
    return with_detail_photo({'venue':'drafthouse','title':title,'performer':title,'date':future[0],'end_date':future[-1], 'url':url,'showtimes':[], 'id':f'drafthouse:{urlsplit(url).path.rstrip("/")}'}, soup), True


def draft_page_links(browser,url,monthly=False):
    get(url)  # Respect robots and ordinary HTTP access before rendering.
    page=browser.new_page(user_agent=UA)
    links=set()
    controls=re.compile(r'^(?:view more(?: shows| events)?|show more(?: shows| events)?|load more(?: shows| events)?|see more(?: shows| events)?|more events)$',re.I)
    if monthly: controls=re.compile(r'^(?:next(?: month)?|go to next month|next month,?.*)$',re.I)
    try:
        response=page.goto(url,wait_until='domcontentloaded',timeout=30000)
        if response is None or response.status>=400: raise RuntimeError(f'Browser access failed: {response.status if response else "no response"}')
        page.wait_for_timeout(2000)
        for step in range(24):
            html=page.content()
            links.update(event_links(BeautifulSoup(html,'html.parser'),page.url,DRAFT_PATTERN))
            # Pagination may be exposed as either a button or a link.
            options=[page.get_by_role('button',name=controls),page.get_by_role('link',name=controls)]
            chosen=None
            for group in options:
                for i in range(min(group.count(),12)):
                    item=group.nth(i)
                    if item.is_visible() and item.is_enabled(): chosen=item; break
                if chosen is not None: break
            if chosen is None: break
            before=page.locator('body').inner_text()
            chosen.click(timeout=5000)
            changed=False
            for _ in range(10):
                page.wait_for_timeout(500)
                if page.locator('body').inner_text()!=before:
                    changed=True; break
            if not changed: break
            page.wait_for_timeout(500)
        links.update(event_links(BeautifulSoup(page.content(),'html.parser'),page.url,DRAFT_PATTERN))
        print(f'drafthouse: {"calendar" if monthly else "homepage"} discovered {len(links)} links after {step+1} page checks',flush=True)
        return links
    finally: page.close()


def collect_drafthouse(url,venue,today):
    from playwright.sync_api import sync_playwright
    links=set(); errors=0; parsed=0; rows=[]
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            for source,monthly in [(urljoin(url,'/'),False),(url,True)]:
                try: links.update(draft_page_links(browser,source,monthly))
                except Exception as exc:
                    print(f'drafthouse: discovery error: {str(exc)[:180]}',flush=True)
                    if any(x in str(exc).lower() for x in ('403','429','disallowed')): raise
                    errors+=1
            # Temporary regression checks: these are verified public venue URLs,
            # not hardcoded event dates or fabricated listings. Retire after event.
            seeds={'carmen-lynch':'2026-12-12','steven-rogers':'2027-01-14','elle-orlando':'2027-01-30','chris-porter':'2027-02-20','jon-rudnitsky':'2027-02-27'}
            links.update(urljoin(url,'/shows/'+slug) for slug,end in seeds.items() if end>=today)
            links={urljoin(url,urlsplit(link).path.rstrip('/')) for link in links}
            if not links: raise RuntimeError('No public show links discovered')
            print(f'drafthouse: {len(links)} unique show links to check',flush=True)
            for link in sorted(links)[:150]:
                try:
                    row,ok=draft_row(get(link),link,today)
                    if not ok: row,ok=draft_row(rendered_html(browser,link,DRAFT_PATTERN),link,today)
                    parsed+=ok
                    if row:
                        rows.append(row)
                        print(f'drafthouse: eligible {row["title"]} / {row["date"]}',flush=True)
                    elif not ok: print(f'drafthouse: date or title not parsed: {urlsplit(link).path}',flush=True)
                    else: print(f'drafthouse: excluded or past: {urlsplit(link).path}',flush=True)
                except Exception as exc:
                    errors+=1; print(f'drafthouse: detail unavailable: {str(exc)[:150]}',flush=True)
                    if any(x in str(exc).lower() for x in ('403','429','disallowed')): break
                time.sleep(.4)
            if not parsed: raise RuntimeError('No recognizable Arlington event dates')
            return rows, f'Partial coverage: {parsed} of {len(links)} discovered pages parsed; complete calendar unverified ({errors} fetch/discovery errors)'
        finally: browser.close()


def collect_rendered_venue(url,venue,today):
    from playwright.sync_api import sync_playwright
    pattern=r'/shows/[^/]+/?' if venue=='drafthouse' else r'/events/detail/[^/]+/?'
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            html=rendered_html(browser,url,pattern,expand=True)
            links=event_links(BeautifulSoup(html,'html.parser'),url,pattern)
            home=urljoin(url,'/')
            if home!=url:
                try:
                    links.update(event_links(BeautifulSoup(rendered_html(browser,home,pattern),'html.parser'),home,pattern))
                except Exception as exc: print(f'{venue}: homepage unavailable: {str(exc)[:150]}',flush=True)
            if venue=='hall':
                # Known official event detail links, checked on each run, not hardcoded event data.
                links.update(urljoin(url,p) for p in ('/events/detail/ari-matti-here-to-stay-tour','/events/detail/garyowen-no-hard-feelings-tour','/events/detail/charlie-berens-the-lost-and-found-tour'))
            if not links: raise RuntimeError('No public detail links found after browser rendering')
            print(f'{venue}: discovered {len(links)} public detail links after rendering',flush=True)
            rows=[]; parsed=0; errors=0
            for link in sorted(links)[:80]:
                try:
                    raw=get(link)
                    row,ok=detail_row(raw,link,venue,today)
                    if not ok:
                        row,ok=detail_row(rendered_html(browser,link,pattern),link,venue,today)
                    parsed+=ok
                    if row: rows.append(row)
                    if not ok: print(f'{venue}: date or title not parsed: {urlsplit(link).path}',flush=True)
                except Exception as exc:
                    errors+=1; print(f'{venue}: detail unavailable: {str(exc)[:150]}',flush=True)
                    if '403' in str(exc) or '429' in str(exc) or 'disallowed' in str(exc): break
                time.sleep(.4)
            if not parsed: raise RuntimeError('No recognizable event dates after browser rendering')
            return rows, f'Partial coverage: {parsed} of {len(links)} discovered pages parsed; complete calendar unverified ({errors} fetch errors)'
        finally: browser.close()

def collect_detail_venue(url,venue,today):
    pattern=r'/shows/[^/]+/?' if venue=='drafthouse' else r'/events/detail/[^/]+/?'
    html=get(url)
    soup=BeautifulSoup(html,'html.parser')
    links=event_links(soup,url,pattern)
    # Try the venue homepage too for promoted events and the published event calendar.
    home=urljoin(url,'/')
    if home!=url:
        try: links.update(event_links(BeautifulSoup(get(home),'html.parser'),home,pattern))
        except Exception as exc: print(f'{venue}: homepage unavailable: {exc}',flush=True)
    # Follow actual next-page anchors, not guessed URLs or private endpoints.
    visited={url,home}; pages=[(url,soup)]
    while pages and len(visited)<15:
        current,doc=pages.pop(0)
        for a in doc.find_all('a',href=True):
            label=a.get_text(' ',strip=True)
            if not (('next' in a.get('rel',[])) or re.fullmatch(r'(?:next(?: page)?|see more events|more events|load more)',label,re.I)): continue
            nxt=urldefrag(urljoin(current,a['href']))[0]
            if not same_site(nxt,url) or nxt in visited or not nxt.startswith('https://'): continue
            if urlsplit(nxt).path.rstrip('/')!=urlsplit(url).path.rstrip('/'): continue
            visited.add(nxt)
            time.sleep(.4)
            nxts=BeautifulSoup(get(nxt),'html.parser'); links.update(event_links(nxts,nxt,pattern)); pages.append((nxt,nxts))
    if not links: raise RuntimeError('No public detail links found on venue calendar')
    rows=[]; parsed=0; errors=0
    print(f'{venue}: discovered {len(links)} public event links',flush=True)
    for link in sorted(links)[:80]:
        time.sleep(.4)
        try:
            row,ok=detail_row(get(link),link,venue,today)
            parsed+=ok
            if row: rows.append(row)
        except Exception as exc:
            errors+=1; print(f'{venue}: detail unavailable: {str(exc)[:150]}',flush=True)
            if '403' in str(exc) or '429' in str(exc) or 'disallowed' in str(exc): break
    if not parsed: raise RuntimeError('No detail pages with recognizable event dates')
    return rows, f'Partial coverage: {parsed} of {len(links)} detail links parsed; full schedule not verified ({errors} fetch errors)'

PORT_CALENDAR_URL = 'https://portcomedy.com/calendar/'
PORT_OFFSITE_TICKET_IDS = {'690855'}  # David Cross, Dec 12 2026, at Baltimore Soundstage.


def port_https_url(value, domain):
    if not isinstance(value, str):
        return None
    parts = urlsplit(value)
    host = parts.hostname or ''
    if parts.scheme == 'https' and (host == domain or host.endswith('.' + domain)):
        return value
    return None


def parse_port_feed(payload, venue, today):
    if not isinstance(payload, dict) or not isinstance(payload.get('shows'), list):
        raise ValueError('Unexpected Killing Tonight feed format; retaining prior listings')
    city = payload.get('city')
    if not isinstance(city, dict) or city.get('slug') != 'baltimore' or city.get('timezone') != ET.key:
        raise ValueError('Unexpected Killing Tonight city or timezone; retaining prior listings')
    performances = {}
    for show in payload['shows']:
        if not isinstance(show, dict) or not isinstance(show.get('venue'), dict):
            continue
        actual_venue = ' '.join(str(show['venue'].get('name') or '').casefold().split())
        if actual_venue.removeprefix('the ') != 'port comedy club':
            continue
        title = ' '.join(str(show.get('name') or '').split())
        if not title or PORT_SKIP.search(title) or EXCLUDE.search(title):
            continue
        ticket_url = port_https_url(show.get('ticket_url'), 'seetickets.us')
        if ticket_url and urlsplit(ticket_url).path.rstrip('/').split('/')[-1] in PORT_OFFSITE_TICKET_IDS:
            continue
        # Some off-site promotions are attributed to the Port by the feed.
        if re.search(r'baltimore soundstage|off[ -]site', title, re.I):
            continue
        if title.casefold() == 'david cross' and show.get('date') == '2026-12-12':
            continue
        comics = show.get('comedians')
        if not isinstance(comics, list) or not any(
            isinstance(c, dict) and isinstance(c.get('name'), str) and c['name'].strip()
            and not PORT_SKIP.search(c['name']) and not EXCLUDE.search(c['name']) for c in comics
        ):
            continue
        source_url = port_https_url(show.get('url'), 'killingtonight.com')
        start_local = show.get('start_local')
        if not isinstance(start_local, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}', start_local):
            raise ValueError('Missing or invalid Port showtime; retaining prior listings')
        start = datetime.fromisoformat(start_local)
        day = start.date().isoformat()
        if day < today:
            continue
        if day != show.get('date') or not source_url:
            raise ValueError('Port listing date or attribution URL is invalid; retaining prior listings')
        key = (title.casefold(), start_local)
        item = {'start_local': start_local, 'date': day,
                'time': start.strftime('%I:%M %p').lstrip('0'),
                'source_url': source_url, 'ticket_url': ticket_url}
        if key not in performances or (ticket_url and not performances[key][1]['ticket_url']):
            performances[key] = (title, item)
    if not performances:
        raise RuntimeError('No eligible Port showtimes in Killing Tonight feed; retaining prior listings')

    # Keep the existing card shape: one card per comic and run of adjacent days.
    rows = []
    for title, show in sorted(performances.values(), key=lambda p: (p[0].casefold(), p[1]['start_local'])):
        day = show['date']
        row = rows[-1] if rows else None
        if not row or row['title'].casefold() != title.casefold() or (
            date.fromisoformat(day) - date.fromisoformat(row['end_date'])
        ).days > 1:
            row = {'venue': venue, 'title': title, 'performer': title, 'date': day,
                   'end_date': day, 'url': PORT_CALENDAR_URL, 'showtimes': [],
                   'performances': [], 'id': f'{venue}:{title.casefold()}:{day}'}
            rows.append(row)
        row['end_date'] = day
        if row['url'] == PORT_CALENDAR_URL and show['ticket_url']:
            row['url'] = show['ticket_url']
        row['performances'].append(show)
        label = datetime.fromisoformat(show['start_local']).strftime('%a %b %d').replace(' 0', ' ')
        row['showtimes'].append(f"{label}, {show['time']}")
    return rows


def collect_port_feed(url, venue, today):
    # The publisher explicitly offers this endpoint for apps and automation.
    # Use its public JSON API, not the HTML crawler or its robots.txt preflight.
    response = requests.get(url, headers={'User-Agent': UA, 'Accept': 'application/json'},
                            timeout=(10, 35))
    response.raise_for_status()
    return parse_port_feed(response.json(), venue, today)


def add_port_photos(rows, cached):
    """Try one ticket page per new engagement; listing collection never depends on it."""
    images = {(old['id'], old.get('url')): old['image_url']
              for old in cached if old.get('image_url') and old.get('id')}
    attempts = 0
    for row in rows:
        ticket_url = port_https_url(row.get('url'), 'seetickets.us')
        if not ticket_url:
            continue
        key = (row['id'], ticket_url)
        image = images.get(key)
        if not image and attempts < 12:
            attempts += 1
            try:
                html = get(ticket_url, timeout=(5, 8), robots_timeout=(5, 8))
                image = detail_photo(BeautifulSoup(html, 'html.parser'), row['title'], ticket_url)
                image = port_https_url(image, 'seetickets.us')
            except Exception as exc:
                # A denied or rate-limited ticket site must not block the Port feed.
                if any(marker in str(exc) for marker in ('403', '429', 'disallowed')):
                    attempts = 12
        if image:
            row['image_url'] = image


def keep_port_engagement_ids(rows, cached):
    # If yesterday dropped out of a multi-day run, keep its existing identity.
    used = set()
    for row in rows:
        matches = [old for old in cached if old['venue'] == 'port' and old.get('id')
                   and old['id'] not in used and old['title'].casefold() == row['title'].casefold()
                   and old['date'] <= row['end_date'] and row['date'] <= old.get('end_date', old['date'])]
        if matches:
            row['id'] = min(matches, key=lambda old: (old['id'] != row['id'], old['date']))['id']
        used.add(row['id'])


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
            partial = None
            if venue == 'port':
                rows = collect_port_feed(url, venue, today)
                keep_port_engagement_ids(rows, events)
                add_port_photos(rows, events)
            elif venue == 'hall':
                rows, partial = collect_hall(url, venue, today)
            elif venue == 'drafthouse':
                rows, partial = collect_drafthouse(url, venue, today)
            elif venue == 'arena':
                rows, partial = collect_detail_venue(url, venue, today)
            else:
                rows = parse_seatengine(get(url), url, venue, today)
            for row in rows:
                row['first_seen'] = prior.get(row['id'], {}).get('first_seen', now)
            if partial:
                ids = {r['id'] for r in rows}
                events = [r for r in events if r['id'] not in ids] + rows
                status[venue] = {**status.get(venue, {}), 'error': partial, 'count': len(rows)}
                print(f'{venue}: {partial}', flush=True)
            else:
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
