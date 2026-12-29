"""Offline phrase matching against supplied excerpts. No network calls."""
import re
from collections import defaultdict
from urllib.parse import urlsplit

MIN_WORDS = 12
TOKEN = re.compile(r"[^\W_]+(?:[-/.,][^\W_]+)*", re.UNICODE)


def host(url):
    u = urlsplit(url)
    if (u.scheme not in ('http', 'https') or not u.hostname or u.username is not None
            or '\\' in url or any(c.isspace() for c in url)):
        raise ValueError('Expected an absolute public source URL')
    return u.hostname.lower().rstrip('.').removeprefix('www.')


def segments(text):
    """Preserve numbers and model codes. Split on spec rows and lists of short labels."""
    run = []
    for line in text.splitlines():
        terms = TOKEN.findall(line)
        if not terms:
            continue
        prose = [t for t in terms if t.isalpha()]
        if (len(prose) < 4 or (len(prose) < 8 and
                (':' in line or '|' in line or any(c.isdigit() for c in line)))):
            if run:
                yield run
            run = []
        else:
            run.extend(terms)
    if run:
        yield run


def windows(text):
    for terms in segments(text):
        words = [w.casefold().replace('ё', 'е') for w in terms]
        for offset in range(len(words) - MIN_WORDS + 1):
            part = tuple(words[offset:offset+MIN_WORDS])
            if sum(t.isalpha() for t in part) >= 10 and len(set(part)) >= 7:
                yield terms, offset, part


def probes(text):
    examples = []
    seen = set()
    last_line, pos = None, 0
    for line, i, part in windows(text):
        if (line is not last_line or i-pos >= 24) and part not in seen:
            examples.append(' '.join(line[i:i+MIN_WORDS]))
            seen.add(part)
            last_line, pos = line, i
    if len(examples) <= 3:
        return examples
    return [examples[0], examples[len(examples)//2], examples[-1]]


class Sources:
    def __init__(self, data):
        if not isinstance(data, dict) or not isinstance(data.get('sources'), list) or not data['sources']:
            raise ValueError('Provide a non-empty sources array')
        self.domains = {}
        self.index = defaultdict(set)
        self.usable = set()
        for row in data['sources']:
            if not isinstance(row, dict) or not isinstance(row.get('url'), str) or not isinstance(row.get('text'), str):
                raise ValueError('Each external reference requires url and text')
            url = row['url']
            if url in self.domains or not row['text'].strip():
                raise ValueError('Provide distinct URLs and non-empty excerpts')
            self.domains[url] = host(url)
            for _, _, phrase in windows(row['text']):
                self.index[phrase].add(url)
                self.usable.add(url)

    def check(self, page, text):
        own = host(page)
        eligible = {u for u, h in self.domains.items() if h != own and not h.endswith('.'+own)
                    and not own.endswith('.'+h)}
        eligible &= self.usable
        # Count distinct positions in this draft covered by overlapping matching windows.
        hits = {}
        last = {}
        for words, i, phrase in windows(text):
            for url in sorted(self.index.get(phrase, ())):
                if url not in eligible:
                    continue
                hit = hits.setdefault(url, {'url': url, 'matched_tokens': 0,
                                            'example': ' '.join(words[i:i+MIN_WORDS])})
                previous, pos = last.get(url, (None, 0))
                hit['matched_tokens'] += min(i-pos, MIN_WORDS) if previous is words else MIN_WORDS
                last[url] = (words, i)
        return {'sources_checked': len(eligible), 'matches': sorted(hits.values(),
                key=lambda v: (-v['matched_tokens'], v['url']))}
