import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('gate', ROOT / 'scripts/seo_content_gate.py')
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
GOOD = 'Диагностика занимает 40 минут. Мастер проверяет давление масла и сообщает обнаруженные неисправности до согласования ремонта.'
BRIEF = {'query': 'диагностика двигателя', 'audience': 'владельцы автомобилей', 'intent': 'transactional',
         'page_type': 'service', 'title': 'Диагностика двигателя в Москве',
         'description': 'Условия проверки двигателя и запись на диагностику в мастерскую.'}


def approved(source=GOOD, brief=None):
    brief = BRIEF if brief is None else brief
    result = gate.review_template(source, brief)
    result['reviewer'] = 'Synthetic test reviewer'
    for entry in result['criteria'].values():
        entry.update(grade=4, evidence=source, note='Synthetic test assessment; not a real-world claim.')
    for entry in result['policies'].values():
        entry.update(status='pass', note='Only the synthetic text is in scope.')
    result['claim_checks'] = [{'claim': '40 минут', 'source': 'Synthetic approved input', 'verdict': 'verified'}]
    return result


class GateTests(unittest.TestCase):
    def run_audit(self, source=GOOD, **kwargs):
        return gate.audit(source, copy.deepcopy(BRIEF), **kwargs)

    def rules(self, result):
        return {f['rule'] for f in result['findings']}

    def test_clean_text_is_not_automatically_approved(self):
        result = self.run_audit()
        self.assertEqual(result['gate'], 'NEEDS_REVIEW')
        self.assertEqual(result['lint_score'], 100)
        self.assertIsNone(result['editorial']['score'])

    def test_complete_current_review_can_approve(self):
        self.assertEqual(self.run_audit(review=approved())['gate'], 'READY')

    def test_stale_content_review_never_approves(self):
        self.assertEqual(self.run_audit(GOOD + ' Запишитесь по телефону.', review=approved())['gate'], 'NEEDS_REVIEW')

    def test_stale_brief_review_never_approves(self):
        brief = {**BRIEF, 'audience': 'иная аудитория'}
        self.assertEqual(gate.audit(GOOD, brief, approved())['gate'], 'NEEDS_REVIEW')

    def test_template_never_approves(self):
        self.assertIsNone(self.run_audit(review=gate.review_template(GOOD, BRIEF))['editorial']['score'])

    def test_fake_quote_does_not_count_as_evidence(self):
        review = approved()
        review['criteria']['accuracy']['evidence'] = 'Несуществующая цитата'
        self.assertNotEqual(self.run_audit(review=review)['gate'], 'READY')

    def test_boolean_is_not_a_numeric_grade(self):
        review = approved()
        review['criteria']['intent']['grade'] = True
        self.assertIsNone(self.run_audit(review=review)['editorial']['score'])

    def test_unknown_policy_does_not_pass(self):
        review = approved()
        review['policies']['yandex_useful']['status'] = 'unknown'
        self.assertNotEqual(self.run_audit(review=review)['gate'], 'READY')

    def test_low_criterion_never_hides_behind_total_score(self):
        review = approved()
        review['criteria']['style']['grade'] = 2
        self.assertEqual(self.run_audit(review=review)['gate'], 'REVISE')

    def test_false_claim_blocks_even_with_high_grades(self):
        review = approved()
        review['claim_checks'][0]['verdict'] = 'false'
        self.assertEqual(self.run_audit(review=review)['gate'], 'BLOCK')

    def test_unverified_claim_requires_revision(self):
        review = approved()
        review['claim_checks'][0]['verdict'] = 'unverified'
        self.assertEqual(self.run_audit(review=review)['gate'], 'REVISE')

    def test_missing_claim_review_not_ready(self):
        review = approved()
        review['claim_checks'] = []
        self.assertNotEqual(self.run_audit(review=review)['gate'], 'READY')

    def test_empty_content_blocks(self):
        self.assertEqual(self.run_audit('')['gate'], 'BLOCK')

    def test_unfinished_content_blocks(self):
        self.assertEqual(self.run_audit('[TODO: уточнить цену]')['gate'], 'BLOCK')

    def test_punctuation_is_not_an_ai_tell(self):
        self.assertEqual(self.run_audit('Масло — смазочный материал. Давление проверяет мастер.')['findings'], [])

    def test_russian_cliches_are_reported_with_quotes(self):
        result = self.run_audit('В современном мире важно отметить, что нужен индивидуальный подход.')
        self.assertEqual(result['gate'], 'REVISE')
        self.assertTrue({'ru-scene-setting', 'ru-empty-emphasis', 'ru-corporate-filler'} <= self.rules(result))
        self.assertTrue(all(f['evidence'] for f in result['findings']))

    def test_english_cliches_are_reported(self):
        self.assertIn('en-corporate-filler', self.rules(self.run_audit('The product is a game-changer.')))

    def test_code_and_blockquotes_do_not_trigger_style_lint(self):
        text = '> В современном мире\n```text\nиндивидуальный подход\n```\n' + GOOD
        self.assertEqual(self.run_audit(text)['findings'], [])

    def test_morphology_accounts_for_declensions(self):
        self.assertEqual([gate.lemma(w) for w in ['ремонт', 'ремонта', 'ремонтом']], ['ремонт'] * 3)

    def test_russian_abbreviation_not_split_into_extra_sentence(self):
        self.assertEqual(len(list(gate.sentenize('Цена 3 500 руб. Мастер осмотрит двигатель.'))), 2)

    def test_keyword_stuffing_is_review_not_search_penalty(self):
        text = ('Ремонт нужен после осмотра. Цена ремонта согласуется с мастером. Клиенту нужен ремонт. ' * 8)
        result = gate.audit(text, {**BRIEF, 'keywords': ['ремонт']})
        self.assertIn('keyword-repetition-review', self.rules(result))
        self.assertNotEqual(result['gate'], 'BLOCK')

    def test_reference_repetition_does_not_require_cosmetic_rewrite(self):
        text = ('Ремонт нужен после осмотра. Цена ремонта согласуется с мастером. Клиенту нужен ремонт. ' * 8)
        result = gate.audit(text, {**BRIEF, 'keywords': ['ремонт'], 'page_type': 'reference'})
        self.assertFalse(any(f['severity'] == 'warning' for f in result['findings']))

    def test_rewrite_losing_number_is_reported(self):
        self.assertIn('revision-protected-item-lost', self.rules(self.run_audit('Диагностика проводится мастером.', previous=GOOD)))

    def test_rewrite_losing_url_is_reported(self):
        self.assertIn('revision-protected-item-lost', self.rules(self.run_audit(previous=GOOD + ' https://example.com/terms')))

    def test_factual_waiver_is_visible_and_hash_bound(self):
        text = 'Индивидуальный подход зафиксирован в названии архивного документа.'
        first = self.run_audit(text)
        review = approved(text)
        review['waivers'] = [{'id': first['findings'][0]['id'], 'reason': 'Это официальное название документа.'}]
        result = self.run_audit(text, review=review)
        self.assertEqual(result['gate'], 'READY')
        self.assertTrue(result['findings'][0]['waived'])

    def test_blocker_cannot_be_waived(self):
        text = '[TODO: факт]'
        first = self.run_audit(text)
        review = approved(text)
        review['waivers'] = [{'id': first['findings'][0]['id'], 'reason': 'Try to waive'}]
        self.assertEqual(self.run_audit(text, review=review)['gate'], 'BLOCK')

    def test_yandex_noindex_tag_and_comments_are_detected(self):
        source = '<html><body><main><h1>Проверка</h1><noindex>Скрытый фрагмент</noindex><!--noindex-->Другой фрагмент<!--/noindex--></main></body></html>'
        result = self.run_audit(source, kind='html')
        self.assertEqual(result['technical']['yandex_noindex_words'], 4)

    def test_yandex_specific_noindex_blocks_intended_public_page(self):
        source = '<html><head><meta name="yandex" content="noindex"></head><body><h1>Диагностика</h1><p>Проверяем двигатель.</p></body></html>'
        result = gate.audit(source, {**BRIEF, 'intended_indexable': True}, kind='html')
        self.assertIn('yandex-meta-noindex', self.rules(result))
        self.assertEqual(result['gate'], 'BLOCK')

    def test_service_noindex_is_not_an_accidental_public_block(self):
        source = '<html><head><meta name="robots" content="noindex"></head><body><h1>Спасибо</h1><p>Заявка отправлена.</p></body></html>'
        result = gate.audit(source, {**BRIEF, 'intended_indexable': False}, kind='html')
        self.assertFalse(any(f['severity'] == 'blocker' for f in result['findings']))

    def test_yandex_allow_overrides_prohibition_in_meta(self):
        source = '<html><head><meta name="yandex" content="noindex"><meta name="robots" content="all"></head><body><h1>Диагностика</h1></body></html>'
        result = gate.audit(source, {**BRIEF, 'intended_indexable': True}, kind='html')
        self.assertNotIn('yandex-meta-noindex', self.rules(result))
        self.assertFalse(result['technical']['yandex_meta_indexing']['disallowed'])

    def test_google_and_yandex_can_interpret_meta_differently(self):
        source = '<html><head><meta name="robots" content="noindex"><meta name="robots" content="all"></head><body><h1>Диагностика</h1></body></html>'
        result = gate.audit(source, {**BRIEF, 'intended_indexable': True}, kind='html')
        self.assertFalse(result['technical']['yandex_meta_indexing']['disallowed'])
        self.assertIn('html:noindex', self.rules(result))

    def test_missing_headers_remain_unchecked(self):
        result = self.run_audit('<html><body><h1>Диагностика</h1></body></html>', kind='html')
        self.assertIn('noindex-header', {f['id'] for f in result['technical']['not_checked']})

    def test_local_corpus_overlap_is_not_web_plagiarism_claim(self):
        text = ' '.join('термин' + str(i) for i in range(60))
        # Unique Russian words are unnecessary: enough distinct word shingles suffice.
        text = ' '.join(['мастер проверяет масло перед запуском двигателя клиент согласует ремонт после осмотра',
                         'диагностика включает проверку давления специалист записывает результаты и составляет перечень работ',
                         'осмотр позволяет выявить утечки повреждения корпуса следы перегрева и посторонние шумы',
                         'перед визитом сообщите модель автомобиля год выпуска пробег характер неисправности и условия появления'])
        result = self.run_audit(text, corpus=[('provided.txt', text)])
        self.assertIn('local-corpus-overlap', self.rules(result))
        self.assertIn('web-wide originality', result['not_checked'])

    def test_supplied_content_never_triggers_network(self):
        with patch('socket.socket.connect', side_effect=AssertionError('Network forbidden')):
            self.run_audit(GOOD)
            self.run_audit('<html><body><h1>Текст</h1><p>Содержимое.</p></body></html>', kind='html')

    def test_revision_changed_unit_is_reported(self):
        result = self.run_audit('Диагностика занимает 40 часов.', previous='Диагностика занимает 40 минут.')
        self.assertIn('humanizer:revision:unit', self.rules(result))

    def test_revision_lost_negation_is_reported(self):
        result = self.run_audit('Ремонт включён в диагностику.', previous='Ремонт не включён в диагностику.')
        self.assertIn('humanizer:revision:inverted', self.rules(result))

    def test_revision_lost_condition_is_reported(self):
        result = self.run_audit('Мастер начнёт ремонт.', previous='Если клиент согласует стоимость, мастер начнёт ремонт.')
        self.assertIn('humanizer:revision:modality', self.rules(result))

    def test_revision_moving_condition_is_allowed(self):
        result = self.run_audit('Маршруты оптимизируют, если бюджет согласуют.', previous='Если бюджет согласуют, маршруты оптимизируют.')
        self.assertEqual(result['revision_comparison']['errors'], [])
        self.assertEqual(result['revision_comparison']['checks'], [])

    def test_dense_dashes_do_not_reduce_lint_score(self):
        result = self.run_audit('Масло — смазочный материал. Давление — измеряемая величина. Двигатель — агрегат. Осмотр — первый этап.')
        self.assertEqual(result['lint_score'], 100)

    def test_isolated_soft_style_word_does_not_block(self):
        result = self.run_audit('Код ошибки не является основанием для замены детали.')
        hits = [f for f in result['findings'] if f['rule'] == 'humanizer:style:yavlyaetsya']
        self.assertTrue(hits)
        self.assertEqual(hits[0]['severity'], 'info')
        self.assertEqual(result['lint_score'], 100)

    def test_review_of_rewrite_binds_original(self):
        review = approved()
        result = self.run_audit(review=review, previous=GOOD)
        self.assertNotEqual(result['gate'], 'READY')
        review['previous_sha256'] = gate.sha(GOOD)
        self.assertEqual(self.run_audit(review=review, previous=GOOD)['gate'], 'READY')


class CLITests(unittest.TestCase):
    def test_batch_has_individual_verdicts_and_failure_exit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name, text in [('good', GOOD), ('bad', '[TODO: описание]')]:
                (root / f'{name}.md').write_text(text)
                (root / f'{name}.brief.json').write_text(json.dumps(BRIEF))
            (root / 'good.review.json').write_text(json.dumps(approved()))
            result = subprocess.run([sys.executable, str(ROOT / 'scripts/seo_content_gate.py'), 'audit', str(root)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 1, result.stderr)
            results = json.loads(result.stdout)['results']
            self.assertEqual({Path(r['file']).stem: r['gate'] for r in results}, {'good': 'READY', 'bad': 'BLOCK'})

    def test_malformed_brief_is_error_not_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'draft.md').write_text(GOOD)
            (root / 'draft.brief.json').write_text('{BROKEN}')
            result = subprocess.run([sys.executable, str(ROOT / 'scripts/seo_content_gate.py'), 'audit', str(root/'draft.md')], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn('error', json.loads(result.stderr))

    def test_output_cannot_overwrite_auto_discovered_brief(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            draft, brief = root/'draft.md', root/'draft.brief.json'
            draft.write_text(GOOD)
            before = json.dumps(BRIEF)
            brief.write_text(before)
            result = subprocess.run([sys.executable, str(ROOT / 'scripts/seo_content_gate.py'), 'audit', str(draft), '--output', str(brief)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(brief.read_text(), before)


if __name__ == '__main__':
    unittest.main()
