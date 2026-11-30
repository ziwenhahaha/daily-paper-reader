const assert = require('node:assert/strict');
const fs = require('node:fs');
global.window = {};
require('../app/chat.discussion.js');
const api = window.PrivateDiscussionChat.__test;
(async () => {
  const body = '# Introduction\n' + 'A theorem and its complete proof. '.repeat(200);
  global.fetch = async () => ({ok: true, text: async () => body});
  const full = await api.loadPaperContext('20250910-20260909/2510.17595v1', () => '摘要');
  assert.equal(full.content, body);
  assert.equal(full.isFullText, true);
  assert.ok(api.paperContextMessage(full).includes('PDF抽取的论文全文'));
  global.fetch = async () => ({ok: false, status: 404});
  const fallback = await api.loadPaperContext('missing', () => '只有摘要');
  assert.equal(fallback.isFullText, false);
  assert.ok(api.paperContextMessage(fallback).includes('不是论文全文'));
  assert.ok(!api.paperContextMessage(fallback).includes('完整纯文本'));
  global.fetch = async () => ({ok: true, text: async () => '<html>error</html>'.repeat(200)});
  assert.equal((await api.loadPaperContext('bad', () => '摘要')).isFullText, false);
  global.fetch = async (url) => url.endsWith('.txt')
    ? {ok: false, status: 404}
    : {ok: true, text: async () => JSON.stringify({status: 'unavailable', reason: '该版本已撤回'})};
  const withdrawn = await api.loadPaperContext('withdrawn', () => '摘要');
  assert.ok(api.paperContextMessage(withdrawn).includes('该版本已撤回'));

  // 流式 <think>...</think> 跨分片解析
  const parseState = { inThink: false, pendingTag: '' };
  let thinking = '';
  let answer = '';
  for (const piece of ['<thi', 'nk>先分析动机', '和公式</thi', 'nk>最终回答内容']) {
    const out = api.splitThinkStreamChunk(parseState, piece);
    thinking += out.thinking;
    answer += out.answer;
  }
  const tail = api.flushThinkStreamState(parseState);
  thinking += tail.thinking;
  answer += tail.answer;
  assert.equal(thinking, '先分析动机和公式');
  assert.equal(answer, '最终回答内容');

  // 底部输入框占位高度动态同步
  global.window.innerHeight = 900;
  const props = {};
  const fakeRoot = {
    style: { setProperty: (k, v) => { props[k] = v; } },
    querySelector: (sel) => sel === '.input-area'
      ? { getBoundingClientRect: () => ({ top: 690, height: 186 }) }
      : null,
  };
  assert.equal(api.syncChatDockClearance(fakeRoot), 210);
  assert.equal(props['--dpr-chat-dock-height'], '210px');

  // CSS 契约：思考过程折叠彻底隐藏，聊天底部留白随 --dpr-chat-dock-height 自适应
  const css = fs.readFileSync(require.resolve('../app/app.css'), 'utf8');
  assert.ok(/\.thinking-content\.thinking-collapsed,\s*\.thinking-history-content\.thinking-collapsed\s*\{[^}]*display:\s*none\s*!important;/s.test(css));
  assert.ok(/#paper-chat-container\s*\{[^}]*padding-bottom:\s*calc\(var\(--dpr-chat-dock-height/s.test(css));

  console.log('chat fulltext tests passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
