#!/usr/bin/env node
// Offline adapter around the unchanged, tested MIT upstream matcher.
import {readFileSync} from 'node:fs';
import {parseRobotsTxt, evaluateBotAccess} from './vendor/marketingskills/check-ai-crawlers.mjs';

try {
  const [file, path = '/'] = process.argv.slice(2);
  if (!file) throw new Error('Usage: node scripts/crawler_access.mjs robots.txt /path/');
  const groups = parseRobotsTxt(readFileSync(file, 'utf8'));
  const purposes = {'Googlebot': 'Google Search', 'YandexBot': 'Yandex Search',
                    'OAI-SearchBot': 'OpenAI search', 'GPTBot': 'OpenAI model training'};
  const results = Object.entries(purposes).map(([bot,purpose]) => ({bot,purpose,...evaluateBotAccess(groups,bot,path)}));
  console.log(JSON.stringify({scope:'saved robots.txt only; not live crawler/WAF verification',path,results},null,2));
} catch (error) {
  console.error(JSON.stringify({error:error.message}));
  process.exitCode = 2;
}
