"""浏览器无需联网或 Tk 的离线预览导出与独立入口契约。"""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import start_gui
from console import offline_preview
from console.offline_preview import ROOT, _recording, build_preview, export_preview


class OfflinePreviewTest(unittest.TestCase):
    def test_standalone_cli_creates_new_page_and_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / '离线 预览.html'
            args = [sys.executable, str(ROOT / 'start_nav.py'), '--offline-preview', str(output)]
            result = subprocess.run(args, cwd=directory, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(output.read_text(encoding='utf-8'), build_preview())
            output.write_text('keep', encoding='utf-8')
            result = subprocess.run(args, cwd=directory, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(output.read_text(encoding='utf-8'), 'keep')
            self.assertFalse((Path(directory) / 'data').exists())

    def test_gui_browser_entry_without_tk_or_task(self):
        with tempfile.TemporaryDirectory() as directory:
            file = export_preview(Path(directory) / '示例.html')
            with (patch.object(offline_preview, 'export_preview', return_value=file),
                  patch.object(offline_preview.webbrowser, 'open', return_value=True) as browser,
                  patch.object(start_gui, 'AutonomousCollectorApp') as app,
                  patch('builtins.print')):
                start_gui.main(['--offline-preview'])
                browser.assert_called_once_with(file.as_uri())
                app.assert_not_called()

    def test_no_display_uses_browser_instead_of_starting_tk(self):
        with (patch.object(sys, 'platform', 'linux'), patch.dict(os.environ, {'DISPLAY': ''}),
              patch.object(offline_preview, 'open_preview') as preview, patch('builtins.print')):
            start_gui.main([])
            preview.assert_called_once_with()

    def test_trace_data_excludes_extra_fields_and_rejects_bad_timestamps(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'sim.jsonl'
            row = dict(clock='simulation', ts=1, region_id='demo', state='test', x=1, y=2,
                       collections_succeeded=0, local_path='private')
            for last in (dict(ts=2), dict(ts=0), dict(ts=2, clock='monotonic'),
                         dict(ts=2, region_id='other'), dict(ts=2, y=float('nan'))):
                with self.subTest(last=last):
                    path.write_text(json.dumps(row) + '\n' + json.dumps(row | last), encoding='utf-8')
                    if last == dict(ts=2):
                        self.assertNotIn('local_path', offline_preview._trace_sample(path)[0])
                    else:
                        with self.assertRaises(ValueError):
                            offline_preview._trace_sample(path)

    def test_plans_and_recorded_area_data(self):
        page = build_preview()
        self.assertNotIn('<!--OFFLINE_DATA-->', page)
        self.assertNotIn('<script src=', page)
        self.assertIn("default-src 'none'", page)
        model = json.loads(page.split('id="payload">')[1].split('</script>')[0])
        self.assertEqual(len(model['plans']), 40)
        for key, path in model['plans'].items():
            start, end, _ = map(int, key.split('-'))
            self.assertNotEqual(start, end)
            self.assertEqual(path[0], model['stations'][start]['point'])
            self.assertEqual(path[-1], model['stations'][end]['point'])
        self.assertGreater(len(model['plans']['0-1-1']), len(model['plans']['0-1-0']))
        areas = {item['name']: item for item in model['areas']}
        self.assertEqual(len(areas), 17)
        self.assertEqual(sum(len(a['tracks']) for a in areas.values()), 137)
        self.assertEqual(sum(len(item['groups']) for item in areas.values()), 245)
        self.assertEqual(sum(len(a['events']) for a in areas.values()), 638)
        reviews = [r for a in areas.values() for r in a['reviews']]
        self.assertEqual(sum(r['verdict']=='可见' for r in reviews), 318)
        self.assertEqual(sum(r['verdict']=='相悖' for r in reviews), 320)
        self.assertEqual(sum(r['track'] is None for r in reviews), 45)
        self.assertEqual(sum(r['insert'] for r in reviews), 3)
        self.assertEqual([j for j,r in enumerate(areas['布灵村']['reviews'],1) if r['insert']], [43,44,45])
        self.assertTrue(all(len(a['reviews'])==len(a['events']) for a in areas.values()))
        self.assertNotIn('cache/gemini', page)
        self.assertNotIn('before_landmark', page)
        self.assertEqual([e[1] for e in areas['落石谷']['events'] if e[0] == 'glide'], [20.1, 58, 106.8])
        self.assertEqual(areas['乐佳朵街区']['groups'][-1]['count'], 38)
        self.assertTrue(all(row['clock'] == 'simulation' for row in model['trace']))
        self.assertEqual(model['trace'][-1]['collections_succeeded'], 2)

    def test_reject_inconsistent_cue_source_and_time(self):
        sample = dict(start=10, hz=5, groups=[dict(first=1, last=3, observed=14, scene='高台')],
                      tracks=[[50, 0, 0]], url='https://www.bilibili.com/video/BV1mBDYBAELq/?p=6')
        for part, rows in [(5, []), (6, [['key', 10, 10.4]]), (6, [['rise', 12, 11]]),
                           (6, [['jump', 13, 16]]), (6, [['jump', 11, 11], ['jump', 10, 10]])]:
            with self.assertRaises(ValueError):
                _recording('落石谷', sample, dict(part=part, events=rows))

    @unittest.skipUnless(shutil.which('node'), '需要 Node.js 检查离线页面')
    def test_cue_selection_keeps_count_and_missing_positions_independent(self):
        harness = r"""
const html=require('fs').readFileSync(0,'utf8');
const assert=require('assert/strict');
class Element {
  constructor(){this.style={};this.checked=false;this.replaceChildren()}
  get options(){return this.children}
  replaceChildren(){this.children=[];this.selectedIndex=0;this.value=''}
  add(item){this.children.push(item);if(this.children.length===1)this.value=item.value}
  append(...items){this.children.push(...items)}
  setAttribute(k,v){this[k]=v}
  getBoundingClientRect(){return {top:0}}
}
const elements={};
const document={getElementById:id=>elements[id]??=new Element(),querySelectorAll:()=>[],
  addEventListener(){},createElement:()=>new Element(),createElementNS:()=>new Element()};
class Option{constructor(text,value){this.text=text;this.value=String(value)}}
document.getElementById('payload').textContent=html.split('id="payload">')[1].split('</script>')[0];
const script=html.split('<script>')[1].split('</script>')[0];
eval(script+`
assert.equal(data.areas[$('region').selectedIndex].name,'心愿洞窟');
$('region').onchange();
for(const [frame,value] of [[364,'—'],[365,0],[499,0],[500,3],[3960,14],[3961,17],
                            [7067,34],[7164,34],[7165,37],[7633,37],[7634,40]]){
  seek(frame/30);
  assert.equal($('count').textContent,value+' / 40');
  if(frame===7067)assert.equal($('gap').hidden,false);
}
seek(3961/30);
assert.equal($('count').textContent,'17 / 40');
$('region').selectedIndex=data.areas.findIndex(a=>a.name==='落石谷');
$('region').onchange();
$('cueFilter').value='rise';$('cueFilter').onchange();
$('marks').children[0].onclick();
assert.equal(now,8.3);
assert.equal($('gap').hidden,false);
assert.equal($('count').textContent,'— / 40');
$('cueFilter').value='glide';$('cueFilter').onchange();
assert.equal($('marks').children.length,3);
$('marks').children[0].onclick();
assert.equal(now,20.1);
assert.equal($('count').textContent,'6 / 40');
assert.equal($('cueNow').textContent,'#8 飞花滑翔 · 可见 · 9 → 9 颗 · 缺轨迹');
seek(22);
assert.equal($('gap').hidden,false);
assert.equal($('marker').style.display,'none');
seek(24);
assert.equal($('count').textContent,'9 / 40');
$('region').selectedIndex=data.areas.findIndex(a=>a.name==='乐佳朵街区');
$('region').onchange();seek(end);
assert.equal($('count').textContent,'38 / 40');
assert.equal($('cueFilter').value,'groups');
const choose=key=>{$('cueFilter').value=key;$('cueFilter').onchange()};
for(const [areaNo,area] of data.areas.entries()){
  $('region').selectedIndex=areaNo;
  $('region').onchange();
  for(const [key,match] of [['visible',r=>r.verdict==='可见'],['disputed',r=>r.verdict==='相悖'],
                            ['insert',r=>r.insert],['untracked',r=>r.track===null]]){
    const indices=area.reviews.flatMap((r,i)=>match(r)?[i]:[]);
    assert.equal($('cueFilter').options.some(o=>o.value===key),Boolean(indices.length));
    if(!indices.length)continue;
    choose(key);
    const buttons=$('marks').children;
    assert.equal(buttons.length,indices.length);
    indices.forEach((id,k)=>{
      assert.equal(buttons[k].children[2].textContent,'#'+(id+1));
      const r=area.reviews[id],details=buttons[k].children[1].children[0];
      assert.ok(details.textContent.includes(r.before+' → '+r.after+' 颗'));
      assert.equal(details['data-state'],r.insert?'插片':r.verdict);
      buttons[k].onclick();
      assert.equal(now,area.events[id][1]);
      assert.equal(buttons[k]['aria-current'],'true');
      assert.ok($('cueNow').textContent.includes('#'+(id+1)+' '));
      if(r.insert){
        assert.equal($('count').textContent,'26 / 40');
        assert.ok($('cueNow').textContent.includes('后段插片'));
        assert.equal($('gap').hidden,false);
      }
    });
  }
}
$('region').selectedIndex=data.areas.findIndex(a=>a.name==='埋骨地');
$('region').onchange();
choose('all');
for(const i of [4,5,4]){
  $('marks').children[i].onclick();
  assert.equal(now,24.9);
  assert.equal($('marks').children[i]['aria-current'],'true');
  assert.equal($('marks').children.filter(b=>b['aria-current']==='true').length,1);
}
seek(25.3);
assert.equal($('marks').children[5]['aria-current'],'true');
`);
"""
        result = subprocess.run([shutil.which('node'), '-e', harness], input=build_preview().encode(),
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf8', errors='replace'))

    def test_optional_dual_confirmation_is_complete_and_does_not_modify_templates(self):
        sample = dict(start=1, hz=5, fps=30, groups=[dict(first=1, last=3, observed=3, scene='洞口')],
                      tracks=[[5, 0, 0, 1, 1]], confirmed_frames={'0': 31, '3': 67})
        result = _recording('示例', sample)
        self.assertEqual(result['zeroTime'], 31/30)
        self.assertEqual(result['groups'][0]['time'], 67/30)
        self.assertEqual(sample['groups'][0]['observed'], 3)
        for changes in [dict(fps=False), dict(fps=0), dict(confirmed_frames=None),
                        *(dict(confirmed_frames=v) for v in (
                            {'0': 31}, {'0': 31, '3': 67, '5': 80}, {'0': 29, '3': 67},
                            {'0': 31, '3': 31}, {'0': 31, '3': True}, {'0': 31, '3': 67.5}))]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                _recording('示例', sample | changes)

    def test_reject_corrupt_relative_tracks_and_out_of_order_counts(self):
        sample = dict(start=0, hz=5, groups=[
            dict(first=1, last=1, observed=0.5, scene='甲'),
            dict(first=2, last=4, observed=2, scene='乙'),
        ], tracks=[[0, 0, 0, 3, 4], [8, 0, 0]])
        self.assertEqual(_recording('示例', sample)['tracks'], sample['tracks'])
        for tracks in ([], [[0, 0]], [[0, 0, 0], [0, 1, 1]], [[0, float('inf'), 3]]):
            with self.subTest(tracks=tracks), self.assertRaises(ValueError):
                _recording('示例', sample | {'tracks': tracks})
        for change in (dict(observed=0.5), dict(first=1), dict(last=41)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                invalid = deepcopy(sample)
                invalid['groups'][1].update(change)
                _recording('示例', invalid)
