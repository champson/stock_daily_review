import json
import tempfile
import unittest
import contextlib
import io
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path

from review.wind import apply, plan, read_nav, read_index, main, WindError, NAV_FIELDS, NAV_HEADER
from review.sector_board import hk_calendar

DAY = '2026-11-30'
CODE = '987024.CNI'
IDENTITY = {'wind_code': CODE, 'profile_name': '国证港股通消费主题指数'}


def save(root, file, tool, args, data, error=False):
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    (root / file).write_text(json.dumps({'tool_name': tool, 'arguments': args,
        'captured_at': '2026-11-30T15:00:00+08:00',
        'result': {'isError': error, 'content': [{'type': 'text', 'text': text}]}}, ensure_ascii=False))


def nav(root, stamp=DAY, currency='人民币元', value='2', code='510050.SH', error=False):
    table = '| ' + ' | '.join(NAV_HEADER) + ' |\n|' + '|'.join(['---']*7) + '|\n'
    table += f'| 1 | {code} | ETF测试 | {stamp} | {value} | {currency} | 公布单位净值基金 |'
    save(root, 'etf-nav.json', 'fund_get_nav', {'windCodes': ['510050.SH'], 'asOfDate': DAY, 'includeFields': NAV_FIELDS}, table, error)


def index(root):
    start, end = date(2025, 6, 1), date.fromisoformat(DAY)
    days = [(start+timedelta(days=i)).isoformat() for i in range((end-start).days+1)]
    sessions = [d for d in days if hk_calendar(d)['open']]
    group = {'key': 'HK', 'dates': sessions[-10:][::-1], 'previous_date': sessions[-2], 'history_dates': sessions,
             'rows': [], 'sample_size': 0, 'configured_count': 1, 'status': 'unavailable', 'observations': []}
    row = {'secid': '0.987024', 'code': '987024', 'currency': 'HKD', 'status': 'unavailable', 'date': DAY,
           'history': [], 'values': [], 'close': None, 'change_pct': None, 'provenance': None, 'reason': 'primary missing'}
    group['rows'] = [row]
    save(root, f'profile-{CODE}.json', 'securities_get_profile', {'windCode': CODE},
         {'windCode': CODE, 'items': [{'name': '指数名称', 'value': IDENTITY['profile_name']},
                                     {'name': '收益处理方式', 'value': '价格指数'}, {'name': '缺失字段'}]})
    rows = [[d+'T00:00:00.000+08:00', str(100+i/10)] for i,d in enumerate(sessions)]
    rows[20][0] = rows[20][0].replace('+08:00', '+00:00')
    save(root, f'history-{CODE}.json', 'get_index_kline',
         {'windcode': CODE, 'begin_date': start.isoformat(), 'end_date': DAY, 'period': '10', 'count': 0},
         {'data': {'columns': [{'name': 'TIME'}, {'name': 'MATCH'}], 'rows': rows, 'unit': {'TURNOVER 单位：': '港币'}}, 'error': None})
    return row, group


class WindTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_nav_actual_date_currency_and_positive_unit_nav(self):
        nav(self.root)
        values, errors = read_nav(self.root/'etf-nav.json', DAY)
        self.assertEqual(values['510050.SH']['nav'], 2)
        self.assertEqual(values['510050.SH']['nav_unit'], '元/份')
        self.assertFalse(errors)
        for kwargs in [{'stamp': '2026-11-27'}, {'currency': '美元'}, {'value': '0'}, {'value': 'NaN'}]:
            nav(self.root, **kwargs)
            values, errors = read_nav(self.root/'etf-nav.json', DAY)
            self.assertEqual(values, {})
            self.assertTrue(errors)
        for kwargs in [{'code': '510300.SH'}, {'error': True}]:
            nav(self.root, **kwargs)
            with self.assertRaises(WindError):
                read_nav(self.root/'etf-nav.json', DAY)

    def test_cli_without_any_capture_keeps_report_and_records_failure(self):
        report = {'date': DAY, 'source': 'a-stock-data', 'provenance': [],
                  'sections': {'etfs': {'rows': [{'symbol': 'sh510050', 'date': DAY, 'close': 2.1}], 'observations': []}},
                  'sepa': {'date': DAY, 'status': 'available'}}
        source = self.root/'report.json'
        source.write_text(json.dumps(report))
        captures = self.root/'not-created-by-tool'
        with contextlib.redirect_stdout(io.StringIO()):
            main(['apply', '--report', str(source), '--captures', str(captures), '--output', str(source)])
        self.assertEqual(json.loads(source.read_text()), report)
        self.assertEqual(json.loads((captures/'diagnostics.json').read_text())['issues'][0]['reason'], 'FileNotFoundError')

    def mutate(self, filename, change):
        path = self.root/filename
        capture = json.loads(path.read_text())
        payload = json.loads(capture['result']['content'][0]['text'])
        change(payload)
        capture['result']['content'][0]['text'] = json.dumps(payload)
        path.write_text(json.dumps(capture))

    def test_hk_identity_currency_stale_tail_and_recent_gaps_rejected(self):
        for mutation in [lambda p: p['data']['rows'].pop(),
                         lambda p: p['data']['rows'].pop(-100),
                         lambda p: p['data']['rows'].insert(4, p['data']['rows'][4]),
                         lambda p: p['data']['unit'].update({'TURNOVER 单位：': '人民币'})]:
            row, group = index(self.root)
            self.mutate(f'history-{CODE}.json', mutation)
            with self.assertRaises(WindError):
                read_index(self.root, IDENTITY, row, group)
        row, group = index(self.root)
        self.mutate(f'profile-{CODE}.json', lambda p: p['items'][1].update(value='全收益指数'))
        with self.assertRaises(WindError):
            read_index(self.root, IDENTITY, row, group)

    def test_continuous_suffix_and_independent_calendar_required(self):
        row, group = index(self.root)
        self.mutate(f'history-{CODE}.json', lambda p: p['data']['rows'].pop(10))
        result = read_index(self.root, IDENTITY, row, group)
        self.assertEqual(len(result['history']), len(group['history_dates'])-11)
        self.assertEqual(len(result['values']), 10)
        self.assertEqual(result['history'][-1]['date'], DAY)
        group['history_dates'].pop(20)
        with self.assertRaises(WindError):
            read_index(self.root, IDENTITY, row, group)

    def test_supplements_are_idempotent_preserve_primary_and_sepa(self):
        nav(self.root)
        row, group = index(self.root)
        report = {'date': DAY, 'source': 'a-stock-data', 'provenance': [], 'generated_at': 'old',
                  'sections': {'etfs': {'rows': [{'symbol': 'sh510050', 'date': DAY, 'close': 2.1}], 'observations': []}},
                  'market_data': {'sector_board': {'groups': [group]}}, 'sepa': {'date': DAY, 'status': 'available'}}
        before = deepcopy(report)
        self.assertEqual(len(plan(report)), 3)
        result, summary = apply(report, self.root)
        self.assertEqual(report, before)
        self.assertEqual(summary['etf_nav_filled'], 1)
        self.assertEqual(summary['hk_indices_filled'], 1)
        self.assertEqual(result['sepa'], before['sepa'])
        self.assertEqual(result['sections']['etfs']['rows'][0]['premium_pct'], 5)
        self.assertEqual(result['market_data']['sector_board']['status'], 'available')
        self.assertEqual(apply(result, self.root)[0], result)
        self.assertEqual(plan(result), [])
        nav(self.root, value='99')
        self.assertEqual(apply(result, self.root)[0], result)
        # Failed Wind must not erase primary observations or touch another module.
        nav(self.root, error=True)
        failed, summary = apply(before, self.root)
        self.assertNotIn('nav', failed['sections']['etfs']['rows'][0])
        self.assertEqual(failed['sepa'], before['sepa'])
        self.assertTrue(summary['issues'])
        self.assertNotIn('content', json.dumps(failed))


if __name__ == '__main__':
    unittest.main()
