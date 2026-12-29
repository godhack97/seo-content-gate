from test_gate import BRIEF, approved, gate
import unittest

PAGE = 'https://shop.example/tools/'
BR = dict(BRIEF, url=PAGE, page_type='product')
COPY = ('Перед подбором крепления измерьте расстояние между отверстиями и проверьте свободное место '
        'для поворота рукоятки внутри корпуса.')
URL = 'https://source.example/catalog/'


def sources(text=COPY, url=URL):
    return gate.overlap_module().Sources({'sources': [{'url': url, 'text': text}]})


class ExternalTests(unittest.TestCase):
    def test_partial_match_survives_case_and_punctuation(self):
        text = '# Список деталей\n' + COPY.upper().replace(' И ', ', и ') + ' Возможна замена.'
        result = gate.audit(text, BR, approved(text, BR), external=sources())
        self.assertEqual(result['gate'], 'REVISE')
        match, = result['external_overlap']['matches']
        self.assertEqual(match['url'], URL)
        self.assertEqual(match['matched_tokens'], len(COPY.split()))
        self.assertEqual(next(f for f in result['findings'] if f['rule'] == 'external-prose-match')['sources'], [URL])

    def test_no_penalty_for_parameter_table(self):
        text = 'Мощность двигателя 350 Вт\nОбороты двигателя 7000 об/мин\nДлина кабеля 3 м\nМасса 2 кг'
        self.assertEqual(sources(text).check(PAGE, text)['matches'], [])

    def test_no_match_from_heading_or_quoted_code(self):
        result = gate.audit('# ' + COPY + '\n> ' + COPY + '\nРабочая высота указана в паспорте.', BR, external=sources())
        self.assertFalse(result['external_overlap']['matches'])

    def test_missing_sources_do_not_clear_required_mode(self):
        for external in [None, sources(url='https://www.shop.example/copy/'),
                         sources(url='https://m.shop.example/product/'), sources(text='Два слова')]:
            result = gate.audit(COPY, BR, approved(COPY, BR), external=external, require_external=True)
            self.assertEqual(result['gate'], 'NEEDS_REVIEW')
            self.assertIn('external_sources', result['missing_context'])

    def test_separate_products_do_not_share_matches(self):
        index = sources()
        self.assertTrue(index.check(PAGE, COPY)['matches'])
        self.assertFalse(index.check(PAGE, 'Работает с мелкими деталями.')['matches'])

    def test_invalid_source_and_missing_page(self):
        with self.assertRaises(ValueError):
            sources(url='file:///tmp/file.txt')
        with self.assertRaises(ValueError):
            gate.audit(COPY, BRIEF, external=sources())
