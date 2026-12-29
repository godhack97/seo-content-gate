import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_gate import BRIEF, ROOT, approved, gate

PRODUCT = {**BRIEF, 'page_type': 'product', 'query': 'Насос ZX-45',
           'title': 'Насос ZX-45', 'description': 'Для чистой воды. Напор до 10 м.'}
GOOD = '# Насос ZX-45\n\nДля чистой воды. Напор до 10 м.'


def rules(result):
    return {f['rule'] for f in result['findings']}


class ProductTests(unittest.TestCase):
    def test_short_copy_and_explicit_comparison_are_allowed(self):
        for text in [GOOD, GOOD + ' У модели ZX-450 другой выход.',
                     '# Насос ZX-45\nМодель ZX-450 совместима с ZX-45.']:
            result = gate.audit(text, PRODUCT)
            self.assertEqual(result['gate'], 'NEEDS_REVIEW')
            self.assertIn('cross-product duplicates', result['not_checked'])

    def test_opening_variant_conflict_even_with_review(self):
        text = '# Насос ZX-45\nМодель ZX-45-B для чистой воды.'
        result = gate.audit(text, PRODUCT, approved(text, PRODUCT))
        self.assertIn('product-model-conflict', rules(result))
        self.assertEqual(result['gate'], 'REVISE')
        self.assertEqual(result['automatic_issues_by_area'], {'content': 1})

    def test_no_prefix_match_in_title(self):
        result = gate.audit(GOOD, dict(PRODUCT, title='Насос ZX-450'))
        self.assertIn('product-title-model', rules(result))
        self.assertEqual(result['automatic_issues_by_area'], {'metadata': 1})

    def test_digression_and_universal_claim(self):
        text = GOOD + ' В нашем каталоге представлены разные виды изделий. ' + ' '.join(
            f'Раздел {i} объединяет оборудование и аксессуары для дома.' for i in range(10))
        self.assertIn('product-catalog-digression', rules(gate.audit(text, PRODUCT)))
        self.assertNotIn('product-catalog-digression', rules(gate.audit(text, BRIEF)))
        self.assertIn('product-universal-claim', rules(gate.audit(GOOD + ' Идеально подойдёт для любых задач.', PRODUCT)))

    def test_empty_praise_differs_from_a_concrete_use_case(self):
        text = '# Насос ZX-45\nИдеальный выбор. Безупречное качество.'
        self.assertIn('product-empty-praise', rules(gate.audit(text, PRODUCT)))
        self.assertNotIn('product-empty-praise', rules(gate.audit(GOOD, PRODUCT)))

    def test_adjacent_repeated_feature(self):
        text = GOOD + '\nВ комплект входит провод.\nВ комплект входит провод.'
        self.assertIn('product-repeated-line', rules(gate.audit(text, PRODUCT)))

    def test_html_uses_real_fields(self):
        text = '<title>Насос ZX… | Shop</title><main><h1>Насос ZX-45</h1><p>Модель ZX-49 для воды.</p></main>'
        self.assertTrue({'product-cut-title', 'product-model-conflict'} <= rules(gate.audit(text, PRODUCT, kind='html')))

    def test_selection_topics_use_body_and_allow_synonyms(self):
        brief = dict(PRODUCT, selection_topics={'среда': ['воды', 'жидкости'], 'размер': ['5 м']})
        result = gate.audit(GOOD + ' Длина кабеля 15 м.', brief)
        self.assertEqual([f['evidence'] for f in result['findings'] if f['rule'] == 'product-selection-topic'], ['размер'])
        with self.assertRaises(ValueError):
            gate.audit(GOOD, dict(PRODUCT, selection_topics={'среда': []}))

    def test_review_cannot_change_automatic_score(self):
        review = approved(GOOD, PRODUCT)
        review['claim_checks'][0]['verdict'] = 'false'
        result = gate.audit(GOOD, PRODUCT, review)
        self.assertEqual(result['gate'], 'BLOCK')
        self.assertEqual(result['lint_score'], gate.audit(GOOD, PRODUCT)['lint_score'])

    def test_cli_batch_finds_duplicates_but_preserves_numbers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i, size in enumerate([20, 20, 25]):
                text = (f'# Pump Z-{i}\nOutlet {size} mm. '
                        'The kit includes a cable and a small case for storage in a dry room away from children.')
                brief = dict(PRODUCT, title='Pump Z… | Shop' if i < 2 else 'Pump Z-2',
                             description=f'Z-{i} Buy this pump in our store with delivery to your home or office.')
                (root / f'{i}.md').write_text(text)
                (root / f'{i}.brief.json').write_text(json.dumps(brief))
            proc = subprocess.run([sys.executable, str(ROOT / 'scripts/seo_content_gate.py'), 'audit', tmp,
                                   str(root / '0.md')], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            a, b, c = json.loads(proc.stdout)['results']
            for row in (a, b):
                self.assertEqual(row['product_batch_size'], 3)
                self.assertTrue({'product-shared-title', 'product-shared-body', 'product-cut-title'} <= rules(row))
            self.assertFalse({'product-shared-title', 'product-shared-body'} & rules(c))
            self.assertTrue({'product-shared-prose', 'product-shared-offer'} <= rules(c))
            self.assertEqual(c['gate'], 'NEEDS_REVIEW')
