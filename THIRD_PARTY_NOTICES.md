# Third-party components

The project does not copy the promotional instructions or full agent workflows of upstream skill collections. The following tested executable files are redistributed unchanged under MIT; their original license texts are included alongside them.

| Directory | Source | Pinned commit | Files |
|---|---|---|---|
| `scripts/vendor/claude_seo/` | [AgriciDaniel/claude-seo](https://github.com/AgriciDaniel/claude-seo) | `63e1a5905c709e2149f0143d6c29b67892baa140` | page_checks.py, parse_html.py, url_safety.py, LICENSE |
| `scripts/vendor/marketingskills/` | [coreyhaines31/marketingskills](https://github.com/coreyhaines31/marketingskills) | `52e78c716af775e50b80f72025413872aa0b09b5` | check-ai-crawlers.mjs, LICENSE |
| `scripts/vendor/humanizer_ru/` | [Vladimir-Human/humanizer-ru](https://github.com/Vladimir-Human/humanizer-ru) | `a23af5a84828f155086a1f62e6e75fd1d4dd140b` | lint_style.py, check_facts.py, rules.json, LICENSE |

Package dependencies are installed through requirements.txt and retain their own licenses. In particular, Russian segmentation uses [natasha/razdel](https://github.com/natasha/razdel) (MIT), and Russian word normalization uses [no-plagiarism/pymorphy3](https://github.com/no-plagiarism/pymorphy3) (MIT). The Python code of [pymorphy3-dicts-ru](https://pypi.org/project/pymorphy3-dicts-ru/) is MIT, while its OpenCorpora dictionary data is Creative Commons Attribution-ShareAlike as stated by the package publisher. The dictionary is installed separately, not copied or modified in this repository. Follow its data license when redistributing it.

The small RU/EN style rules and the publication-gate implementation were written for this project. The editorial approach was informed by analysis of public SEO skills and the primary Google/Yandex documentation linked in references/search-policies.md; those documents are linked, not reproduced.

The humanizer-ru adapter uses phrase findings and selected text-hygiene checks. It does not use the upstream overall style score or dash-frequency metric for publication decisions. Its revision comparison is a local heuristic and does not verify claims against outside sources.

Additional prose linting projects were reviewed/tested during selection, but their code and rule sets are not shipped here. In particular, this repository does not redistribute the Wikipedia-derived CC BY-SA rule set from bheijden/slop.
