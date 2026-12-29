#!/usr/bin/env python3
"""Offline RU/EN content lint + evidence-bound editorial publication gate."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import sys
from collections import Counter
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
          corpus: list[tuple[str, str]] | None = None) -> dict:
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
    lint_score = max(0, 100 - 25*len(blockers) - 5*len(warnings))
    return {
        'schema_version': '1.0', 'content_sha256': sha(source), 'brief_sha256': brief_hash(brief),
        'gate': status, 'gate_scope': 'editorial content publication; not search-engine approval',
        'lint_score': lint_score, 'lint_score_meaning': 'Local heuristic, not Google/Yandex score or AI probability.',
        'editorial': editorial, 'missing_context': missing_context,
        'metrics': {'words': len(words), 'sentences': len(sentences), 'long_sentences': len(long_sentences),
                    'keyword_matches': keyword_stats, 'title_chars': len(meta['title']), 'description_chars': len(meta['description'])},
        'findings': findings, 'metadata': meta, 'technical': technical, 'ru_style': ru_style, 'revision_comparison': revision,
        'not_checked': ['live indexation and crawling', 'rankings and conversions', 'field Core Web Vitals',
                        'web-wide originality', 'AI authorship', 'semantic truth beyond reviewer evidence',
                        'complete Google/Yandex policy coverage and site-wide context'],
    }


def markdown_report(results: list[dict]) -> str:
    lines = ['# SEO Content Gate', '', 'Редакционный допуск к публикации; не прогноз позиций.', '']
    for result in results:
        lines += [f"## {result['file']}", '', f"**{result['gate']}** · автоматическая оценка {result['lint_score']}/100 · редакционная оценка {result['editorial']['score'] if result['editorial']['score'] is not None else 'не проведена'}", '']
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
        for path in paths:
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
            corpus = [(p.name, read(p)) for p in sorted(args.corpus.glob('*.txt'))] if args.corpus else None
            result = audit(source, brief, json_file(review_path) if review_path else None,
                           kind='html' if path.suffix.lower() in {'.html', '.htm'} else 'markdown',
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
