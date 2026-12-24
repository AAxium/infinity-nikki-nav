from dataclasses import replace
from pathlib import Path
import json
import math
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from tasks.pursuit_cave import REPLAY
from tasks.pursuit_cave_forms import SIDECAR, icon_image, load_icons, load_rows, masked_digest, save_icons
from tasks.pursuit_cave_hud import FIRST, FORM_REFS, icon_states, read_forms
from tasks.pursuit_cave_stream import Observation, SceneIndex, Span, Traversal
from tools.cave_stream import candidate_spans, grade, manual_checks, recording, scan, stream_report
from tools.cave_stress import disrupted, schedules, verify
from tools.record_pursuit import record


class StreamTest(unittest.TestCase):
    def setUp(self):
        self.a = Span(1, 30, 48, 6, 'normal')
        self.b = Span(2, 48, 66, 6, 'normal')

    @staticmethod
    def observed(*positions):
        return [(1000 + i*.1, Observation(pos, 6, 'normal')) for i, pos in enumerate(positions)]

    def test_standalone_icon_readings_match_the_batch_scoring(self):
        rng = np.random.default_rng(211)
        icons = rng.integers(0, 255, (max(FORM_REFS)-FIRST+1, 73, 119), np.uint8)
        indices = [i-FIRST for i in FORM_REFS]
        refs = icons[indices]
        frames = [indices[0], indices[-1], 21, 0]
        batch = icon_states(icons)
        expected = ['normal' if batch['normal'][i] else 'small' if batch['small'][i] else None for i in frames]
        self.assertEqual(expected, ['small', 'normal', None, None])
        self.assertEqual(read_forms(refs, icons[frames]), expected)
        with self.assertRaises(ValueError):
            read_forms(refs[1:], icons[:1])
        with self.assertRaises(ValueError):
            read_forms(np.zeros_like(refs), icons[:1])

    def test_find_position_without_count_or_clock_but_reject_conflicts(self):
        rng = np.random.default_rng(26)
        maps = rng.normal(size=(4,1212)).astype(np.float32)
        maps /= np.linalg.norm(maps, axis=1, keepdims=True)
        scenes = rng.integers(0, 255, (4,60,120), np.uint8)
        scenes[3] = scenes[0]
        maps[3] = maps[0]
        idx = SceneIndex([3,6,9,33], scenes, maps)
        self.assertEqual(idx.locate(scenes[1], maps[1]), 6)
        self.assertIsNone(idx.locate(scenes[0], maps[0]))
        self.assertIsNone(idx.locate(scenes[1], maps[0]))
        self.assertIsNone(idx.locate(scenes[1], np.zeros_like(maps[0])))
        with self.assertRaises(ValueError):
            SceneIndex([4,6,9,12], scenes, maps)
        with self.assertRaises(ValueError):
            SceneIndex([3,6,9,12], scenes[1:], maps)

    def test_two_spans_share_an_endpoint_but_have_distinct_receipts(self):
        feed = self.observed(*range(27, 70, 3))
        receipts = scan([self.a, self.b], feed)
        self.assertEqual([(r.number, r.first, r.last, r.reason) for r in receipts],
                         [(1,1,7,'ok'),(2,7,13,'ok')])
        self.assertEqual(scan([self.a], self.observed(*range(36, 51, 3))), [])
        row = stream_report([self.a, self.b], feed, list(range(28, 72, 3)))
        self.assertEqual(row['reverse'], [])
        self.assertEqual(row['attempts'][0], dict(number=1, first=31, last=49, reason='ok'))
        self.assertEqual(grade(self.a, [row]*4), 'ok')
        other = dict(row, reverse=[1])
        self.assertEqual(grade(self.a, [row,other]), 'reverse')
        other = dict(row, attempts=row['attempts']*2)
        self.assertEqual(grade(self.a, [row,other]), 'repeated')
        for first, verdict in ((27, 'spread'), (25, 'timing')):
            other = dict(row, attempts=[dict(row['attempts'][0], first=first)])
            self.assertEqual(grade(self.a, [row,other]), verdict)
        # 起帧相差 4 帧且止帧迟 4 帧时，不能只报告起点分歧。
        late = dict(row, attempts=[dict(row['attempts'][0], first=27, last=52)])
        self.assertEqual(grade(self.a, [row, late]), 'timing')

    def test_discontinuities_end_a_span_without_filling_the_rest(self):
        for reason, changes in [('counter', dict(count=3)), ('form', dict(form='small')),
                                ('scene', dict(position=None)), ('reverse', dict(position=27)),
                                ('skip', dict(position=42)), ('form', dict(form=None)),
                                ('counter', dict(count=None))]:
            with self.subTest(reason=reason):
                feed = self.observed(*range(27, 51, 3))
                ts, point = feed[3]
                feed[3] = ts, replace(point, **changes)
                receipts = scan([self.a], feed)
                self.assertEqual(receipts[0].reason, reason)
                self.assertNotIn('ok', [r.reason for r in receipts])
        for ts, reason in ((1000.1,'clock'), (math.nan,'clock'), (1000.6,'gap'), (999.,'clock')):
            feed = self.observed(27,30,33,36)
            feed[2] = ts, feed[2][1]
            self.assertEqual(scan([self.a], feed)[0].reason, reason)
        self.assertEqual(scan([self.a], self.observed(27,30,33,33,33))[0].reason, 'stationary')
        self.assertEqual(scan([self.a], self.observed(27,30,33))[0].reason, 'incomplete')
        self.assertEqual(scan([self.a], self.observed(48,45,42,39,36,33,30,27)), [])
        self.assertEqual(scan([self.a], self.observed(24,24,24,24)), [])

    def test_drop_and_record_schedules_keep_phases_and_never_use_templates(self):
        streams = {}
        for i in range(60):
            for key in schedules(i):
                streams.setdefault(key, []).append(i)
        self.assertEqual(sorted(k[1] for k in streams if k[0]=='masked'), [1,2,4,5])
        for (case,phase), ids in streams.items():
            self.assertFalse(any(i%3==0 for i in ids))
            self.assertEqual(len(ids), {'masked':10, 'drop_one_in_five':16}.get(case,20))
            self.assertTrue(all(i%(6 if case=='masked' else 3)==phase for i in ids))
        self.assertEqual(streams['drop_one_in_five',1][:5], [1,4,10,13,16])

    def test_low_rate_rounding_is_not_a_license_to_jump_a_gap_or_skip_the_middle(self):
        def reason(dt, *positions):
            events = scan([self.a], [(dt*i, Observation(pos,6,'normal'))
                                     for i, pos in enumerate(positions)])
            return events[0].reason
        self.assertEqual(reason(.2,24,30,39,45,48), 'ok')
        self.assertEqual(reason(.1,24,30,39,45,48), 'skip')
        self.assertEqual(reason(.2,24,30,42,48), 'skip')
        self.assertEqual(reason(.2,30,39,48), 'sparse')
        stalled = [(.3*i, Observation(pos,6,'normal')) for i,pos in enumerate([24,30,39,45,48])]
        self.assertEqual(scan([self.a], stalled), [])

    def test_deliberate_freeze_loss_and_delay_stop_verified_attempts(self):
        spans = [self.a,self.b]
        feed = self.observed(*range(27,70,3))
        frames = list(range(28,72,3))
        raw = stream_report(spans, feed, frames)
        cases = disrupted(spans, feed, frames, raw)
        self.assertEqual(set(cases), {'pause','unknown','freeze','counter','scene'})
        for result in cases.values():
            self.assertEqual(result['checked'], [1,2])
            self.assertEqual(result['trials'], 10)
            self.assertEqual(result['completed'], [])
        sparse = [(i*.2, Observation(v,6,'normal')) for i,v in enumerate((24,30,39,48))]
        row = stream_report([self.a], sparse, [25,31,40,49])
        for result in disrupted([self.a], sparse, [25,31,40,49], row).values():
            self.assertEqual(result['trials'], 1)
            self.assertEqual(result['completed'], [])

    def test_same_start_after_pause_or_freeze_cannot_restart_a_failed_attempt(self):
        for reason, positions in [('stationary', [27,30,30,30,33,36,39,42,45,48]),
                                  ('gap', [27,30,30,33,36,39,42,45,48]),
                                  ('scene', [27,30,None,30,33,36,39,42,45,48])]:
            with self.subTest(reason=reason):
                feed = self.observed(*positions)
                if reason == 'gap':
                    feed = [(t + (.4 if i >= 2 else 0), s) for i, (t,s) in enumerate(feed)]
                self.assertEqual([r.reason for r in scan([self.a], feed)], [reason])
        fresh = self.observed(27,30,30,30,27,30,33,36,39,42,45,48)
        row = stream_report([self.a], fresh, range(len(fresh)))
        self.assertEqual([r['reason'] for r in row['attempts']], ['stationary', 'ok'])
        self.assertEqual(grade(self.a, [row]), 'repeated')

    def test_stress_guard_rejects_undetected_regression(self):
        passed = [j for j, (press, *_) in enumerate(REPLAY['simulated_keys'], 1)
                  if REPLAY['stream_checks'][str(press)][0] == 'ok']
        report = dict(summary={name:dict(passed=passed,confirmed=[40,40])
                               for name in ('original','masked_10hz')},
                      streams={'original':[dict(reverse=[])]}, forms_from_masked_pixels=0,
                      injections={'original-1':{'pause':dict(trials=1,completed=[])}})
        verify(report)
        for group, key, value in [
                (report, 'forms_from_masked_pixels', 1),
                (report['streams']['original'][0], 'reverse', [1]),
                (report['summary']['masked_10hz'], 'passed', passed[:-1]),
                (report['summary']['original'], 'confirmed', [40,37]),
                (report['injections']['original-1']['pause'], 'trials', 0),
                (report['injections']['original-1']['pause'], 'completed', [[5,610]])]:
            with self.subTest(field=key), patch.dict(group, {key:value}), self.assertRaises(ValueError):
                verify(report)

    def test_validation_preserves_all_reference_endpoints_and_excludes_shortcuts(self):
        def state(i):
            return 'small' if 4300 < i < 4600 else 'normal'
        data = {i:state(i) for i in range(360, 7633, 3)}
        spans, errors = candidate_spans(data)
        self.assertEqual(len(spans) + len(errors), 60)
        self.assertEqual(len(REPLAY['clip_ends']), 60)
        self.assertEqual([k for k,v in errors.items() if v=='rope'], [16,17,18,19,20,49])
        self.assertEqual(errors[2], 'boundary')
        self.assertEqual(errors[11], 'direction')
        self.assertEqual(spans[0], Span(1,384,402,0,'normal'))
        self.assertEqual(next(s.form for s in spans if s.number==40), 'small')
        data[393] = None
        self.assertEqual(candidate_spans(data)[1][1], 'reference_form')
        with self.assertRaises(ValueError):
            Traversal([self.b, self.a])
        with self.assertRaises(ValueError):
            Traversal([self.a, self.a])
        with self.assertRaises(ValueError):
            replace(self.a, first=31)

    def test_manual_does_not_show_partial_success_as_verified(self):
        row = dict(number=1, first=385, last=401, reason='ok')
        rows = [dict(attempts=[row])] * 4
        self.assertEqual(manual_checks({1:'ok'}, rows), {'385':['ok',385,401]})
        with self.assertRaises(ValueError):
            manual_checks({1:'ok'}, rows[:3])
        with self.assertRaises(ValueError):
            grade(self.a, [])
        self.assertEqual(len(REPLAY['stream_checks']), 60)
        statuses = REPLAY['stream_checks']
        self.assertEqual(set(statuses), set(REPLAY['timing_checks']))
        self.assertEqual(sum(r[0]=='ok' for r in statuses.values()), 26)
        for (press, _, _, _), last in zip(REPLAY['simulated_keys'], REPLAY['clip_ends']):
            evidence = statuses[str(press)]
            if evidence[0]=='ok':
                self.assertEqual(len(evidence), 3)
                self.assertLessEqual(abs(evidence[1]-press+1), 3)
                self.assertLessEqual(abs(evidence[2]-last), 3)
            self.assertTrue(all(f % 3 for f in evidence[1:]))

    def test_form_sidecar_preserves_mask_without_trusting_moved_or_modified_frames(self):
        rng = np.random.default_rng(267)
        pixels = rng.integers(0, 255, (540,960,3), np.uint8)
        icons = rng.integers(0, 255, (6,73,119), np.uint8)
        icons[-1] = icon_image(pixels)
        rect = (0,0,960,540)
        capture, guard = Mock(), Mock()
        guard.is_stopped = False
        guard.estop_event.wait.side_effect = lambda _: setattr(guard, 'is_stopped', True)
        capture.locator.locate.return_value = SimpleNamespace(hwnd=4, pid=18, client_rect=rect)
        capture.capture.return_value = SimpleNamespace(client_rect=rect, raw_size=(960,540),
                                                       is_foreground=True, norm_bgr=pixels)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'refs.npz'
            save_icons(path, icons)
            np.testing.assert_array_equal(load_icons(path),icons)
            with self.assertRaises(FileExistsError):
                save_icons(path, icons)
            with self.assertRaises(ValueError):
                masked_digest(pixels)
            output = Path(temp)/'local'
            with patch('tasks.pursuit_cave_forms.TEMPLATES', path):
                record(output, capture, guard, '心愿洞窟', None, 1, log=lambda _:None)
            folder = output/'frames'
            ts = json.loads((folder/'timestamps.json').read_text('utf8'))
            rows = load_rows(folder, icons, ts)
            self.assertEqual(rows[0]['form'], 'normal')
            self.assertEqual(set(rows[0]), {'file','seconds','form','digest'})
            image_path = folder/'00000.png'
            masked = cv2.imdecode(np.frombuffer(image_path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
            self.assertFalse(masked[475:].any())
            np.testing.assert_array_equal(masked[:475], pixels[:475])
            self.assertTrue(pixels[475:].any())
            self.assertEqual(masked_digest(masked),rows[0]['digest'])
            self.assertEqual(read_forms(icons, icon_image(masked)[None]), [None])
            with self.assertRaisesRegex(ValueError, '形态记录'):
                load_rows(folder, icons[::-1], ts)
            with self.assertRaisesRegex(ValueError, '形态记录'):
                load_rows(folder, icons, [ts[0]+.01])
            ref = Mock(icons=icons, spans=[self.a])
            ref.observe.return_value = Observation(27,6,None)
            with patch('tools.cave_stream.CaveProgress'):
                result = recording(folder, ref)
                self.assertEqual(result['form_readings'],1)
                self.assertEqual(result['form_source'],'capture')
                masked[0,0,0] ^= 1
                image_path.write_bytes(cv2.imencode('.png', masked)[1].tobytes())
                with self.assertRaisesRegex(ValueError, '校验值'):
                    recording(folder, ref)
            data = json.loads((folder/SIDECAR).read_text(encoding='utf8'))
            data['samples'][0]['form'] = 'inferred-outfit'
            (folder/SIDECAR).write_text(json.dumps(data), encoding='utf8')
            with self.assertRaisesRegex(ValueError,'形态记录'):
                load_rows(folder, icons, ts)

    def test_recording_requires_timestamps_and_contiguous_numbering(self):
        with tempfile.TemporaryDirectory() as temp:
            d = Path(temp)
            ref = Mock()
            ref.spans = [self.a]
            ref.observe.side_effect = [s for t,s in self.observed(*range(27, 51, 3))]
            image = cv2.imencode('.png', np.ones((540,960,3), np.uint8))[1].tobytes()
            for i in range(1,8):
                (d/f'{i:05d}.png').write_bytes(image)
            with self.assertRaisesRegex(ValueError, '缺帧'):
                recording(d, ref)
            (d/'00000.png').write_bytes(image)
            (d/'timestamps.json').write_text(json.dumps([i*.1 for i in range(8)]), encoding='utf8')
            with patch('tools.cave_stream.CaveProgress') as progress:
                progress.return_value.milestones.confirmed = 6
                report = recording(d, ref)
            self.assertEqual(report['attempts'], [dict(number=1, first=1, last=7, reason='ok')])
            self.assertEqual(report['confirmed'], 6)
            self.assertTrue(report['simulation'])
            self.assertEqual(report['scope'], 'single_recording')
            self.assertEqual(report['observed_once'], [1])
            self.assertNotIn('verdicts', report)
            self.assertNotIn('stream_checks', report)
            black = cv2.imencode('.png', np.zeros((540,960,3), np.uint8))[1].tobytes()
            for f in d.glob('*.png'):
                f.write_bytes(black)
            # Even a spurious label from the icon classifier cannot lift an old mask.
            ref.observe.side_effect = [s for t,s in self.observed(*range(27, 51, 3))]
            with patch('tools.cave_stream.CaveProgress') as progress:
                progress.return_value.milestones.confirmed = 6
                old = recording(d, ref)
            self.assertEqual(old['confirmed'], 6)
            self.assertEqual(old['located'], 8)
            self.assertEqual(old['form_source'], 'masked')
            self.assertEqual(old['masked_without_form'], 8)
            self.assertEqual(old['form_readings'], 0)
            self.assertEqual(old['attempts'], [])

    def test_record_rate_uses_capture_time_and_rejects_clock_failures(self):
        rect = (0,0,960,540)
        capture, guard = Mock(), Mock()
        guard.estop_event.wait.side_effect = lambda _: setattr(guard, 'is_stopped', True)
        capture.locator.locate.return_value = SimpleNamespace(hwnd=4,pid=6,client_rect=rect)
        packet = SimpleNamespace(client_rect=rect, raw_size=(960,540), is_foreground=True,
                                 norm_bgr=np.ones((540,960,3),np.uint8), timestamp_monotonic=1.02)
        capture.capture.return_value = packet
        with tempfile.TemporaryDirectory() as tmp:
            for hz in (0, 20, 10.0, True):
                with self.assertRaises(ValueError):
                    record(Path(tmp)/'bad',capture,guard,'心愿洞窟',None,1,hz=hz)
            self.assertFalse((Path(tmp)/'bad').exists())
            refs = Path(tmp)/'missing.npz'
            for hz in (5, 10):
                guard.is_stopped = False
                out = Path(tmp)/str(hz)
                if hz == 10:
                    refs.write_bytes(b'corrupt')
                with (patch('tasks.pursuit_cave_forms.TEMPLATES', refs),
                      patch('tools.record_pursuit.time.monotonic', side_effect=[1, 1, 1, 1.05, 3])):
                    record(out, capture, guard, '心愿洞窟', None, 1, log=lambda _:None, hz=hz)
                self.assertAlmostEqual(guard.estop_event.wait.call_args.args[0], 1/hz-.05)
                self.assertFalse((out/'frames'/SIDECAR).exists())
                times = json.loads((out/'frames'/'timestamps.json').read_text(encoding='utf8'))
                self.assertAlmostEqual(times[0], .02)
            guard.is_stopped = False
            packet.timestamp_monotonic = .5
            with (patch('tools.record_pursuit.time.monotonic', return_value=1),
                  self.assertRaisesRegex(ValueError, '时间戳')):
                record(Path(tmp)/'stale',capture,guard,'蒂多尼村',None,1,log=lambda _:None)

    def test_dialog_rate_selection(self):
        from console.route_recording import RecordingDialog
        dialog = Mock()
        dialog.area.get.return_value = '心愿洞窟'
        dialog.region.current.return_value = 0
        dialog.seconds.get.return_value = '300'
        for i, rate in enumerate((5, 10)):
            dialog.rate.current.return_value = i
            self.assertTrue(RecordingDialog.validate(dialog))
            RecordingDialog.apply(dialog)
            self.assertEqual(dialog.result, ('心愿洞窟', None, 300, rate))
