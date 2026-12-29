import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('upstream_gate', ROOT / 'scripts/seo_content_gate.py')
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
page = gate.load_page_checker()


class UpstreamRegression(unittest.TestCase):
    def test_original_ten_errors_and_four_controls(self):
        fixtures = ROOT / 'tests/fixtures'
        broken = (fixtures/'broken.html').read_text()
        clean = (fixtures/'clean.html').read_text()
        headers = json.loads((fixtures/'broken-headers.json').read_text())
        url = 'https://seo-fixture.example/service'
        expected = {'missing-title','missing-meta-description','missing-h1','missing-viewport',
                    'canonical-points-elsewhere','noindex','noindex-header','images-missing-alt',
                    'mixed-content','invalid-jsonld'}
        result = page.run_checks(broken,url,headers=headers)
        ids = {f['id'] for f in result['findings']}
        for rule in expected:
            with self.subTest(rule=rule):
                self.assertIn(rule,ids)
        correct = page.run_checks(clean,url,headers={'Content-Type':'text/html; charset=utf-8'})
        clean_ids = {f['id'] for f in correct['findings']}
        self.assertFalse(expected & clean_ids)
        self.assertNotIn('images-missing-alt',clean_ids)
        no_headers = page.run_checks(clean,url)
        self.assertIn('noindex-header',{f['id'] for f in no_headers['not_checked']})
        other_bot = page.run_checks(clean,url,headers={'X-Robots-Tag':'GPTBot: noindex'})
        self.assertNotIn('noindex-header',{f['id'] for f in other_bot['findings']})


if __name__ == '__main__':
    unittest.main()
