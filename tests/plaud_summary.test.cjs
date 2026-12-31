const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const src = fs.readFileSync(path.join(__dirname, '../app/ui/transcript.js'), 'utf8');
const parts = new Function(src.slice(src.indexOf('function plaudSummaryParts'), src.indexOf('function renderPlaudSummary')) + ';return plaudSummaryParts;')();

test('annotations are decoded separately from Markdown', () => {
  const seen = [];
  const input = '[](plaud://image?type=summaryCard&id=demo)[](plaud://highlight-card?title=%D0%9E%D0%B1%D0%B7%D0%BE%D1%80&detail=A+B) text [](plaud://source?start_time=863270&end_time=926000)';
  assert.equal(parts(input, 1000, x => {seen.push(x); return '*';}), '* text *');
  assert.deepEqual(seen, [{title: 'Обзор', detail: 'A B'}, {seconds: 863.27}]);
});

test('zero, invalid timestamps, normal links and punctuation', () => {
  const input = '[link](https://example.org) [](plaud://source?start_time=0)[](plaud://source?start_time=-1)[](plaud://source?start_time=9000).';
  assert.equal(parts(input, 5, x => String(x.seconds)), '[link](https://example.org) 0.');
});

test('card references use content ids, never an arbitrary URL', () => {
  const input = '[](plaud://image?type=summaryCard&id=c_0123)![alt](plaud://image?id=https://example.com)';
  assert.equal(parts(input, 1, item => item.image), 'c_0123alt');
});
