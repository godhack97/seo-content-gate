"""Opt-in Yandex Webmaster organic snapshots for exact page paths."""
import argparse
import getpass
import json
import math
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests

API = 'https://api.webmaster.yandex.net/v4/user'
SCOPE = 'WEB_LOCATION/ALL/all_regions'


def origin(url):
    u = urlsplit(url)
    if (u.scheme not in ('http', 'https') or not u.hostname or u.username is not None
            or u.query or u.fragment or '\\' in url or any(c.isspace() for c in url)):
        raise ValueError('Expected absolute page URL without query or fragment')
    return u.scheme + '://' + u.netloc.lower()


def request(session, url, body=None):
    try:
        response = session.request('GET' if body is None else 'POST', url, json=body,
                                   timeout=30, allow_redirects=False)
    except requests.RequestException:
        raise ValueError('Yandex API connection failed') from None
    if response.status_code != 200:
        raise ValueError(f'Yandex HTTP {response.status_code}. Check token, site permissions or quota.')
    try:
        return response.json()
    except ValueError:
        raise ValueError('Invalid Yandex JSON') from None


def endpoint(session, site):
    user = int(request(session, API)['user_id'])
    base = f'{API}/{user}/hosts'
    for host in request(session, base)['hosts']:
        if host.get('verified') is not True:
            continue
        urls = (host.get('ascii_host_url'), host.get('unicode_host_url'))
        if any(u and origin(u) == site for u in urls):
            return base + '/' + quote(host['host_id'], safe=':') + '/query-analytics/list'
    raise ValueError('Exact verified Yandex site not found. Check scheme and hostname.')


def fetch_rows(session, url, path, indicator):
    rows = []
    total = None
    while True:
        params = dict(offset=len(rows), limit=500, search_location='WEB_LOCATION',
                      device_type_indicator='ALL', text_indicator=indicator,
                      filters={'text_filters': [dict(text_indicator='URL', operation='TEXT_MATCH', value=path)]})
        result = request(session, url, params)
        count = int(result['count'])
        if total is not None and count != total:
            raise ValueError('Yandex result changed during pagination')
        total = count
        chunk = result.get('text_indicator_to_statistics', [])
        rows.extend(chunk)
        if len(rows) == total:
            break
        if not chunk or len(rows) > total:
            raise ValueError('Incomplete Yandex page')
    if len({r['text_indicator']['value'] for r in rows}) != total:
        raise ValueError('Duplicate Yandex rows')
    if any(r['text_indicator']['type'] != indicator for r in rows):
        raise ValueError('Unexpected Yandex grouping')
    return rows


def metrics(row):
    daily = {}
    for entry in row['statistics']:
        day = date.fromisoformat(entry['date']).isoformat()
        field = entry['field']
        if field not in {'IMPRESSIONS', 'CLICKS', 'POSITION'}:
            continue
        value = entry['value']
        if value is None and field == 'POSITION':
            continue
        if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError('Invalid Yandex statistic')
        daily.setdefault(day, {})[field] = value
    if not daily or any('IMPRESSIONS' not in x or 'CLICKS' not in x for x in daily.values()):
        raise ValueError('Incomplete daily data')
    impressions = sum(d['IMPRESSIONS'] for d in daily.values())
    clicks = sum(d['CLICKS'] for d in daily.values())
    weighted = [d for d in daily.values() if d.get('POSITION', 0) > 0]
    known = sum(d['IMPRESSIONS'] for d in weighted)
    position = sum(d['POSITION'] * d['IMPRESSIONS'] for d in weighted)
    return dict(impressions=impressions, clicks=clicks, positioned_impressions=known,
                ctr_pct=round(100 * clicks / impressions, 2) if impressions else None,
                position=round(position / known, 2) if known else None)


def snapshot(urls, read_rows):
    sites = {origin(u) for u in urls}
    if len(sites) != 1:
        raise ValueError('Supply one site and at least one URL')
    pages, dates = {}, set()
    for page in sorted(set(urls)):
        path = urlsplit(page).path or '/'
        rows = read_rows(path, 'URL')
        if not rows:
            pages[page] = None
            continue
        if len(rows) != 1 or rows[0]['text_indicator']['value'] != path:
            raise ValueError('Expected exact URL match')
        row = rows[0]
        dates.add(tuple(sorted({s['date'] for s in row['statistics'] if s['field'] == 'IMPRESSIONS'})))
        queries = [dict(query=q['text_indicator']['value'], **metrics(q))
                   for q in read_rows(path, 'QUERY')]
        pages[page] = dict(**metrics(row), queries=queries)
    if len(dates) > 1:
        raise ValueError('Inconsistent URL date windows, repeat the snapshot')
    period = next(iter(dates), ())
    return dict(source='Yandex Webmaster', scope=SCOPE, site=sites.pop(),
                collected_at=datetime.now(timezone.utc).isoformat(),
                start=period[0] if period else None, end=period[-1] if period else None, pages=pages)


def compare(old, new):
    if old['site'] != new['site'] or old['scope'] != new['scope'] or new['scope'] != SCOPE:
        raise ValueError('Use the same site and organic scope')
    if not all(s.get(k) for s in (old, new) for k in ('start', 'end')):
        raise ValueError('Missing observation period')
    a, b, c, d = [date.fromisoformat(s[k]) for s in (old, new) for k in ('start', 'end')]
    if b >= c or a > b or b-a != d-c:
        raise ValueError('Use non-overlapping, chronological periods of the same length')

    def diff(x, y):
        if not x or not y:
            return dict(before=x, after=y, delta=None)
        delta = {key: round(y[key] - x[key], 2) if None not in (x[key], y[key]) else None
                 for key in ('clicks', 'impressions', 'position', 'ctr_pct')}
        return dict(before=x, after=y, delta=delta)

    changes = {}
    for page in sorted(set(old['pages']) | set(new['pages'])):
        pair = [s['pages'].get(page) for s in (old, new)]
        before, after = [{q['query']: q for q in (r or {}).get('queries', [])} for r in pair]
        row = diff(*[{k: v for k, v in r.items() if k != 'queries'} if r else None for r in pair])
        row['queries'] = {q: diff(before.get(q), after.get(q)) for q in sorted(before.keys() | after.keys())}
        changes[page] = row
    return dict(site=new['site'], scope=SCOPE, before=[old['start'], old['end']],
                after=[new['start'], new['end']], pages=changes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='mode', required=True)
    fetch = sub.add_parser('snapshot')
    fetch.add_argument('--url', action='append', default=[])
    fetch.add_argument('--briefs', type=Path)
    changes = sub.add_parser('compare')
    changes.add_argument('before', type=Path)
    changes.add_argument('after', type=Path)
    for command in (fetch, changes):
        command.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError('Choose a new snapshot filename')
    if args.mode == 'compare':
        result = compare(*(json.loads(p.read_text(encoding='utf-8')) for p in (args.before, args.after)))
    else:
        urls = args.url
        if args.briefs:
            urls.extend(json.loads(p.read_text(encoding='utf-8-sig'))['url']
                        for p in args.briefs.rglob('*.brief.json'))
        sites = {origin(u) for u in urls}
        if len(sites) != 1 or len(set(urls)) > 4000:
            raise ValueError('Supply 1–4000 URLs from a single site')
        token = os.environ.get('YANDEX_WEBMASTER_TOKEN')
        if not token and sys.stdin.isatty():
            token = getpass.getpass('Yandex Webmaster OAuth (hidden): ')
        if not token or not token.isascii() or any(c.isspace() for c in token):
            raise ValueError('Missing or invalid YANDEX_WEBMASTER_TOKEN')
        with requests.Session() as session:
            session.headers.update({'Authorization': 'OAuth ' + token, 'Content-Type': 'application/json; charset=UTF-8'})
            url = endpoint(session, sites.pop())
            result = snapshot(urls, lambda path, kind: fetch_rows(session, url, path, kind))
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with open(args.output, 'x', encoding='utf-8', opener=lambda p, flags: os.open(p, flags, 0o600)) as f:
        json.dump(result, f, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(str(exc) if type(exc) is ValueError else 'Invalid input, API response or output path', file=sys.stderr)
        sys.exit(2)
