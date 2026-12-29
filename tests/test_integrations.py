import json
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from test_gate import ROOT, BRIEF, gate, approved

sys.path.insert(0, str(ROOT / 'scripts'))
import yandex_webmaster as ya
from catalog_links import Catalog, merge

SITE = 'https://store.example'
A, B = SITE+'/a/', SITE+'/b/'
BR = dict(BRIEF, url=A, page_type='product', title='Насос ZX-55')
SOURCE = '# Насос ZX-55\nДля чистой воды. В сравнении с ZX-66 отличается расходом.'


def item(code, url, **override):
    base = dict(ID=code, NAME='Насос '+code, ACTIVE='Y', DETAIL_PAGE_URL=url,
                SKU=code, status=200, canonical=url, indexable=True)
    return {**base, **override}


def catalog(**kw):
    return Catalog({'items': [item('ZX-55', A), item('ZX-66', B, **kw)]})


class Links(unittest.TestCase):
    def test_bitrix_code_and_id_must_match(self):
        record = dict(ID=1, IBLOCK_ID=2, CODE='alpha', NAME='A pump', ACTIVE='Y')
        info = dict(item('ZX-55', A), IBLOCK_ID='2', CODE='alpha')
        self.assertEqual(merge([dict(items=[record])], {'1': info})['items'][0]['ID'], '1')
        with self.assertRaises(ValueError):
            merge([dict(items=[record])], {'1': dict(info, CODE='stale')})

    def test_link_blocks_stale_review_and_is_idempotent(self):
        result = gate.audit(SOURCE, BR, approved(SOURCE, BR), catalog=catalog())
        self.assertEqual(result['gate'], 'REVISE')
        draft = result['internal_links']['draft']
        self.assertIn('[ZX-66](' + B + ')', draft)
        self.assertFalse(gate.audit(draft, BR, catalog=catalog())['internal_links']['links'])

    def test_ambiguity_and_ineligible(self):
        for opts in [dict(ACTIVE='N'), dict(status=404), dict(canonical=A), dict(indexable=False),
                     dict(DETAIL_PAGE_URL='https://other.example/b/', canonical='https://other.example/b/')]:
            plan = catalog(**opts).plan(SOURCE, 'markdown', A)
            self.assertFalse(plan['links'])
            self.assertTrue(plan['review'])
        c = Catalog(dict(items=[item('ZX-55', A), item('ZX-66', B), item('ZX-66', SITE+'/c/')]))
        self.assertFalse(c.plan(SOURCE, 'markdown', A)['links'])

    def test_html_safe_and_one_per_target(self):
        src = '<h1>ZX-66</h1><code>ZX-66</code><p>Сравнение ZX-55 с ZX-66 и ZX-66.</p>'
        plan = catalog().plan(src, 'html', A)
        self.assertEqual(plan['draft'].count('<a '), 1)
        self.assertIn('<code>ZX-66</code>', plan['draft'])
        self.assertFalse(catalog().plan(plan['draft'], 'html', A)['links'])
        linked = '<a href="/b/">См. здесь</a>' + src
        self.assertFalse(catalog().plan(linked, 'html', A)['links'])

    def test_wrong_model_and_negation(self):
        for text in ['# ZX-55\nМодель ZX-66 отличается весом.', '# ZX-55\nНе подходит к ZX-66.']:
            res = gate.audit(text, BR, catalog=catalog())
            self.assertFalse(res['internal_links']['links'])
            self.assertTrue(res['internal_links']['review'])

    def test_skip_code_self_and_partial_sku(self):
        text = '# ZX-66\nСравнение ZX-55 и ZX-66-L. ' + chr(96)+'ZX-66'+chr(96)
        self.assertFalse(catalog().plan(text, 'markdown', A)['links'])

    def test_unknown_reference(self):
        self.assertTrue(catalog().plan('Деталь с номером 123456.', 'markdown', A)['review'])


def row(kind, label, date='2026-03-01', pos=15, imp=4):
    return dict(text_indicator={'type': kind, 'value': label},
                statistics=[dict(date=date, field=k, value=v) for k, v in
                            [('IMPRESSIONS', imp), ('POSITION', pos), ('CLICKS', 1)]])


def snap(day, pos=15):
    return ya.snapshot([A, B], lambda path, kind: [] if path == '/b/' else
                       [row(kind, path if kind == 'URL' else 'насос ZX-77 фильтр', day, pos)])


class Yandex(unittest.TestCase):
    def test_weighted_position_missing_is_not_zero(self):
        data = row('URL', '/a/', pos=5, imp=9)
        data['statistics'].extend(row('URL', '/a/', '2026-03-02', 25, 1)['statistics'])
        self.assertEqual(ya.metrics(data)['position'], 7)
        data['statistics'][1]['value'] = None
        self.assertEqual(ya.metrics(data)['position'], 25)
        self.assertEqual(ya.metrics(data)['positioned_impressions'], 1)

    def test_no_data_and_foreign_model(self):
        snapshot = snap('2026-03-01')
        res = gate.audit(SOURCE, BR, snapshot=snapshot)
        self.assertEqual(res['gate'], 'NEEDS_REVIEW')
        opportunity = res['yandex']['opportunities'][0]
        self.assertEqual(opportunity['models_to_review'], ['ZX-77'])
        self.assertIn('фильтр', opportunity['terms_to_review'])
        self.assertEqual(gate.search_context(snapshot, B, '')['status'], 'no_row')
        with self.assertRaises(ValueError):
            gate.search_context(snapshot, SITE+'/unrelated/', '')

    def test_window_guard_and_null_delta(self):
        first, second = snap('2026-03-01'), snap('2026-03-02', 9)
        changes = ya.compare(first, second)['pages']
        self.assertEqual(changes[A]['delta']['position'], -6)
        self.assertIsNone(changes[B]['delta'])
        self.assertEqual(list(changes[A]['queries'].values())[0]['delta']['position'], -6)
        with self.assertRaises(ValueError):
            ya.compare(first, first)
        with self.assertRaises(ValueError):
            ya.compare(first, dict(second, site='https://other.example'))

    def test_cli_writes_and_compares_private_snapshots(self):
        with tempfile.TemporaryDirectory() as d:
            first, second, result = [Path(d)/name for name in ('first', 'second', 'result')]
            for filename, day in [(first, '2026-03-01'), (second, '2026-03-02')]:
                def read(session, url, path, indicator):
                    return [row(indicator, path if indicator == 'URL' else 'pump', day)]
                with patch.dict(ya.os.environ, {'YANDEX_WEBMASTER_TOKEN': 'synthetic-only'}), patch.object(
                        ya, 'endpoint', return_value='endpoint'), patch.object(
                        ya, 'fetch_rows', side_effect=read), patch.object(
                        sys, 'argv', ['ya', 'snapshot', '--url', A, '--output', str(filename)]):
                    ya.main()
                    self.assertNotIn('synthetic-only', filename.read_text())
                    with self.assertRaises(ValueError):
                        ya.main()
            with patch.object(sys, 'argv', ['ya', 'compare', str(first), str(second), '--output', str(result)]):
                ya.main()
            self.assertEqual(json.loads(result.read_text())['pages'][A]['delta']['clicks'], 0)

    def test_pagination_and_exact_page_filter(self):
        replies = [dict(count=2, text_indicator_to_statistics=[row('QUERY', q)]) for q in ['a', 'b']]
        with patch.object(ya, 'request', side_effect=replies) as call:
            self.assertEqual(len(ya.fetch_rows(None, 'endpoint', '/a/', 'QUERY')), 2)
            params = call.call_args.args[2]
            self.assertEqual(params['offset'], 1)
            self.assertEqual(params['filters']['text_filters'][0]['operation'], 'TEXT_MATCH')
            self.assertEqual(params['search_location'], 'WEB_LOCATION')

    def test_exact_verified_origin_and_no_token_in_error(self):
        hosts = [dict(ascii_host_url=SITE+'.other/', verified=True, host_id='other'),
                 dict(ascii_host_url=SITE+'/', verified=True, host_id='https:store.example:443')]
        with patch.object(ya, 'request', side_effect=[{'user_id': 1}, {'hosts': hosts}]):
            self.assertIn('/https:store.example:443/query-analytics/list', ya.endpoint(None, SITE))
        client = Mock()
        client.request.return_value = Mock(status_code=302, text='secret')
        with self.assertRaises(ValueError) as error:
            ya.request(client, ya.API)
        self.assertFalse(client.request.call_args.kwargs['allow_redirects'])
        self.assertNotIn('secret', str(error.exception))
