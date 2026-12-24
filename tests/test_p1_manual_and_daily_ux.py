"""P1-11（星光的追寻 HTML 手册）与 P1-12（DailyPanel 草稿/验证/防抖/异步读截图）回归测试。"""

import ast
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

import cv2

from console.daily import DailyPanel, EXAMPLE, KIND_FIELDS
from console.visual import theme
from examples.build_flows import make
from tasks.daily_plan import KINDS, plan_daily, validate_daily
from tasks.pursuit import KNOWLEDGE
from tools.sync_pursuit import render

ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / 'routes' / 'starlight_pursuit.html'
FORBIDDEN_IMPORTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _extract_script(html: str) -> str:
    start = html.index('<script>') + len('<script>')
    end = html.rindex('</script>')
    return html[start:end]


class StarlightManualTests(unittest.TestCase):
    def setUp(self):
        self.html = HTML_PATH.read_text(encoding='utf-8')
        self.script = _extract_script(self.html)

    def test_sync_with_pursuit_json_and_copy_consistency(self):
        self.assertEqual(render(self.html, KNOWLEDGE), self.html)
        self.assertEqual(len(KNOWLEDGE['routes']), 17)
        self.assertEqual(KNOWLEDGE['routes']['蒂多尼村']['url'], 'https://www.bilibili.com/video/BV1YRkDzdEbM/?p=1')
        self.assertEqual(KNOWLEDGE['routes']['蒂多尼村']['duration'], 119)
        self.assertEqual(KNOWLEDGE['routes']['表达之冠']['url'], 'https://www.bilibili.com/video/BV1YRkDzdEbM/?p=2')
        self.assertEqual(KNOWLEDGE['routes']['表达之冠']['duration'], 179)

        # 不再硬编码 BV1mBDYBAELq/?p=${i+1}、旧 catalog 副本或魔法下标 [16,17,13]
        self.assertNotIn('BV1mBDYBAELq/?p=${', self.script)
        self.assertNotIn('const catalog=[', self.script)
        self.assertNotIn('[16,17,13]', self.script)

        # 修复矛盾文案：不再宣称全部套装均为“无限之心”
        self.assertNotIn('均为“无限之心”', self.html)
        self.assertIn('无限之心', self.html)
        self.assertIn('限定共鸣', self.html)

        # 源码包含 nodes、conditional 可选标记、areaKey 持久化与 persistent 恢复
        self.assertIn('前置节点', self.script)
        self.assertIn('可选', self.script)
        self.assertIn('查看提示', self.script)
        self.assertIn('areaKey', self.script)
        self.assertIn('persistent=true', self.script)

    def test_js_runtime_catalog_cues_search_and_localstorage(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node.js not installed')

        harness = r"""
const fs = require('fs');
const vm = require('vm');
const html = fs.readFileSync(process.argv[1], 'utf8');
const start = html.indexOf('<script>') + '<script>'.length;
const end = html.lastIndexOf('</script>');
const scriptCode = html.slice(start, end);

function runScenario(opts) {
  const store = new Map(Object.entries(opts.initialStorage || {}));
  let failSetItem = Boolean(opts.failSetItem);
  const localStorage = {
    getItem(k) { return store.has(k) ? store.get(k) : null; },
    setItem(k, v) {
      if (failSetItem) throw new Error('blocked');
      store.set(k, String(v));
    },
  };

  function makeEl(id, extra = {}) {
    const listeners = {};
    const attrs = {};
    return Object.assign({
      id,
      value: '',
      innerHTML: '',
      textContent: '',
      checked: false,
      max: 0,
      offsetHeight: 40,
      options: [],
      add(opt) { this.options.push(opt); },
      addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
      dispatch(ev, payload = {}) {
        (listeners[ev] || []).forEach(fn => fn(payload));
      },
      setAttribute(k, v) { attrs[k] = v; },
      removeAttribute(k) { delete attrs[k]; },
      getAttribute(k) { return attrs[k]; },
      insertAdjacentHTML(_pos, chunk) { this.innerHTML += chunk; },
      getBoundingClientRect() { return { top: 0 }; },
      scrollIntoView() {},
    }, extra);
  }

  const els = {
    area: makeEl('area'),
    cues: makeEl('cues'),
    replayFile: makeEl('replayFile'),
    timingFilter: makeEl('timingFilter'),
    replayReset: makeEl('replayReset', {hidden:true}),
    replayVideo: makeEl('replayVideo'),
    replayState: makeEl('replayState'),
    wardrobe: makeEl('wardrobe'),
    guide: makeEl('guide'),
    progress: makeEl('progress'),
    count: makeEl('count'),
    reset: makeEl('reset'),
    search: makeEl('search'),
    list: makeEl('list'),
    abilities: makeEl('abilities'),
    village: makeEl('village'),
    crown: makeEl('crown'),
    city: makeEl('city'),
    catalog: makeEl('catalog'),
  };

  const navLinks = [
    makeEl('t0', { hash: '#village' }),
    makeEl('t1', { hash: '#crown' }),
    makeEl('t2', { hash: '#city' }),
    makeEl('t3', { hash: '#catalog' }),
  ];
  const checkboxes = [];
  const winListeners = {};

  const document = {
    getElementById(id) { return els[id] || null; },
    querySelector(sel) {
      if (sel === 'nav') return makeEl('nav');
      return null;
    },
    querySelectorAll(sel) {
      if (sel === 'input[type=checkbox]') {
        if (!checkboxes.length) {
          const matches = [...els.guide.innerHTML.matchAll(/id="([^"]+)"/g)];
          for (const m of matches) checkboxes.push(makeEl(m[1]));
        }
        return checkboxes;
      }
      if (sel === 'nav a') return navLinks;
      if (sel === 'a[href^="https:"]') return [];
      return [];
    },
  };

  const ctx = vm.createContext({
    URL,
    document,
    window: {
      addEventListener(ev, fn) { (winListeners[ev] ||= []).push(fn); },
    },
    location: { hash: opts.hash || '' },
    localStorage,
    Option: function(text, value) { return { text, value }; },
    confirm: () => true,
  });

  vm.runInContext(scriptCode, ctx);
  return {
    els,
    navLinks,
    checkboxes,
    store,
    setFailSetItem(flag) { failSetItem = flag; },
    ctx,
  };
}

// 1. Default load: verify P16/P17 URLs, durations, nodes, conditional, search, preview button
const s1 = runScenario({});
if (s1.els.area.value !== '心愿洞窟') throw Error('Default route is not P3');
for (const name of vm.runInContext('Object.keys(knowledge.routes)',s1.ctx)) {
  const view = runScenario({hash:'#area='+encodeURIComponent(name)});
  if (view.els.area.value !== name) throw Error('Desktop guide opened wrong area: '+name);
}
for (const hash of ['#area=%ZZ', '#area=__proto__', '#area=unknown']) {
  if (runScenario({hash}).els.area.value !== '心愿洞窟') throw Error('Invalid area override');
}
const cave = runScenario({hash:'#cave',initialStorage:{'nikki-pursuit-area-BV1YRkDzdEbM':'落石谷'}});
if (cave.els.area.value !== '心愿洞窟' || !cave.els.cues.innerHTML.includes('10 / 17 / 13') ||
    !cave.els.replayState.textContent.includes('_p3.mp4')) throw Error('Cave shortcut mismatch');
if (!cave.els.cues.innerHTML.includes('模拟按键') || !cave.els.cues.innerHTML.includes('点按 SPACE')) throw Error('Missing cave simulation');
const hintAt = t => vm.runInContext("keyHint(knowledge.routes['心愿洞窟'].replay," + t + ")", cave.ctx);
const frameHint = f => hintAt((f+0.5)/30);
const markAt = f => vm.runInContext("landmarkHint(knowledge.routes['心愿洞窟'].replay,"+f+")", cave.ctx);
const landmarks = vm.runInContext("knowledge.routes['心愿洞窟'].replay.landmarks",cave.ctx);
if (landmarks.length!==30 || (cave.els.cues.innerHTML.match(/data-landmark=/g)||[]).length!==30)
  throw Error('Missing landmark links');
for (const m of landmarks) {
  if (!cave.els.cues.innerHTML.includes('data-frame="'+m.confirmed+'"') ||
      !markAt(m.confirmed).includes(m.name) || !markAt(m.confirmed).includes(m.hint) ||
      markAt(m.confirmed-1).includes(m.name)) throw Error('Landmark replay '+m.name);
}
if (markAt(6937) || markAt(7067) || markAt(7092) || markAt(7634) ||
    vm.runInContext("landmarkHint(knowledge.routes['落石谷'].replay,382)",cave.ctx))
  throw Error('Landmark leaked past a track, count, or route');
const timingRows=[...cave.els.cues.innerHTML.matchAll(/<tr data-check="(stable|review)" data-stream="(pass|unverified)">/g)].map(m=>({dataset:{check:m[1],stream:m[2]}}));
cave.els.cues.querySelectorAll=sel=>sel==='tr[data-check]'?timingRows:[];
for (const [value,count] of [['stable',18],['review',42],['scan',26],['both',13],['conflict',5],['all',60]]) {
  cave.els.timingFilter.value=value;
  cave.els.timingFilter.onchange();
  if(timingRows.filter(row=>!row.hidden).length!==count)throw Error('Wrong clip filter '+value);
}
for (const [press,part,frame] of [[385,'地形或小地图失配',394],[1480,'双栏计数',1493],
    [5233,'起止偏差',5236],[610,'四路整片通过',626]]) {
  const detail=vm.runInContext("streamCheck(knowledge.routes['心愿洞窟'].replay,"+press+",String)",cave.ctx);
  if(!detail.label.includes(part)||!detail.label.includes(String(frame))||
     !cave.els.cues.innerHTML.includes('data-frame="'+frame+'"'))throw Error('Missing full recording evidence for '+press);
}
if(!cave.els.cues.innerHTML.includes('片段外也命中终点') || !cave.els.cues.innerHTML.includes('起点过早'))throw Error('Missing timing warnings');
if (!frameHint(3653).includes('船头等船') || frameHint(3652).includes('船头等船') ||
    !frameHint(3859).includes('准备下船') || frameHint(3859).includes('船头等船') ||
    !frameHint(6540).includes('随粉云') || !frameHint(6664).includes('接近织梦网') ||
    !frameHint(5816).includes('水潭上空漂浮') || !frameHint(5816).includes('无模拟方向键') ||
    frameHint(7067).includes('轨迹恢复') || !frameHint(7112).includes('轨迹恢复'))
  throw Error('Cave transit cues out of sequence');
if ((cave.els.cues.innerHTML.match(/方向仅原帧可判/g)||[]).length!==9 ||
    !frameHint(1396).includes('待复查') || frameHint(385).includes('待复查') ||
    !cave.els.cues.innerHTML.includes('data-frame="3859"')) throw Error('Missing phase evidence or transit link');
const clipNote = (a,b) => vm.runInContext("clipContext(knowledge.routes['心愿洞窟'].replay,"+a+","+b+")", cave.ctx);
if (clipNote(385,391) || clipNote(416,444) || clipNote(482,500) ||
    clipNote(415,416)!=='起跳记录' || clipNote(499,553)!=='确认 3/40' ||
    !clipNote(1669,1697).includes('第一根绳') || !clipNote(2674,2692).includes('解除变小') ||
    !clipNote(6430,6445).includes('开启漂浮 · 漂浮图标亮起')) throw Error('Mixed action context interval mismatch');
if (!cave.els.cues.innerHTML.includes('同段画面 · 起跳记录') ||
    !cave.els.cues.innerHTML.includes('同段画面 · 确认 3/40')) throw Error('Missing action context in table');
const progressAt = f => vm.runInContext("replayProgress(knowledge.routes['心愿洞窟'],"+((f+0.5)/30)+")", cave.ctx);
if (!progressAt(364).includes('等待') || !progressAt(365).includes('已确认 0/40') ||
    !progressAt(3960).includes('已确认 14/40') || !progressAt(3961).includes('下一组 18–21') ||
    !progressAt(7633).includes('已确认 37/40') || progressAt(7634)!=='原片已确认 40/40') throw Error('Confirmation timing mismatch');
const timeline=vm.runInContext("knowledge.routes['心愿洞窟'].replay.confirmed_frames",cave.ctx);
for (const [f,n,prior] of [[1055,5,3],[2394,7,6],[5620,22,21],[7062,32,30]]) {
  if (!progressAt(f).includes('单帧读数 '+n+'/40') || !progressAt(f-1).includes('已确认 '+prior+'/40') ||
      !cave.els.cues.innerHTML.includes('data-frame="'+f+'" target="_blank" rel="noopener" title="第 '+f+' 帧'))
    throw Error('Single-frame evidence mismatch for '+n);
}
if (!progressAt(7063).includes('已确认 30/40')) throw Error('Single frame changed confirmed group');
for (const [count,frame] of Object.entries(timeline)) {
  if (count==='0') continue;
  if (!cave.els.cues.innerHTML.includes('data-frame="'+frame+'" target="_blank" rel="noopener" title="第 '+frame+' 帧') ||
      progressAt(frame-1).includes('已确认 '+count+'/40') || !progressAt(frame).includes('已确认 '+count+'/40'))
    throw Error('Checkpoint evidence or seek mismatch for '+count);
}
if (!vm.runInContext("replayProgress(knowledge.routes['布灵村'],138)", cave.ctx).includes('插入演示') ||
    !vm.runInContext("replayProgress(knowledge.routes['落石谷'],0)", cave.ctx).includes('下一次核对')) throw Error('Other route playback changed');
if (!hintAt(49.5).includes('原身') || !hintAt(146.5).includes('变小形态') ||
    !hintAt(165.2).includes('变小形态') || hintAt(147).includes('变小形态')) throw Error('Passage form mismatch');
if (!cave.els.cues.innerHTML.includes('补充起跳') || !hintAt(13.2).includes('391 帧模拟点按 SPACE 一次') ||
    !hintAt(13.2).includes('模拟 W') || hintAt(13.9).includes('SPACE')) throw Error('First jump window mismatch');
if (!hintAt(193.1).includes('点按 SPACE') || !hintAt(193.1).includes('无模拟方向键')) throw Error('Unknown direction guessed');
if ((hintAt(185).match(/SPACE/g)||[]).length !== 1) throw Error('Duplicate jump');
if (!hintAt(135.3).includes('点按 SPACE') || !hintAt(135.3).includes('533 毫秒')) throw Error('Jump duration mismatch');
if (!hintAt(135.8).includes('无模拟') || !hintAt(233).includes('无模拟')) throw Error('Leaked input after release or across cannon');
if (!hintAt(56).includes('攀爬第一根绳') || !hintAt(56).includes('模拟 W')) throw Error('Climb timing missing');
if (!hintAt(118).includes('漂浮图标已点亮') || hintAt(116.1).includes('漂浮图标已点亮')) throw Error('Airborne and floating confused');
if (!hintAt(231.3).includes('调查炮台') || !hintAt(234.7).includes('发射后核对')) throw Error('Cannon sequence missing');
let pieces=0,compact=0,smallChecks=0,still=0;
for (const [option,route] of Object.entries(vm.runInContext('knowledge.routes', s1.ctx))) {
  s1.els.area.value = option;
  s1.els.area.onchange();
  if (!s1.els.cues.innerHTML.includes('id="replayVideo"')) throw new Error('No replay for ' + option);
  const charts=[...s1.els.cues.innerHTML.matchAll(/<details class="track-piece" (\w+(?:-\w+)?)>(.*?)<\/details>/g)];
  const r=route.replay;
  if(charts.length!==r.tracks.length)throw Error('Skipped track in '+option);
  charts.forEach(([,mode,html],j)=>{
    const a=r.tracks[j];
    const first=Math.round(a[0]*r.fps/r.hz),last=Math.round((a[0]+(a.length-1)/2-1)*r.fps/r.hz);
    const frames=[...html.matchAll(/data-frame="(\d+)"/g)].map(m=>Number(m[1]));
    if(frames[0]!==first||frames[1]!==last||frames.some(f=>f<first||f>last))throw Error('Link crossed track '+option+j);
    const points=[];
    for(let k=1;k<a.length;k+=2)points.push(a[k]+','+a[k+1]);
    if(new Set(points).size===1){
      if(html.includes('<polyline')||!html.includes('未测到位移'))throw Error('Stationary track moved');
      still++;
    }else if(!html.includes('points="'+points.join(' ')+'"')||(html.match(/<polyline/g)||[]).length!==1){
      throw Error('Merged or truncated polyline '+option+j);
    }
    pieces++;
    if(mode==='data-compact'){
      compact++;
      smallChecks+=(html.match(/>核对 \d+\/40</g)||[]).length;
    }
  });
}
if(pieces!==137||compact!==64||smallChecks!==16||still!==1)throw Error('Track coverage '+[pieces,compact,smallChecks,still]);
s1.els.area.value = '落石谷';
s1.els.area.onchange();
if (!s1.els.replayState.textContent.includes('_p6.mp4') ||
    !s1.els.cues.innerHTML.includes('织梦网上方高台')) throw new Error('Valley replay mismatch');
const listHtml = s1.els.list.innerHTML;
if (!listHtml.includes('href="https://www.bilibili.com/video/BV1YRkDzdEbM/?p=1"')) throw new Error('P16 url broken');
if (!listHtml.includes('href="https://www.bilibili.com/video/BV1YRkDzdEbM/?p=2"')) throw new Error('P17 url broken');
if (listHtml.includes('BV1mBDYBAELq/?p=16') || listHtml.includes('BV1mBDYBAELq/?p=17')) throw new Error('Broken BV1mBDYBAELq P16/17 still present');
if (!listHtml.includes('2:59')) throw new Error('表达之冠 duration should be 2:59 (179s)');
if (listHtml.includes('2:57')) throw new Error('Stale 177s duration still present');
if (!listHtml.includes('黏黏爪拖拽')) throw new Error('Catalog missing route.nodes badge');

// Check showCues for 菇菇聚落 (nodes + conditional) & 心愿洞窟 (conditional) & 表达之冠 (BV1YRkDzdEbM/?p=2&t=10)
s1.els.area.value = '菇菇聚落';
s1.els.area.onchange();
if (!s1.els.cues.innerHTML.includes('前置节点') || !s1.els.cues.innerHTML.includes('黏黏爪拖拽')) {
  throw new Error('showCues missing nodes for 菇菇聚落');
}
if (!s1.els.cues.innerHTML.includes('可选')) throw new Error('showCues missing conditional badge for 菇菇聚落');
if (s1.store.get('nikki-pursuit-area-BV1YRkDzdEbM') !== '菇菇聚落') throw new Error('area not persisted');

s1.els.area.value = '心愿洞窟';
s1.els.area.onchange();
if (!s1.els.cues.innerHTML.includes('可选')) throw new Error('showCues missing conditional badge for 心愿洞窟');

s1.els.area.value = '表达之冠';
s1.els.area.onchange();
if (!s1.els.cues.innerHTML.includes('https://www.bilibili.com/video/BV1YRkDzdEbM/?p=2&amp;t=10')) {
  throw new Error('showCues wrong URL for 表达之冠: ' + s1.els.cues.innerHTML);
}

// Multi-token case-insensitive search
s1.els.search.value = '伊赞 黏黏爪拖拽';
s1.els.search.oninput();
if (!s1.els.list.innerHTML.includes('菇菇聚落') || s1.els.list.innerHTML.includes('埋骨地')) {
  throw new Error('Multi-token search failed');
}
s1.els.search.value = 'P17';
s1.els.search.oninput();
if (!s1.els.list.innerHTML.includes('表达之冠') || s1.els.list.innerHTML.includes('蒂多尼村')) {
  throw new Error('Case-insensitive P17 search failed');
}

// Preview button click switches area & persists
s1.els.list.dispatch('click', {
  target: {
    closest(sel) {
      return sel === '.preview-btn' ? { getAttribute: () => '蜗牛农场' } : null;
    },
  },
});
if (s1.els.area.value !== '蜗牛农场') throw new Error('Preview button did not switch area');
if (s1.store.get('nikki-pursuit-area-BV1YRkDzdEbM') !== '蜗牛农场') throw new Error('Preview click did not persist area');

// Selecting another file must detach the old clip, including when validation fails.
const local = runScenario({hash:'#village'});
const {replayFile:file,replayVideo:video,replayState:state,replayReset:reset,cues}=local.els;
let created=0, released=0, stops=0, prevented=0;
local.ctx.URL=class extends URL {
  static createObjectURL() { return 'blob:local-'+(++created); }
  static revokeObjectURL() { released++; }
};
video.pause=()=>{stops++};
video.load=()=>{};
function selectClip(name, duration) {
  file.files=[{name}];
  file.onchange();
  if (video.onloadedmetadata) {
    video.currentSrc=video.src;
    video.duration=duration;
    video.onloadedmetadata();
  }
}
const correct='BV1mBDYBAELq_p16.mp4';
selectClip(correct,120);
if (video.hidden || video.currentTime!==14) throw Error('Cannot load synthetic local replay');
const obsolete = video.ontimeupdate;
selectClip('wrong.mp4',120);
obsolete();
if (!video.hidden || !state.textContent.includes('当前分区需要') || released!==1 || !stops) throw Error('Old video survived replacement');
const fakeLink={getAttribute:()=> 'https://www.bilibili.com/video/BV1mBDYBAELq/?p=16&t=16'};
cues.onclick({target:{closest:()=>fakeLink},preventDefault:()=>{prevented++}});
if (prevented!==1) throw Error('Bad local file opened network link');
selectClip(correct,8);
if (!video.hidden || !state.textContent.includes('时长不足')) throw Error('Accepted too short video');
selectClip(correct,120);
reset.onclick();
if (!reset.hidden || !video.hidden || released!==3) throw Error('Reset did not release the clip');
selectClip(correct,120);
local.els.area.value='落石谷';
local.els.area.onchange();
if (created!==released) throw Error('Old area clip not released');

// 2. Corrupted JSON read recovers persistent=true when setItem succeeds + restores saved area
const s2 = runScenario({
  initialStorage: {
    'nikki-pursuit-BV1YRkDzdEbM': '{corrupt-json',
    'nikki-pursuit-area-BV1YRkDzdEbM': '迷雾森林',
  },
});
if (s2.els.count.textContent.includes('仅本次有效')) {
  throw new Error('persistent did not recover after setItem succeeded');
}
if (s2.els.area.value !== '迷雾森林') throw new Error('Saved area was not restored on reload');

// 3. Blocked setItem shows 仅本次有效, then recovers once setItem succeeds
const s3 = runScenario({ failSetItem: true });
if (!s3.els.count.textContent.includes('仅本次有效')) {
  throw new Error('Expected 仅本次有效 when setItem throws');
}
s3.setFailSetItem(false);
s3.checkboxes[0].checked = true;
s3.checkboxes[0].onchange();
if (s3.els.count.textContent.includes('仅本次有效')) {
  throw new Error('persistent should recover when setItem later succeeds');
}

// 4. Fragment navigation uses route name lookup (no [16,17,13] magic indices)
const s4 = runScenario({ hash: '#crown' });
if (s4.els.area.value !== '表达之冠') throw new Error('Hash #crown did not select 表达之冠');

console.log('JS_RUNTIME_OK');
"""
        proc = subprocess.run(
            [node, '-e', harness, str(HTML_PATH)],
            capture_output=True,
            text=True,
            encoding='utf-8',
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f'stdout={proc.stdout}\nstderr={proc.stderr}')
        self.assertIn('JS_RUNTIME_OK', proc.stdout)


class DailyPanelUXTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
        except tk.TclError as exc:
            raise unittest.SkipTest(str(exc))
        try:
            cls.root.attributes('-alpha', 0.0)
        except tk.TclError:
            pass
        cls.root.geometry('920x590')
        theme(cls.root)
        cls.root.update()

    @classmethod
    def tearDownClass(cls):
        root = getattr(cls, 'root', None)
        if root is not None:
            try:
                root.destroy()
            except tk.TclError:
                pass
            cls.root = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)
        self.draft_path = self.tmp_path / 'cache' / 'daily_wishes_draft.json'
        self.sample = json.loads(EXAMPLE.read_text(encoding='utf-8'))
        self.root = type(self).root
        self.root.animated = False
        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill='both', expand=True)
        self.tabs.add(ttk.Frame(self.tabs), text='任务主页')
        self.daily = DailyPanel(self.tabs, draft_path=self.draft_path)
        self.tabs.add(self.daily, text='朝夕心愿')
        self.tabs.select(1)
        self.root.update()

    def tearDown(self):
        for child in list(self.root.winfo_children()):
            try:
                child.destroy()
            except tk.TclError:
                pass
        self.root.update_idletasks()

    def test_draft_autosave_restore_and_last_profile(self):
        self.daily.populate(self.sample)
        self.daily.totals['energy'].set('64')
        self.daily.last_profile = str(self.tmp_path / 'profiles' / 'my_daily.json')
        self.daily.on_hide()  # flushes dirty draft
        self.assertTrue(self.draft_path.is_file())

        restored = DailyPanel(self.tabs, draft_path=self.draft_path)
        self.assertEqual(restored.totals['energy'].get(), '64')
        self.assertEqual(restored.totals['score'].get(), '100')
        self.assertEqual(restored.last_profile, str(self.tmp_path / 'profiles' / 'my_daily.json'))
        self.assertEqual(restored.read()['energy'], 64)
        self.assertEqual(len(restored.read()['wishes']), 6)

    def test_practicing_with_an_example_never_replaces_the_draft(self):
        daily = self.daily
        daily.totals['energy'].set('未填完')
        daily.rows[0]['name'].set('我的心愿')
        daily.rows[0]['seconds'].set('18')
        daily.rows[0]['kind'].set(KINDS['done'])
        expected = daily._draft_payload()
        daily.example_button.invoke()
        self.assertEqual(daily.itemcget('wish-title', 'text'), '示例心愿')
        self.assertEqual(daily.example_button.cget('text'), '返回草稿')
        self.assertEqual(daily.read(), self.sample)
        daily.totals['energy'].set('39')
        daily.calculate()
        daily.on_hide()
        self.assertEqual(json.loads(self.draft_path.read_text(encoding='utf8')), expected)
        daily.example_button.invoke()
        self.assertEqual(daily._draft_payload(), expected)
        self.assertEqual(daily.itemcget('wish-title', 'text'), '今日心愿')
        self.assertEqual(daily.example_button.cget('text'), '载入示例')

    def test_old_sample_copy_is_identified_without_changing_the_file(self):
        self.daily.populate(self.sample)
        before = self.draft_path.read_bytes()
        restored = DailyPanel(self.tabs, draft_path=self.draft_path)
        self.tabs.add(restored)
        self.tabs.select(restored)
        self.root.update()
        self.assertIn('与内置示例相同', restored.itemcget('wish-note', 'text'))
        self.assertEqual(before, self.draft_path.read_bytes())
        restored.totals['energy'].set('64')
        self.assertNotIn('内置示例', restored.itemcget('wish-note', 'text'))

    def test_draft_resilient_when_cache_missing_corrupt_or_unwritable(self):
        # 1. Corrupt JSON file
        corrupt = self.tmp_path / 'corrupt.json'
        corrupt.write_text('{not valid json', encoding='utf-8')
        p1 = DailyPanel(self.tabs, draft_path=corrupt)
        self.assertEqual(p1.totals['exchange_seconds'].get(), '30')

        # 2. Unwritable path (parent is a regular file, so mkdir raises OSError)
        blocker = self.tmp_path / 'not_a_dir'
        blocker.write_text('file', encoding='utf-8')
        unwritable = blocker / 'daily_wishes_draft.json'
        p2 = DailyPanel(self.tabs, draft_path=unwritable)
        p2.populate(self.sample)
        self.assertFalse(p2.save_draft())
        self.assertEqual(p2.read()['energy'], 87)

        # 3. draft_path=None disables persistence cleanly
        p3 = DailyPanel(self.tabs, draft_path=None)
        p3.populate(self.sample)
        self.assertFalse(p3.save_draft())

    def test_kind_switch_disables_and_omits_irrelevant_fields(self):
        self.daily.populate(self.sample)

        # 校验各类型初始控件启用/禁用状态
        for idx, wish in enumerate(self.sample['wishes']):
            needed = KIND_FIELDS[wish['kind']]
            for field in ('seconds', 'energy'):
                expected_state = 'normal' if field in needed else 'disabled'
                self.assertEqual(str(self.daily.row_widgets[idx][field].cget('state')), expected_state)

        # 将第 4 项（普通任务 seconds=12）切为“已完成”，旧 seconds 保留在控件但被禁用且 read() 忽略
        self.daily.rows[3]['kind'].set(KINDS['done'])
        self.assertEqual(str(self.daily.row_widgets[3]['seconds'].cget('state')), 'disabled')
        self.assertEqual(str(self.daily.row_widgets[3]['energy'].cget('state')), 'disabled')
        self.daily.totals['score'].set('200')
        data = self.daily.read()
        self.assertNotIn('seconds', data['wishes'][3])
        self.assertNotIn('energy', data['wishes'][3])
        validate_daily(data)
        self.daily.calculate()
        self.assertNotIn('无需填写', self.daily.result.get())

        # 将第 2 项（副本扫荡 seconds=18, energy=40）切为“暂不可做”，两个字段均禁用并被 read() 忽略
        self.daily.rows[1]['kind'].set(KINDS['unavailable'])
        self.assertEqual(str(self.daily.row_widgets[1]['seconds'].cget('state')), 'disabled')
        self.assertEqual(str(self.daily.row_widgets[1]['energy'].cget('state')), 'disabled')
        data2 = self.daily.read()
        self.assertNotIn('seconds', data2['wishes'][1])
        self.assertNotIn('energy', data2['wishes'][1])
        validate_daily(data2)

        # 切回“普通任务”时 seconds 恢复可编辑且原值未丢失，energy 仍禁用
        self.daily.rows[1]['kind'].set(KINDS['task'])
        self.assertEqual(str(self.daily.row_widgets[1]['seconds'].cget('state')), 'normal')
        self.assertEqual(str(self.daily.row_widgets[1]['energy'].cget('state')), 'disabled')
        self.assertEqual(self.daily.read()['wishes'][1]['seconds'], 18)
        self.assertNotIn('energy', self.daily.read()['wishes'][1])

        # 确认 tasks/daily_plan.py 仍保留 <= 1 次扫荡规则
        two_sweeps = json.loads(EXAMPLE.read_text(encoding='utf-8'))
        two_sweeps['wishes'][2:] = [
            {'name': f'挑战{i}', 'kind': 'sweep', 'points': 200, 'seconds': 10, 'energy': 20}
            for i in range(4)
        ]
        self.assertIsNone(plan_daily(two_sweeps)['best'])

    def test_populate_triggers_single_invalidate(self):
        with patch.object(self.daily, 'invalidate', wraps=self.daily.invalidate) as inv_spy, patch.object(
            self.daily.result, 'set', wraps=self.daily.result.set
        ) as set_spy:
            self.daily.populate(self.sample)
        self.assertEqual(inv_spy.call_count, 1)
        self.assertEqual(set_spy.call_count, 1)

    def test_dial_not_reset_on_resize(self):
        self.daily.totals['score'].set('250')
        self.root.update()
        self.assertAlmostEqual(float(self.daily.itemcget(self.daily.dial, 'extent')), -180.0, places=1)
        self.root.animated = True
        self.daily.prepared = None
        self.daily.draw()
        self.assertIsNone(self.daily.motion)
        self.assertAlmostEqual(float(self.daily.itemcget(self.daily.dial, 'extent')), -180.0, places=1)

    def test_scan_supports_jpg_jpeg_and_runs_off_main_thread(self):
        folder = self.tmp_path / 'demo'
        make(folder, daily=True)
        # 构造 JPEG 截图测试 *.jpg/*.jpeg 支持
        png_frame = cv2.imread(str(folder / 'frames' / '000.png'))
        self.assertIsNotNone(png_frame)
        jpg_path = folder / 'frames' / '000.jpg'
        self.assertTrue(
            cv2.imwrite(
                str(jpg_path),
                png_frame,
                [
                    int(cv2.IMWRITE_JPEG_QUALITY),
                    100,
                    int(cv2.IMWRITE_JPEG_SAMPLING_FACTOR),
                    int(cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444),
                ],
            )
        )

        main_tid = threading.get_ident()
        worker_tids = []
        ui_tick_before_worker_done = []
        worker_finished = threading.Event()

        from tasks import visual_flow as vf

        orig_read_daily = vf.read_daily

        def slow_read_daily(spec, markers, frame):
            worker_tids.append(threading.get_ident())
            time.sleep(0.08)
            res = orig_read_daily(spec, markers, frame)
            worker_finished.set()
            return res

        def ui_probe():
            ui_tick_before_worker_done.append(not worker_finished.is_set())

        self.root.after(15, ui_probe)
        with patch('tkinter.filedialog.askopenfilename', side_effect=[str(folder / 'profile.json'), str(jpg_path)]) as dlg, patch(
            'tasks.visual_flow.read_daily', side_effect=slow_read_daily
        ):
            self.daily.scan()

        # 确认第 2 次文件框允许 *.png *.jpg *.jpeg
        screenshot_filetypes = dlg.call_args_list[1].kwargs['filetypes']
        patterns = ' '.join(pattern for _, pattern in screenshot_filetypes)
        self.assertIn('*.png', patterns)
        self.assertIn('*.jpg', patterns)
        self.assertIn('*.jpeg', patterns)

        # 确认 OCR 在后台线程执行且期间主线程事件循环保持响应
        self.assertEqual(len(worker_tids), 1)
        self.assertNotEqual(worker_tids[0], main_tid)
        self.assertTrue(any(ui_tick_before_worker_done), 'Tk UI main loop was blocked during scan()')

        # 确认扫描结果与状态正确回填且 last_profile 已保存
        self.assertIn('预计 30 秒', self.daily.result.get())
        self.assertEqual(self.daily.read()['energy'], 87)
        self.assertEqual(self.daily.last_profile, str(folder / 'profile.json'))
        self.assertTrue(self.daily.scan_button.instate(['!disabled']))

        # 下次 scan 时自动以 last_profile 作为 initialdir/initialfile
        with patch('tkinter.filedialog.askopenfilename', return_value='') as dlg2:
            self.daily.scan()
        self.assertEqual(dlg2.call_args.kwargs.get('initialdir'), str(folder))
        self.assertEqual(dlg2.call_args.kwargs.get('initialfile'), 'profile.json')

    def test_scan_non_blocking_mode_and_error_recovery(self):
        folder = self.tmp_path / 'demo_err'
        make(folder, daily=True)
        self.daily.populate(self.sample)
        self.daily.totals['energy'].set('55')

        # 非阻塞模式 scan(wait=False) 立即返回并显示后台状态，事件循环泵入后报错保留原表格
        bad_img = folder / 'missing.jpeg'
        with patch('tkinter.filedialog.askopenfilename', side_effect=[str(folder / 'profile.json'), str(bad_img)]):
            self.daily.scan(wait=False)
        deadline = time.monotonic() + 3.0
        while self.daily._scanning and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertFalse(self.daily._scanning)
        self.assertIn('截图识别失败，已保留原表格', self.daily.result.get())
        self.assertEqual(self.daily.read()['energy'], 55)
        self.assertTrue(self.daily.scan_button.instate(['!disabled']))


class AstForbiddenImportsTest(unittest.TestCase):
    def test_zero_forbidden_imports(self):
        targets = [
            ROOT / 'console' / 'daily.py',
            ROOT / 'tasks' / 'daily_plan.py',
            Path(__file__).resolve(),
        ]
        for path in targets:
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split('.')[0]
                        self.assertNotIn(top, FORBIDDEN_IMPORTS, f'{path}: forbidden import {top}')
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split('.')[0]
                    self.assertNotIn(top, FORBIDDEN_IMPORTS, f'{path}: forbidden from-import {top}')


if __name__ == '__main__':
    unittest.main(verbosity=2)
