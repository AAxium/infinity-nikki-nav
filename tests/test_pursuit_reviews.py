"""离线复核表的来源、编号、计数与字段白名单。"""
import csv
import json
from pathlib import Path
import tempfile
import unittest

from tasks.pursuit_reviews import review_rows
from tools.import_pursuit_reviews import FIELDS, collect, render


class PursuitReviewsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.replay = dict(hz=5, url='https://www.bilibili.com/video/BV1mBDYBAELq/?p=6',
                           tracks=[[50, 0, 0, 1, 1], [53, 0, 0, 3, 3]],
                           groups=[dict(last=3, observed=13, scene='新组名')])
        self.cues = dict(part=6, events=[['rise',10,10.2],['jump',10.2,10.6]])
        self.source = [['BV1mBDYBAELq_p6.mp4','落石谷',str(n),kind,str(a),str(b),
                        track,'3','原组名']+['']*7
                       for n, ((kind,a,b),track) in enumerate(zip(self.cues['events'],('1','')), 1)]
        self.rows = [r[:9]+['0',str(j),'地标','不导出说明','时间码',verdict,'<private>']
                     for j,(r, verdict) in enumerate(zip(self.source,('可见','相悖')), 1)]
        self.write('templates/p06.csv', self.source)
        self.write('p06-001-001/review.csv', self.rows[:1])
        self.write('p06-002-002/review.csv', self.rows[1:])

    def write(self, name, rows):
        path = self.root/name
        path.parent.mkdir(exist_ok=True)
        with path.open('w', encoding='utf-8-sig', newline='') as file:
            csv.writer(file).writerows([FIELDS, *rows])

    def collect(self):
        return collect(self.root, '落石谷', self.replay, self.cues)

    def test_split_batches_preserve_raw_ids_and_exclude_prose(self):
        table = self.collect()
        data = render({'落石谷':table})
        self.assertEqual(json.loads(data)['落石谷'], table)
        for absent in ('<private>', '不导出说明', '原组名', 'mp4'):
            self.assertNotIn(absent, data)
        self.assertEqual(table['rows'], [[1,'rise',10,10.2,'可见',0,1], [2,'jump',10.2,10.6,'相悖',0,2]])
        info = review_rows('落石谷', self.replay, self.cues, table)
        self.assertEqual([r['track'] for r in info], [1,None])
        self.assertFalse(any(r['insert'] for r in info))

    def test_source_identity_must_match_both_template_and_current_video(self):
        for field in range(9):
            with self.subTest(field=field), self.assertRaises(ValueError):
                row = self.rows[0].copy()
                row[field] = 'unexpected'
                self.write('p06-001-001/review.csv', [row])
                self.collect()
        for field, value in [(0,'other.mp4'),(1,'心愿洞窟'),(2,'2'),(3,'jump'),(4,'9.9'),
                             (5,'NaN'),(6,''),(7,'9')]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                row = self.rows[0].copy()
                row[field] = value
                self.write('p06-001-001/review.csv', [row])
                self.write('templates/p06.csv', [row, self.source[1]])
                self.collect()

    def test_reject_duplicate_or_missing_batches_and_unreviewed_rows(self):
        for index, value in [(9,'-1'),(10,'4'),(10,'1.5'),(11,' '),(12,''),(13,''),(14,'待核')]:
            with self.subTest(index=index), self.assertRaises(ValueError):
                row = self.rows[0].copy()
                row[index] = value
                self.write('p06-001-001/review.csv', [row])
                self.collect()
        self.write('p06-001-001/review.csv',self.rows[:1])
        self.write('p06-001-002/review.csv',self.rows)
        with self.assertRaisesRegex(ValueError,'重复'):
            self.collect()
        (self.root/'p06-001-002/review.csv').unlink()
        (self.root/'p06-002-002/review.csv').unlink()
        with self.assertRaisesRegex(ValueError,'事件数'):
            self.collect()

    def test_stale_or_malformed_bundled_data_never_moves_to_another_event(self):
        for i, v in [(0,True),(0,2),(1,'glide'),(2,10.1),(3,10.5),(4,'<script>'),
                     (5,False),(5,2),(6,4),(6,1.0),(6,'1')]:
            with self.subTest(i=i,v=v), self.assertRaises(ValueError):
                table = self.collect()
                table['rows'][0][i] = v
                review_rows('落石谷', self.replay, self.cues, table)
        for key, value in [('part',7),('rows',[]),('rows',None)]:
            with self.subTest(field=key), self.assertRaises(ValueError):
                review_rows('落石谷',self.replay,self.cues,self.collect() | {key:value})
        table = self.collect()
        table['rows'][1][-1] = 0
        with self.assertRaisesRegex(ValueError,'倒退'):
            review_rows('落石谷',self.replay,self.cues,table)
