import fs from 'node:fs';
import worker from './worker.js';

const res = await worker.fetch(new Request('https://worker.example/'), {
  GITHUB_TOKEN: 'TEST',
  GITHUB_REPO: 'Rehman4175/MrHiWash',
  WORKFLOW_FILE: 'washcall.yml',
  REF: 'main',
});
const html = await res.text();
const match = html.match(/<script>([\s\S]*?)<\/script>/);
if (!match) throw new Error('script block not found');
fs.writeFileSync('_rendered_page_script.js', match[1], 'utf8');
console.log('RENDERED_SCRIPT_BYTES', Buffer.byteLength(match[1]));
