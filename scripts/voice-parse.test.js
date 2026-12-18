// 測試用：node scripts/voice-parse.test.js（從 index.html 抽出 parseVoiceTask 來跑）
const fs = require('fs');
const html = fs.readFileSync(__dirname + '/../index.html', 'utf8');
const src = html.match(/\/\/ ==VOICE-PARSER-START==([\s\S]*?)\/\/ ==VOICE-PARSER-END==/)[1];
const { parseVoiceTask, splitVoiceTasks } = new Function(src + '; return { parseVoiceTask, splitVoiceTasks };')();

const today = new Date(2026, 11, 18); // 週五 2026-12-18
const members = ['Eva', 'Murat', 'Nazan', 'Tasha'];
const cases = [
  '請Murat下週三前跟KIRPART確認報價，四顆星',
  '穆拉特明天要回覆買主的信',
  '我自己12月25號以前完成盤點表 很重要',
  '娜贊等廠商回報價 下禮拜五截止',
  'TIMTOS參觀團名單整理 檢查點下週一 月底完成 五顆星',
  '一月十五號前寄出EDM',
  '3天內 回覆TİAD',
  '整理信箱',
  '準備BTSO拜會資料，下一個，Nazan後天打電話給Arçelik'
];
for (const c of cases) {
  for (const s of splitVoiceTasks(c)) console.log(JSON.stringify(s), '\n   →', JSON.stringify(parseVoiceTask(s, members, today)));
}
