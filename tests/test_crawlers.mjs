import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {parseRobotsTxt,evaluateBotAccess,classifyHttpResponse}
  from '../scripts/vendor/marketingskills/check-ai-crawlers.mjs';

let passed = 0;
function eq(actual,expected) { assert.equal(actual,expected); passed++; }
function access(text, bot, path='/') { return evaluateBotAccess(parseRobotsTxt(text),bot,path).status; }
eq(access('User-agent: *\nAllow: /\nUser-agent: GPTBot\nDisallow: /','OAI-SearchBot'),'allowed');
eq(access('User-agent: *\nAllow: /\nUser-agent: GPTBot\nDisallow: /','GPTBot'),'disallowed');
eq(access('User-agent: *\nDisallow: /\nUser-agent: YandexBot\nAllow: /','YandexBot'),'allowed');
eq(access('User-agent: *\nDisallow: /private/\nAllow: /private/public/','Googlebot','/private/public/x'),'allowed');
eq(access('User-agent: *\nDisallow: /private/','YandexBot','/private/x'),'disallowed');
eq(access('User-agent: *\nDisallow: /x\nAllow: /x','Googlebot','/x'),'allowed');
eq(access('User-agent: *\nDisallow:','YandexBot'),'allowed');
eq(access('User-agent: *\nDisallow: /*.pdf$','Googlebot','/a.pdf'),'disallowed');
eq(access('User-agent: *\nDisallow: /*.pdf$','Googlebot','/a.pdf/info'),'allowed');
eq(access('User-agent: yAnDeXbOt\nDisallow: /','YandexBot'),'disallowed');
eq(classifyHttpResponse({status:200,bodySnippet:'Just a moment... verify you are human'}).outcome,'challenged');
eq(classifyHttpResponse({status:429}).outcome,'rate-limited');
eq(classifyHttpResponse({status:200,bodySnippet:'Workshop contacts'}).blocked,false);
const root=fileURLToPath(new URL('../',import.meta.url));
const report=JSON.parse(execFileSync(process.execPath,['scripts/crawler_access.mjs','examples/robots.txt','/internal-search/'],{cwd:root,encoding:'utf8'}));
eq(report.results.find(r=>r.bot==='YandexBot').status,'disallowed');
eq(report.results.find(r=>r.bot==='Googlebot').status,'allowed');
console.log(JSON.stringify({passed,total:15,scope:'offline matcher and adapter tests'}));
