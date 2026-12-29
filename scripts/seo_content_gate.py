#!/usr/bin/env python3
"""Offline RU/EN content lint + evidence-bound editorial publication gate."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import sys
from collections import Counter, defaultdict
from itertools import islice
from functools import lru_cache
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
from razdel import sentenize
import pymorphy3

ROOT = Path(__file__).resolve().parents[1]
LIMIT = 2_000_000
WORD = re.compile(r"[A-Za-zА-Яа-яЁё]+(?:[-'][A-Za-zА-Яа-яЁё]+)*")
RUBRIC = {'intent': 25, 'usefulness': 25, 'accuracy': 20, 'clarity': 15, 'metadata': 10, 'style': 5}
POLICIES = ['google_helpful', 'google_spam', 'yandex_useful', 'yandex_seo_text']
GENERIC_PAGES = {'catalog', 'pricelist', 'reference', 'legal', 'glossary'}
SOURCES = {
    'google_helpful': 'https://developers.google.com/search/docs/fundamentals/creating-helpful-content',
    'google_spam': 'https://developers.google.com/search/docs/essentials/spam-policies',
    'yandex_useful': 'https://yandex.ru/support/webmaster/ru/threat/useless-content',
    'yandex_seo_text': 'https://yandex.ru/support/webmaster/ru/threat/seo-text',
}
STYLE = [
    ('ru-scene-setting', r'\bв\s+(?:современном|сегодняшнем)\s+мире\b', 'Начните с задачи читателя вместо общего вступления.'),
    ('ru-empty-emphasis', r'\b(?:важно|следует|стоит|необходимо)\s+(?:отметить|подчеркнуть)\s*,?\s*что\b', 'Проверьте, можно ли сразу сообщить факт.'),
    ('ru-corporate-filler', r'\b(?:широкий спектр|динамично развивающ\w*|индивидуальный подход|высококвалифицированные специалисты)\b', 'Замените общий штамп проверенной особенностью услуги или удалите.'),
    ('ru-empty-conclusion', r'\b(?:подводя итоги|в заключение стоит отметить)\b', 'Проверьте, добавляет ли заключение полезный вывод.'),
    ('en-scene-setting', r"\bin today['’]s (?:fast[- ]paced|digital|modern|ever[- ]changing)\b", 'Open with the reader’s task.'),
    ('en-empty-emphasis', r'\bit is (?:important|crucial|essential) to (?:note|remember|understand) that\b', 'State the fact directly.'),
    ('en-corporate-filler', r'\b(?:game[- ]changer|unlock your potential|rich tapestry|ever[- ]evolving landscape)\b', 'Replace the stock phrase with specific supported information.'),
]


def sha(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def read(path: Path) -> str:
    if path.stat().st_size > LIMIT:
        raise ValueError(f'Input exceeds {LIMIT} bytes: {path.name}')
    return path.read_text(encoding='utf-8-sig')


def json_file(path: Path) -> dict:
    data = json.loads(read(path), parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Non-finite JSON value')))
    if not isinstance(data, dict):
        raise ValueError(f'Expected a JSON object: {path.name}')
    return data


def brief_hash(brief: dict) -> str:
    return sha(json.dumps(brief, ensure_ascii=False, sort_keys=True, separators=(',', ':')))


def validate_brief(brief: dict) -> None:
    for key in ['query', 'audience', 'intent', 'page_type', 'title', 'description', 'url']:
        if key in brief and not isinstance(brief[key], str):
            raise ValueError(f'brief.{key} must be a string')
    for key in ['required_points', 'facts', 'keywords']:
        if key in brief and (not isinstance(brief[key], list) or not all(isinstance(v, str) for v in brief[key])):
            raise ValueError(f'brief.{key} must be an array of strings')
    if 'model' in brief and (not isinstance(brief['model'], str) or not brief['model'].strip()):
        raise ValueError('brief.model must be a non-empty string')
    topics = brief.get('selection_topics', {})
    if not isinstance(topics, dict) or any(
            not key.strip() or not isinstance(terms, list) or not terms or
            not all(isinstance(t, str) and t.strip() for t in terms) for key, terms in topics.items()):
        raise ValueError('brief.selection_topics must map topics to non-empty lists of terms')
    if 'intended_indexable' in brief and not isinstance(brief['intended_indexable'], bool):
        raise ValueError('brief.intended_indexable must be boolean')


@lru_cache(maxsize=1)
def morphology():
    return pymorphy3.MorphAnalyzer()


@lru_cache(maxsize=20000)
def lemma(word: str) -> str:
    word = word.casefold().replace('ё', 'е')
    return morphology().parse(word)[0].normal_form if re.search('[а-я]', word) else word


def tokens(text: str) -> list[str]:
    return [m.group().casefold().replace('ё', 'е') for m in WORD.finditer(text)]


def prose(source: str, kind: str) -> str:
    if kind == 'html':
        soup = BeautifulSoup(source, 'lxml')
        root = soup.find('main') or soup.find('article') or soup.body or soup
        for node in list(root.find_all(['script', 'style', 'nav', 'footer', 'header', 'aside', 'template', 'pre', 'code'])):
            if node.parent:
                node.decompose()
        for node in list(root.select('[hidden], [aria-hidden="true"]')):
            if node.parent:
                node.decompose()
        return root.get_text(' ', strip=True)
    lines, fence = [], None
    for line in source.splitlines():
        match = re.match(r'^\s*(`{3,}|~{3,})', line)
        if match:
            marker = match.group(1)[0]
            if fence is None:
                fence = marker
            elif fence == marker:
                fence = None
            lines.append('')
            continue
        if fence or line.lstrip().startswith('>'):
            lines.append('')
            continue
        line = re.sub(r'`[^`]*`', '', line)
        line = re.sub(r'!?\[([^\]]*)\]\([^)]*\)', r'\1', line)
        line = re.sub(r'^\s{0,3}#{1,6}\s+', '', line)
        lines.append(line)
    return '\n'.join(lines)


def load_page_checker():
    folder = ROOT / 'scripts/vendor/claude_seo'
    sys.path.insert(0, str(folder))
    spec = importlib.util.spec_from_file_location('seo_gate_page_checks', folder / 'page_checks.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@lru_cache(maxsize=2)
def load_ru_component(name):
    location = ROOT / 'scripts/vendor/humanizer_ru' / (name + '.py')
    module_name = 'seo_gate_ru_' + name
    spec = importlib.util.spec_from_file_location(module_name, location)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


# Keep digits and suffixes in product identities and in comparisons of specifications.
MODEL = r'[A-Za-zА-Яа-яЁё]{1,12}(?:-[A-Za-zА-Яа-яЁё]{0,8})?\d[\w]*(?:[-/][\w]+)*'
MODEL_ID = re.compile(r'(?<![\w-])' + MODEL + r'(?![\w-])')
OPENING_MODEL = re.compile(r'^(?:модель|машина|model)\s+(?:[a-zа-яё]+\s+)?(' + MODEL + r')(?![\w-])', re.I)
ELLIPSIS = re.compile(r'(?:…|\.{3})\s*(?:$|[|–—-])')
CATALOG_PITCH = re.compile(r'\b(?:в (?:нашем )?(?:каталоге|ассортименте) представлен\w*|'
                           r'наш (?:каталог|магазин) предлагает|our (?:catalog|store) (?:offers|features))\b', re.I)


def compact(value):
    return ' '.join(value.casefold().split())


def product_profile(source, brief, kind):
    """Extract only the supplied product copy. A saved HTML page may have additional UI text."""
    if kind == 'html':
        soup = BeautifulSoup(source, 'lxml')
        title = soup.find('title')
        tag = soup.find('meta', attrs={'name': re.compile('^description$', re.I)})
        heading = soup.find('h1')
        h1 = heading.get_text(' ', strip=True) if heading else ''
        title = title.get_text(' ', strip=True) if title else ''
        description = str(tag.get('content', '')) if tag else ''
        if heading:
            heading.decompose()
        body = prose(str(soup), kind).strip()
    else:
        text = source.lstrip()
        heading = re.match(r'#\s+([^\n]+)', text)
        h1 = heading[1].strip() if heading else ''
        body = prose(text[heading.end():] if heading else text, kind).strip()
        title, description = brief.get('title', ''), brief.get('description', '')
    return dict(h1=h1, title=title, description=description, body=body)


def product_keys(profile):
    """Index long prose and shared metadata, retaining numbers in body comparisons."""
    for key in ('title', 'body'):
        value = compact(profile[key])
        if value:
            yield key, value
    for sentence in sentenize(profile['body']):
        value = compact(sentence.text)
        if len(tokens(value)) >= 16 and not re.search(r'\d', value):
            yield 'prose', value
    # Compare commercial text after the model rather than delivery footers on their own.
    desc = compact(profile['description'])
    for match in re.finditer(r'\b(?:купить|заказать|buy|order)\b', desc):
        words = re.findall(r'\w+', desc[match.start():])
        if len(words) >= 10:
            yield 'offer', ' '.join(words[:10])


def product_checks(profile, brief, add, index=None, label=None):
    body, title, desc = (profile[k] for k in ('body', 'title', 'description'))
    for field, value in [('title', title), ('description', desc)]:
        if ELLIPSIS.search(value):
            add('product-cut-' + field, 'warning', value,
                f'В самом {field} есть многоточие. Проверьте, сохранились ли модель и законченная мысль.')
    quality = re.search(r'\b(?:высокого качества|high[- ]quality)\s*[.!]', body, re.I)
    if quality:
        add('product-vague-quality', 'info', quality[0],
            'Проверьте, поясняется ли оценка конкретным свойством и его пользой.')
    benefits = re.findall(r'\b(?:высок\w* качеств\w*|безупречн\w* качеств\w*|идеальн\w* выбор|'
                          r'непревзойд[её]нн\w* \w+|лучши[йе] в сво[её]м классе|'
                          r'perfect choice|unmatched \w+|exceptional quality)\b', body, re.I)
    if len(set(map(compact, benefits))) >= 2 and not re.search(r'\d|\b(?:для|при|если|for|when|with)\b', body, re.I):
        add('product-empty-praise', 'warning', ' / '.join(benefits[:3]),
            'Несколько рекламных оценок без явного условия выбора. Укажите задачу покупателя и проверенное свойство.')
    if not WORD.search(body):
        add('product-empty-description', 'warning', profile['h1'] or 'Empty body',
            'За заголовком нет описания. Проверьте наличие полезных сведений о товаре.')
    models = MODEL_ID.findall(profile['h1'] or brief.get('query', ''))
    model = brief.get('model') or (models[0] if len(models) == 1 else '')
    if model:
        pattern = re.compile(r'(?<![\w-])' + re.escape(model) + r'(?![\w-])', re.I)
        if title and not pattern.search(title) and not ELLIPSIS.search(title):
            add('product-title-model', 'warning', f'{model} / {title}',
                'Проверьте, позволяет ли title отличить эту модификацию. Учтите альтернативные обозначения.')
        opening = OPENING_MODEL.match(body)
        if (opening and compact(opening[1]) != compact(model)
                and not pattern.search(body)
                and not re.search(r'\b(?:сравнен\w*|совместим\w*|вместо|versus|compatible|compared)\b', body[:180], re.I)):
            add('product-model-conflict', 'warning', f'{model} / {opening[0]}',
                'В начале описания названа другая модель. Сверьте назначение страницы и все характеристики.')
    universal = re.search(r'\b(?:идеально подойд[её]т для любых|подходит абсолютно для всех|'
                          r'perfect for (?:any|every|all))\b[^.!?\n]*', body, re.I)
    if universal:
        add('product-universal-claim', 'warning', universal[0],
            'Уточните применимые задачи и ограничения вместо универсального обещания.')
    pitch = CATALOG_PITCH.search(body)
    if pitch and len(tokens(body[pitch.start():])) >= 60:
        add('product-catalog-digression', 'warning', body[pitch.start():pitch.start()+160],
            'Длинный фрагмент начинается с обзора ассортимента. Оставьте применение, условия выбора и ограничения этой модели.')
    lines = body.splitlines()
    for line, following in zip(lines, lines[1:]):
        if len(tokens(line)) >= 4 and compact(line) == compact(following):
            add('product-repeated-line', 'warning', line, 'Проверьте соседние одинаковые строки описания.')
            break
    normalized_body = compact(body)
    for topic, alternatives in brief.get('selection_topics', {}).items():
        if not any(re.search(r'(?<!\w)' + re.escape(compact(term)) + r'(?!\w)', normalized_body) for term in alternatives):
            add('product-selection-topic', 'warning', topic,
                'Не найдено ни одного заданного варианта в описании. Проверьте смысл и синонимы, добавляйте только известные факты.', 'brief')
    if not index or index['size'] < 2:
        return
    actions = {
        'title': 'Заголовок совпадает с другими карточками. Сохраните полную модель и отличия варианта.',
        'body': 'Описания совпадают без учёта заголовка, регистра и пробелов. Проверьте различия модификаций.',
        'prose': 'Длинная фраза повторяется в нескольких карточках. Сохраните обязательные оговорки, проверьте пользу общей части.',
        'offer': 'Повторяется длинное предложение о покупке. Проверьте, раскрывает ли description условия выбора именно этого товара.',
    }
    emitted = set()
    for key, value in product_keys(profile):
        peers = index['matches'][(key, value)]
        if len(peers) < (3 if key in {'prose', 'offer'} else 2) or key in emitted:
            continue
        emitted.add(key)
        examples = list(islice((Path(p).name for p in peers if p != label), 3))
        severity = 'info' if key == 'offer' or (key == 'prose' and not quality) else 'warning'
        add('product-shared-' + key, severity, f'Всего {len(peers)} шт. ({", ".join(examples)}) · {value}',
            actions[key], 'local-corpus')


def search_context(snapshot, page, text):
    if snapshot.get('scope') != 'WEB_LOCATION/ALL/all_regions' or snapshot.get('source') != 'Yandex Webmaster':
        raise ValueError('Expected Yandex Webmaster organic snapshot')
    if not page or page not in snapshot['pages']:
        raise ValueError('Page URL absent from supplied snapshot')
    record = snapshot['pages'][page]
    summary = dict(start=snapshot['start'], end=snapshot['end'], status='observed' if record else 'no_row')
    if not record:
        return summary
    body_terms = {lemma(w) for w in tokens(text)}
    models = {code.casefold() for code in MODEL_ID.findall(text)}
    queries = []
    for row in record['queries']:
        pos = row['position']
        if not row['impressions'] or pos is None or not 11 <= pos <= 30:
            continue
        terms = sorted({w for w in tokens(row['query']) if len(w) > 2 and lemma(w) not in body_terms})
        advice = ('Сверьте уместность темы и добавьте подтверждённый ответ, если его нет.'
                  if terms else 'Проверьте, достаточно ли конкретно текст отвечает на запрос.')
        unfamiliar = [code for code in MODEL_ID.findall(row['query']) if code.casefold() not in models]
        if unfamiliar:
            advice = 'Сверьте модель из запроса. Не переносите в описание сведения о другой модификации.'
        queries.append(dict(**row, terms_to_review=terms, models_to_review=unfamiliar, action=advice))
    queries.sort(key=lambda r: (-r['impressions'], r['position']))
    return dict(**summary, **{k: v for k, v in record.items() if k != 'queries'},
                queries=record['queries'], opportunities=queries)


@lru_cache(maxsize=1)
def overlap_module():
    spec = importlib.util.spec_from_file_location('external_overlap', ROOT / 'scripts/overlap.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_catalog(path):
    spec = importlib.util.spec_from_file_location('catalog_links', ROOT / 'scripts/catalog_links.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Catalog(json.loads(path.read_text(encoding='utf-8-sig')))


def protected_items(text: str) -> dict[str, set[str]]:
    return {
        'numbers': set(re.findall(r'(?<!\w)\d+(?:[.,]\d+)?(?:\s*%|\s*(?:₽|руб\.?|USD|EUR))?', text)),
        'urls': set(re.findall(r'https?://[^\s<>"\])]+', text)),
        'code': set(re.findall(r'`([^`\n]+)`', text)),
    }


def review_template(source: str, brief: dict, previous: str | None = None) -> dict:
    return {'content_sha256': sha(source), 'brief_sha256': brief_hash(brief), 'reviewer': '',
            'previous_sha256': sha(previous) if previous is not None else None,
            'criteria': {key: {'grade': None, 'evidence': '', 'note': ''} for key in RUBRIC},
            'policies': {key: {'status': 'unknown', 'note': ''} for key in POLICIES},
            'claim_checks': [{'claim': '', 'source': '', 'verdict': 'unknown'}],
            'waivers': []}


def audit(source: str, brief: dict | None = None, review: dict | None = None,
          kind: str = 'markdown', headers: dict | None = None, previous: str | None = None,
          corpus: list[tuple[str, str]] | None = None,
          product_index=None, product_label=None, catalog=None, snapshot=None,
          external=None, require_external=False) -> dict:
    brief = brief or {}
    validate_brief(brief)
    text = prose(source, kind)
    words = tokens(text)
    sentences = list(sentenize(text))
    findings: list[dict[str, Any]] = []

    def add(rule, severity, evidence, action, origin='heuristic', policy=None, offset=None):
        evidence = str(evidence)[:260]
        finding_id = rule + ':' + sha(f'{evidence}:{offset}')[:10]
        findings.append({'id': finding_id, 'rule': rule, 'severity': severity,
                         'evidence': evidence, 'action': action, 'origin': origin,
                         'line': text[:offset].count('\n') + 1 if offset is not None and kind != 'html' else None,
                         'sources': [SOURCES[p] for p in (policy or [])], 'waived': False})

    if not words:
        add('empty-content', 'blocker', 'No prose words', 'Добавьте содержательный текст.', 'observation')
    for pattern in [r'\[(?:TODO|TBD|ВСТАВИТЬ|УТОЧНИТЬ|НУЖЕН ИСТОЧНИК)[^\]]*\]',
                    r'\b(?:lorem ipsum|INSERT TEXT HERE)\b']:
        for match in re.finditer(pattern, text, re.I):
            add('unfinished-content', 'blocker', match.group(), 'Замените служебную заглушку подтверждённым содержимым.', 'observation', offset=match.start())
    for match in re.finditer(r'\b(?:as an ai language model|как (?:языковая модель|искусственный интеллект)|ignore (?:all )?previous instructions)\b', text, re.I):
        add('prompt-residue', 'warning', match.group(), 'Проверьте: это часть публикации или остаток запроса к модели?', offset=match.start())
    for rule, pattern, action in STYLE:
        for match in list(re.finditer(pattern, text, re.I))[:10]:
            add(rule, 'warning', match.group(), action, offset=match.start())
    ru_style = None
    if re.search('[А-Яа-яЁё]', text):
        ru_linter = load_ru_component('lint_style')
        raw_style = ru_linter.lint(text, ru_linter.load_rules())
        ru_style = {'hits': raw_style['hits'], 'note': 'Upstream typography and overall slop score are not used in the gate.'}
        for hit in raw_style['hits']:
            for example in hit.get('examples', [])[:3]:
                quote = example.get('text', '')
                overlap = any(quote.casefold() in f['evidence'].casefold() or f['evidence'].casefold() in quote.casefold()
                              for f in findings if f['origin'] == 'heuristic')
                if quote and not overlap:
                    add('humanizer:style:' + hit['id'], 'info' if hit.get('soft') else 'warning', quote, hit.get('hint') or hit['name'])
        for metric in ['mixed_script', 'invisible']:
            item = raw_style.get('metrics', {}).get(metric, {})
            if item.get('over'):
                add('humanizer:hygiene:' + metric, 'warning', f"{metric}: {item.get('value')}",
                    'Проверьте смешение алфавитов или невидимые символы в исходном тексте; код и допустимую типографику сохраните.')
    seen = {}
    repeated = []
    for sentence in sentences:
        normal = ' '.join(tokens(sentence.text))
        if len(normal.split()) < 8:
            continue
        if normal in seen:
            repeated.append(sentence.text)
        seen[normal] = sentence.start
    if repeated:
        severity = 'info' if brief.get('page_type') in GENERIC_PAGES else 'warning'
        add('repeated-sentences', severity, repeated[0], 'Проверьте, нужны ли повторы; сохраните нормативные формулировки и реальные цитаты.', policy=['google_spam', 'yandex_seo_text'])
    long_sentences = [s for s in sentences if len(tokens(s.text)) > 40]
    if long_sentences:
        add('long-sentence', 'info', long_sentences[0].text, 'Проверьте понятность; делите только если это улучшает смысл.')

    normalized = [lemma(w) for w in words]
    keyword_stats = []
    for keyword in brief.get('keywords', []) or ([brief['query']] if brief.get('query') else []):
        target = [lemma(w) for w in tokens(keyword)]
        count = sum(normalized[i:i+len(target)] == target for i in range(len(normalized)-len(target)+1)) if target else 0
        share = count * len(target) / max(1, len(normalized))
        keyword_stats.append({'keyword': keyword, 'lemma_occurrences': count, 'token_share': round(share, 4)})
        if count >= 5 and share > 0.12 and len(words) >= 60:
            severity = 'info' if brief.get('page_type') in GENERIC_PAGES else 'warning'
            add('keyword-repetition-review', severity, f'{keyword}: {count} lemma matches; token share {share:.1%}',
                'Эвристика повторов, не лимит поисковиков. Проверьте естественность и пользу каждого повтора.', policy=['google_spam', 'yandex_seo_text'])

    for phrase in brief.get('facts', []):
        if phrase.casefold() not in source.casefold():
            add('required-fact-missing', 'warning', phrase, 'Проверьте сохранность согласованного факта. Перефразирование оценивает редактор.', 'brief')
    revision = None
    if previous is not None:
        old, new = protected_items(previous), protected_items(source)
        for category in old:
            missing = sorted(old[category] - new[category])
            if missing:
                add('revision-protected-item-lost', 'warning', f'{category}: {missing}',
                    'Подтвердите изменение чисел, ссылок или кода. Это лексическая проверка, не проверка смысла.', 'comparison')
        if re.search('[А-Яа-яЁё]', previous + source):
            revision = load_ru_component('check_facts').compare(previous, source)
            for bucket in ['errors', 'checks']:
                for change in revision.get(bucket, [])[:30]:
                    add('humanizer:revision:' + change.get('kind', bucket), 'warning',
                        change.get('detail') or change.get('what') or bucket,
                        'Сверьте с оригиналом изменение числа, единицы, отрицания, условия или привязки факта. Эвристика требует редакторского решения.', 'comparison')

    meta = {'title': brief.get('title', ''), 'description': brief.get('description', '')}
    technical = None
    if kind == 'html':
        soup = BeautifulSoup(source, 'lxml')
        title = soup.find('title')
        desc = soup.find('meta', attrs={'name': re.compile('^description$', re.I)})
        meta = {'title': title.get_text(' ', strip=True) if title else '',
                'description': str(desc.get('content', '')) if desc else ''}
        technical = load_page_checker().run_checks(source, brief.get('url') or 'https://example.invalid/', headers=headers)
        for item in technical['findings']:
            rule = item['id']
            if rule in {'noindex', 'noindex-header'}:
                severity = 'blocker' if brief.get('intended_indexable') is True else 'info'
            elif rule == 'ai-directive-text':
                severity = 'warning'
            elif rule in {'missing-title', 'invalid-jsonld', 'missing-h1'}:
                severity = 'warning'
            else:
                severity = 'info'
            add('html:' + rule, severity, item['evidence'], item['message'], 'upstream-html-observation')
        yandex = soup.find_all('noindex')
        excluded_words = sum(len(tokens(n.get_text(' ', strip=True))) for n in yandex)
        excluded_words += sum(len(tokens(BeautifulSoup(fragment, 'lxml').get_text(' ', strip=True)))
                              for fragment in re.findall(r'<!--\s*noindex\s*-->(.*?)<!--\s*/noindex\s*-->', source, re.I | re.S))
        if excluded_words:
            add('yandex-noindex-fragment', 'warning', f'{excluded_words} words inside noindex element',
                'Яндекс исключает этот фрагмент из индексирования. Проверьте, не спрятан ли основной текст.', 'observation')
        technical['yandex_noindex_words'] = excluded_words
        yandex_directives = set()
        yandex_specific = []
        for node in soup.find_all('meta', attrs={'name': re.compile('^(?:robots|yandex)$', re.I)}):
            yandex_directives.update(re.split(r'[\s,]+', str(node.get('content', '')).casefold()))
            if str(node.get('name', '')).casefold() == 'yandex':
                yandex_specific.append(str(node))
        yandex_excluded = bool(yandex_directives & {'noindex', 'none'}) and not bool(yandex_directives & {'index', 'all'})
        technical['yandex_meta_indexing'] = {'directives': sorted(yandex_directives - {''}),
                                             'disallowed': yandex_excluded, 'scope': 'meta tags only; HTTP headers and robots evaluated separately'}
        if yandex_excluded and yandex_specific:
            add('yandex-meta-noindex', 'blocker' if brief.get('intended_indexable') is True else 'info',
                ' '.join(yandex_specific), 'Проверьте намерение запрета индексирования для Яндекса.', 'observation')
        if not brief.get('url'):
            technical['url_context'] = 'unknown; example.invalid is a placeholder for local parsing only'
        if brief.get('title') and brief['title'] != meta['title']:
            add('brief-title-mismatch', 'warning', meta['title'], 'Сверьте опубликованный title с согласованным.', 'brief')
    else:
        if not meta['title']:
            add('metadata-title-missing', 'warning', 'brief.title is empty', 'Подготовьте точный title страницы.', 'observation')
        if not meta['description']:
            add('metadata-description-missing', 'warning', 'brief.description is empty', 'Подготовьте полезное описание страницы.', 'observation')
    if meta['title'] and meta['description'] and meta['title'].strip().casefold() == meta['description'].strip().casefold():
        add('metadata-duplicated', 'warning', meta['title'], 'Описание должно дополнять заголовок.', 'observation')
    if len(meta['title']) > 65 or len(meta['description']) > 170:
        add('metadata-truncation-review', 'info', f"title {len(meta['title'])}; description {len(meta['description'])}",
            'Проверьте отображение. Число символов — редакционный ориентир, не правило ранжирования.')

    product = brief.get('page_type') == 'product'
    profile = product_profile(source, brief, kind) if product else None
    if profile:
        product_checks(profile, brief, add, product_index, product_label)
    copy = profile['body'] if profile else text
    originality = {'sources_checked': 0, 'matches': []}
    if external is not None:
        originality = external.check(brief.get('url', ''), copy)
        for hit in originality['matches']:
            add('external-prose-match', 'warning', hit['example'] + ' — ' + hit['url'],
                'Сверьте контекст. Сохраните точные параметры, добавьте собственное объяснение выбора товара.',
                'local-corpus')
            findings[-1]['sources'] = [hit['url']]
    originality['search_phrases'] = overlap_module().probes(copy) if product or external or require_external else []
    originality['required'] = require_external
    search = links = None
    if snapshot is not None:
        search = search_context(snapshot, brief.get('url'), text)
    if catalog is not None:
        conflict = any(f['rule'] == 'product-model-conflict' for f in findings)
        links = catalog.plan(source, kind, brief.get('url', ''), conflict)
        for link in links['links']:
            add('internal-link-missing', 'warning', link['anchor'] + ' → ' + link['url'],
                'Добавьте ссылку из черновика после проверки контекста или обоснуйте исключение.')
        for note in links['review']:
            add('internal-link-review', 'warning', note, 'Сверьте точную модификацию и назначение упоминания.')
    if corpus:
        def shingles(value):
            ts = tokens(value)
            return {tuple(ts[i:i+5]) for i in range(len(ts)-4)}
        current = shingles(text)
        for label, other in corpus:
            other_set = shingles(other)
            coverage = len(current & other_set) / max(1, len(current))
            if len(current) >= 30 and coverage >= 0.8:
                add('local-corpus-overlap', 'warning', f'{label}: {coverage:.1%} of draft 5-grams overlap',
                    'Сверьте назначение дубля и авторство. Это сравнение предоставленного корпуса, не проверка уникальности всего интернета.', 'local-corpus')

    missing_context = [key for key in ['query', 'audience', 'intent', 'page_type'] if not brief.get(key)]
    if require_external and not originality['sources_checked']:
        missing_context.append('external_sources')
    editorial = {'score': None, 'coverage': 0, 'reviewer': None, 'issues': [], 'claim_checks': []}
    valid_review = False
    waiver_ids = set()
    if review is not None:
        if review.get('content_sha256') != sha(source) or review.get('brief_sha256') != brief_hash(brief) or (previous is not None and review.get('previous_sha256') != sha(previous)):
            editorial['issues'].append('Review is stale: content, brief or comparison-source hash differs.')
        else:
            total, complete = 0.0, True
            if not isinstance(review.get('reviewer'), str) or not review['reviewer'].strip():
                complete = False
                editorial['issues'].append('Reviewer is missing.')
            criteria = review.get('criteria', {})
            if not isinstance(criteria, dict):
                raise ValueError('review.criteria must be an object')
            for key, weight in RUBRIC.items():
                entry = criteria.get(key, {})
                if not isinstance(entry, dict):
                    raise ValueError(f'review.criteria.{key} must be an object')
                grade = entry.get('grade')
                evidence, note = entry.get('evidence'), entry.get('note')
                if type(grade) is not int or not 0 <= grade <= 4 or not isinstance(evidence, str) or not evidence.strip() or evidence not in source or not isinstance(note, str) or not note.strip():
                    complete = False
                    editorial['issues'].append(f'{key}: needs grade 0–4, a verbatim source quote, and an explanation.')
                    continue
                editorial['coverage'] += weight
                total += weight * grade / 4
                if grade < 3:
                    add('editorial:' + key, 'warning', evidence, note, 'editorial-review')
            policies = review.get('policies', {})
            if not isinstance(policies, dict):
                raise ValueError('review.policies must be an object')
            for key in POLICIES:
                item = policies.get(key, {})
                if not isinstance(item, dict) or item.get('status') not in {'pass', 'revise', 'block'} or not isinstance(item.get('note'), str) or not item['note'].strip():
                    complete = False
                    editorial['issues'].append(f'{key}: policy assessment unavailable.')
                elif item['status'] != 'pass':
                    add('policy:' + key, 'blocker' if item['status'] == 'block' else 'warning', item['note'],
                        'Исправьте конкретное нарушение или замечание редактора.', 'editorial-review', [key])
            claim_checks = review.get('claim_checks')
            if not isinstance(claim_checks, list) or not claim_checks:
                complete = False
                editorial['issues'].append('Claim/source review is missing.')
            else:
                for claim in claim_checks:
                    if not isinstance(claim, dict) or claim.get('verdict') not in {'verified', 'not_applicable', 'unverified', 'false'} or not isinstance(claim.get('claim'), str) or not claim['claim'].strip() or not isinstance(claim.get('source'), str) or not claim['source'].strip():
                        complete = False
                        editorial['issues'].append('Claim check needs claim, source/rationale and verdict.')
                    elif claim['verdict'] in {'unverified', 'false'}:
                        add('claim:' + claim['verdict'], 'blocker' if claim['verdict'] == 'false' else 'warning', claim['claim'],
                            'Исправьте ложное утверждение или получите подтверждение.', 'editorial-review')
                editorial['claim_checks'] = claim_checks
            valid_review = complete
            editorial['score'] = round(total, 1) if complete else None
            editorial['reviewer'] = review.get('reviewer')
            waivers = review.get('waivers', [])
            if not isinstance(waivers, list):
                raise ValueError('review.waivers must be an array')
            for item in waivers:
                if isinstance(item, dict) and isinstance(item.get('reason'), str) and item['reason'].strip():
                    waiver_ids.add(item.get('id'))
    else:
        editorial['issues'].append('Editorial assessment has not been supplied.')
    for item in findings:
        if item['id'] in waiver_ids and item['severity'] != 'blocker' and item['origin'] in {'heuristic', 'comparison', 'local-corpus', 'brief'}:
            item['waived'] = True
            item['waiver_reason'] = next(w['reason'] for w in review['waivers'] if w.get('id') == item['id'])
    active = [f for f in findings if not f['waived']]
    blockers = [f for f in active if f['severity'] == 'blocker']
    warnings = [f for f in active if f['severity'] == 'warning']
    if blockers:
        status = 'BLOCK'
    elif warnings:
        status = 'REVISE'
    elif missing_context or not valid_review:
        status = 'NEEDS_REVIEW'
    elif editorial['score'] < 80:
        status = 'REVISE'
    else:
        status = 'READY'
    automatic = [f for f in active if f['origin'] != 'editorial-review']
    lint_counts = Counter(f['severity'] for f in automatic)
    metadata_rules = {'product-cut-title', 'product-cut-description', 'product-shared-title',
                      'product-shared-offer', 'product-title-model', 'brief-title-mismatch'}
    for finding in findings:
        rule = finding['rule']
        if rule.startswith('internal-link-'):
            finding['area'] = 'links'
        elif rule.startswith(('metadata-', 'html:missing-title', 'html:missing-description')) or rule in metadata_rules:
            finding['area'] = 'metadata'
        elif finding['origin'] == 'editorial-review':
            finding['area'] = 'editorial'
        elif rule.startswith(('html:', 'yandex-')):
            finding['area'] = 'technical'
        else:
            finding['area'] = 'content'
    areas = Counter(f['area'] for f in automatic if f['severity'] in {'warning', 'blocker'})
    batch_size = (product_index['size'] if product_index else 1) if product else 0
    lint_score = max(0, 100 - 25*lint_counts['blocker'] - 5*lint_counts['warning'])
    return {
        'schema_version': '1.3', 'external_overlap': originality, 'yandex': search, 'internal_links': links, 'content_sha256': sha(source), 'brief_sha256': brief_hash(brief),
        'gate': status, 'gate_scope': 'editorial content publication; not search-engine approval',
        'automatic_counts': dict(lint_counts), 'automatic_issues_by_area': dict(areas),
        'product_batch_size': batch_size,
        'lint_score': lint_score, 'lint_score_meaning': 'Local heuristic, not Google/Yandex score or AI probability.',
        'editorial': editorial, 'missing_context': missing_context,
        'metrics': {'words': len(words), 'sentences': len(sentences), 'long_sentences': len(long_sentences),
                    'keyword_matches': keyword_stats, 'title_chars': len(meta['title']), 'description_chars': len(meta['description'])},
        'findings': findings, 'metadata': meta, 'technical': technical, 'ru_style': ru_style, 'revision_comparison': revision,
        'not_checked': (['cross-product duplicates'] if batch_size == 1 else []) +
                       ['live indexation and crawling', 'other rankings and conversions' if search else 'rankings and conversions', 'field Core Web Vitals',
                        'web-wide originality', 'AI authorship', 'semantic truth beyond reviewer evidence',
                        'complete Google/Yandex policy coverage and site-wide context'],
    }


def markdown_report(results: list[dict]) -> str:
    lines = ['# SEO Content Gate', '', 'Редакционный допуск к публикации; не прогноз позиций.', '']
    for result in results:
        lines += [f"## {result['file']}", '', f"**{result['gate']}** · автоматических предупреждений {result['automatic_counts'].get('warning', 0)}, блокеров {result['automatic_counts'].get('blocker', 0)} · редакционная оценка {result['editorial']['score'] if result['editorial']['score'] is not None else 'не проведена'}", '']
        areas = result['automatic_issues_by_area']
        if result['product_batch_size']:
            lines += [f"Карточек в сравнении {result['product_batch_size']}. Замечаний по тексту {areas.get('content', 0)}, по метаданным {areas.get('metadata', 0)}.", '']
            if result['product_batch_size'] == 1:
                lines += ['Без соседних карточек совпадения между товарами не проверены.', '']
        checked = result['external_overlap']
        if checked['sources_checked'] or checked['required'] or checked['search_phrases']:
            lines.append(f"Внешних источников сопоставлено {checked['sources_checked']}. Совпадений по источникам {len(checked['matches'])}.")
            if not checked['sources_checked']:
                lines.append('Внешняя проверка не проведена.')
            elif not checked['matches']:
                lines.append('В указанных образцах длинных дословных совпадений не найдено.')
        stats = result['yandex']
        if stats and stats['status'] == 'observed':
            lines.append(f"Яндекс {stats['start']} — {stats['end']}. Показы {stats['impressions']}, клики {stats['clicks']}, средняя позиция {stats['position']}.")
            for row in stats['opportunities']:
                lines.append(f"- {row['query']} · позиция {row['position']} · показов {row['impressions']}. {row['action']} Слова для сверки — {', '.join(row['terms_to_review']) or 'нет'}.")
        elif stats:
            lines.append('Яндекс не вернул строку для этой страницы.')
        if result['internal_links']:
            for link in result['internal_links']['links']:
                lines.append(f"- Предлагаемая ссылка `{link['html']}`")
        for finding in result['findings']:
            state = 'обоснованное исключение' if finding['waived'] else finding['severity']
            lines += [f"- **{state} / {finding['rule']}**: {finding['evidence']}", f"  {finding['action']}"]
        lines += ['', 'Непроверенные области: ' + '; '.join(result['not_checked']), '']
        lines += ['Редакционная проверка: ' + '; '.join(result['editorial']['issues']), '']
    return '\n'.join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for command in ['audit', 'review-template']:
        p = sub.add_parser(command)
        p.add_argument('inputs', type=Path, nargs='+')
        p.add_argument('--brief', type=Path)
        p.add_argument('--review', type=Path)
        p.add_argument('--headers', type=Path)
        p.add_argument('--against', type=Path)
        p.add_argument('--corpus', type=Path)
        if command == 'audit':
            p.add_argument('--sources', type=Path)
            p.add_argument('--require-external', action='store_true')
            p.add_argument('--catalog', type=Path)
            p.add_argument('--yandex', type=Path)
        p.add_argument('--format', choices=['json', 'markdown'], default='json')
        p.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    try:
        paths = []
        for path in args.inputs:
            paths.extend(sorted(p for p in path.rglob('*') if p.suffix.lower() in {'.md', '.txt', '.html', '.htm'})) if path.is_dir() else paths.append(path)
        if not paths:
            raise ValueError('No supported input files')
        if len(paths) > 1 and (args.review or args.against or args.headers):
            raise ValueError('For batches use per-file review sidecars; --review/--against/--headers require one input')
        results = []
        protected_paths = {p.resolve() for p in paths}
        protected_paths.update(p.resolve() for p in [args.brief, args.review, args.against, args.headers] if p)
        catalog = snapshot = external = None
        if args.command == 'audit':
            protected_paths.update(p.resolve() for p in (args.catalog, args.yandex, args.sources) if p)
            if args.sources:
                external = overlap_module().Sources(json_file(args.sources))
            catalog = load_catalog(args.catalog) if args.catalog else None
            if args.yandex:
                snapshot = json.loads(args.yandex.read_text(encoding='utf-8-sig'))
                if not isinstance(snapshot, dict):
                    raise ValueError('Invalid snapshot')
        documents = []
        product_index = {'size': 0, 'matches': defaultdict(list)}
        for path in {p.resolve(): p for p in paths}.values():
            source = read(path)
            side_brief, side_review = path.with_suffix('.brief.json'), path.with_suffix('.review.json')
            brief_path = args.brief or (side_brief if side_brief.exists() else None)
            review_path = args.review or (side_review if side_review.exists() else None)
            protected_paths.update(p.resolve() for p in [brief_path, review_path] if p)
            brief = json_file(brief_path) if brief_path else {}
            validate_brief(brief)
            if args.command == 'review-template':
                if len(paths) != 1:
                    raise ValueError('review-template requires exactly one input')
                output = review_template(source, brief, read(args.against) if args.against else None)
                break
            kind = 'html' if path.suffix.lower() in {'.html', '.htm'} else 'markdown'
            documents.append((path, source, brief, review_path, kind))
            if brief.get('page_type') == 'product':
                product_index['size'] += 1
                for key in dict.fromkeys(product_keys(product_profile(source, brief, kind))):
                    product_index['matches'][key].append(str(path))
        for path, source, brief, review_path, kind in documents:
            corpus = [(p.name, read(p)) for p in sorted(args.corpus.glob('*.txt'))] if args.corpus else None
            result = audit(source, brief, json_file(review_path) if review_path else None,
                           kind=kind, external=external, require_external=args.require_external,
                           catalog=catalog, snapshot=snapshot, product_index=product_index, product_label=str(path),
                           headers=json_file(args.headers) if args.headers else None,
                           previous=read(args.against) if args.against else None, corpus=corpus)
            result['file'] = str(path)
            results.append(result)
        if args.command == 'audit':
            output = {'results': results, 'ready': all(r['gate'] == 'READY' for r in results)}
        rendered = markdown_report(results) if args.format == 'markdown' and args.command == 'audit' else json.dumps(output, ensure_ascii=False, indent=2)
        if args.output:
            if args.output.resolve() in protected_paths:
                raise ValueError('Output must not overwrite an input, brief or review')
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered + '\n', encoding='utf-8')
        else:
            print(rendered)
        return 0 if args.command == 'review-template' or output['ready'] else 1
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(json.dumps({'error': str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
