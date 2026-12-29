"""Read-only link suggestions for a verified Bitrix MCP catalog export."""
import argparse
import json
from pathlib import Path
import html
import re
from collections import defaultdict
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, NavigableString

UNKNOWN = re.compile(r'(?<![\w/.-])(?:[A-Z]{2,6}-?[A-Z]{0,3}\d{2,}[\w-]*|\d{6,})(?![\w/-])')
BLOCKED = ['script', 'style', 'textarea', 'template', 'pre', 'code', 'a', 'button', 'nav',
           'header', 'footer', 'aside', 'head', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'svg', 'noscript']
PROTECTED = re.compile(r'(?ms)^ *(?:\x60{3}|~~~).*?(?:^ *(?:\x60{3}|~~~)[^\n]*|\Z)|'
                       r'^[ \t]*(?:[#>]| {4})[^\n]*|\x60[^\x60]*\x60|!?\[[^\]\n]*\](?:\([^)\n]*\)|\[[^\]\n]*\])?'
                       r'|https?://\S+|<[^>]+>')
UNSAFE = re.compile(r'[\s\\<>"\x00-\x1f()\[\]]')
RELATION = re.compile(r'сравн|отлич|различ|совпад|совместим|подходит к|ниже, чем|выше, чем|вместо|замен|'
                      r'предназначен для ремонта|в отличие|версии|compared|compatible|unlike|alternative', re.I)


def valid_url(url):
    u = urlsplit(url)
    return (u.scheme == 'https' and u.hostname and u.username is None
            and u.path.startswith('/') and not u.path.startswith('//') and not u.query and not u.fragment
            and not UNSAFE.search(url) and not set(u.path.split('/')) & {'.', '..'})


def key(text):
    return ' '.join(text.casefold().split())


class Catalog:
    def __init__(self, data):
        self.items = {}
        self.aliases = defaultdict(set)
        for item in data['items']:
            url = item.get('DETAIL_PAGE_URL')
            if not isinstance(url, str) or not valid_url(url) or url in self.items:
                raise ValueError('Catalog needs unique, absolute HTTPS detail URLs')
            self.items[url] = item
            aliases = item.get('aliases', [])
            if not isinstance(aliases, list) or not all(isinstance(x, str) and x.strip() for x in aliases):
                raise ValueError('Expected list of explicit aliases')
            for name in [item['NAME'], item.get('SKU', ''), *aliases]:
                if not isinstance(name, str):
                    raise ValueError('Catalog names and identifiers must be strings')
                if len(key(name)) >= 3:
                    self.aliases[key(name)].add(url)
        if not self.aliases:
            raise ValueError('Empty catalog')
        alternatives = [r'\s+'.join(map(re.escape, a.split())) for a in sorted(self.aliases, key=len, reverse=True)]
        self.pattern = re.compile(r'(?<![\w/-])(?:' + '|'.join(alternatives) + r')(?![\w/-])', re.I)

    def plan(self, source, kind, page, conflict=False):
        if not valid_url(page):
            raise ValueError('Provide the canonical HTTPS page URL in brief.url')
        current = urlsplit(page)
        if not any(urlsplit(url).netloc == current.netloc for url in self.items):
            raise ValueError('Catalog and source site do not match')
        if kind == 'html':
            soup = BeautifulSoup(source, 'html.parser')
            root = soup.find('main') or soup.body or soup
            nodes = [(n, str(n)) for n in root.find_all(string=True) if type(n) is NavigableString
                     and not n.find_parent(BLOCKED)
                     and not any(p.has_attr('hidden') or p.get('aria-hidden') == 'true' for p in n.parents)]
            existing = {urljoin(page, a['href']).split('#')[0] for a in root.select('a[href]')}
        else:
            if re.search(r'<(?:a|script|pre|code|style)\b', source, re.I):
                return {'links': [], 'review': ['Mixed HTML/Markdown, inspect manually'], 'draft': None}
            existing = {urljoin(page, href).split('#')[0] for href in re.findall(r'\]\(([^\s)]+)', source)}
            masked = PROTECTED.sub(lambda m: ' ' * len(m[0]), source)
            nodes = [(None, masked)]
        links, reviews, used = [], set(), set()
        draft = source
        for node, value in nodes:
            replacements = []
            for token in UNKNOWN.finditer(value):
                name = key(token[0])
                if name in self.aliases or any(name in key(str(self.items.get(page, {}).get(k, ''))) for k in ('NAME', 'SKU')):
                    continue
                if token[0].isdecimal() and not re.search('артикул|номер|sku', value[max(0, token.start()-40):token.start()], re.I):
                    continue
                reviews.add(token[0] + ' — проверьте артикул за пределами выгрузки')
            for match in self.pattern.finditer(value):
                anchor = match[0]
                candidates = self.aliases[key(anchor)]
                if len(candidates) != 1:
                    reviews.add(anchor + ' — несколько вариантов')
                    continue
                target = next(iter(candidates))
                item = self.items[target]
                u = urlsplit(target)
                if page not in self.items:
                    reviews.add(anchor + ' — исходная карточка отсутствует в выгрузке')
                    continue
                if u.path.rstrip('/') == current.path.rstrip('/') or target in used or target in existing:
                    continue
                if (u.netloc != current.netloc or item.get('ACTIVE') != 'Y' or item.get('status') != 200
                        or item.get('indexable') is not True or item.get('canonical') != target):
                    reviews.add(anchor + ' — не подтверждён доступный активный товар')
                    continue
                left, right = match.span()
                context = value[max(0, left-130):right+130]
                own = key(self.items[page].get('SKU', ''))
                if (conflict or (own and own.startswith(key(anchor)+' ')) or not RELATION.search(context) or len(list(self.pattern.finditer(context))) > 4
                        or re.search(r'\b(?:не совместим\w*|несовместим\w*|не подходит|not compatible)\b', context, re.I)
                        or (anchor.isdecimal() and not re.search(r'артикул|номер|sku', context, re.I))):
                    reviews.add(anchor + ' — проверьте связь моделей или список перечисления')
                    continue
                if re.search(r'https?://\S*$', value[:left]):
                    continue
                used.add(target)
                links.append({'anchor': anchor, 'url': target, 'id': str(item['ID']),
                              'html': f'<a href="{html.escape(target, quote=True)}">{html.escape(anchor)}</a>'})
                replacements.append((left, right, anchor, target))
            if not replacements:
                continue
            if node is None:
                for a, b, anchor, target in reversed(replacements):
                    draft = draft[:a] + '[' + anchor + '](' + target + ')' + draft[b:]
            else:
                start = 0
                for a, b, anchor, target in replacements:
                    node.insert_before(NavigableString(value[start:a]))
                    link = soup.new_tag('a', href=target)
                    link.string = anchor
                    node.insert_before(link)
                    start = b
                node.replace_with(NavigableString(value[start:]))
        if links and kind == 'html':
            draft = str(soup)
        return {'links': links, 'review': sorted(reviews), 'draft': draft if links else None}


def merge(pages, verified):
    # Join by Bitrix ID only. Never infer the public URL from CODE.
    items = {}
    for page in pages:
        for record in page['items']:
            ident = str(record['ID'])
            if ident in items:
                raise ValueError('Duplicate Bitrix ID')
            info = verified[ident]
            if info['CODE'] != record['CODE'] or str(info['IBLOCK_ID']) != str(record['IBLOCK_ID']):
                raise ValueError('Product identity changed, refresh both exports')
            items[ident] = dict(ID=ident, NAME=html.unescape(record['NAME']), ACTIVE=record['ACTIVE'],
                                SKU=info.get('SKU', ''), aliases=info.get('aliases', []),
                                DETAIL_PAGE_URL=info['DETAIL_PAGE_URL'], status=info['status'],
                                indexable=info['indexable'], canonical=info['canonical'])
    result = {'items': list(items.values())}
    Catalog(result)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pages', type=Path, nargs='+')
    parser.add_argument('--verified', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        combined = merge([json.loads(p.read_text(encoding='utf-8-sig')) for p in args.pages],
                         json.loads(args.verified.read_text(encoding='utf-8-sig')))
        args.output.parent.mkdir(exist_ok=True, parents=True)
        with args.output.open('x', encoding='utf-8') as output:
            json.dump(combined, output, ensure_ascii=False, indent=2)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.error(str(exc))
