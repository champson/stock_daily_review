import json
import tempfile
import unittest
import contextlib
import io
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path

from review.wind import apply, plan, read_nav, read_index, read_microcap, main, WindError, NAV_FIELDS, NAV_HEADER, CONFIG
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

    def micro_fixture(self):
        # Synthetic prices and calendar fixture, never a production capture.
        _, group = index(self.root)
        identity = json.loads(CONFIG.read_text())['microcap']
        code = identity['wind_code']
        save(self.root, f'profile-{code}.json', 'securities_get_profile', {'windCode': code},
             {'windCode': code, 'items': [{'name': '指数名称', 'value': identity['profile_name']},
              {'name': '收益处理方式', 'value': '全收益指数'}, {'name': '加权方式', 'value': '等权重'},
              {'name': '发布机构', 'value': '万得信息技术股份有限公司'}]})
        old = json.loads((self.root/f'history-{CODE}.json').read_text())
        data = json.loads(old['result']['content'][0]['text'])
        data['data']['unit'] = {'TURNOVER 单位：': '元'}
        args = dict(old['arguments'], windcode=code)
        save(self.root, f'history-{code}.json', 'get_index_kline', args, data)
        report = {'date': DAY, 'source': 'a-stock-data', 'provenance': [],
            'sections': {'etfs': {'rows': [], 'observations': []}}, 'sepa': {'date': DAY, 'status': 'available'},
            'market_data': {'calendar_basis': {'date': DAY, 'bias25_dates': group['history_dates'][-25:]},
                'special_indices': {'date': DAY, 'status': 'unavailable', 'sample_size': 0,
                                    'rows': [], 'observations': [], 'provenance': [], 'errors': []}}}
        return identity, report

    def test_microcap_uses_daily_equal_weight_total_return_and_is_idempotent(self):
        identity, report = self.micro_fixture()
        before = deepcopy(report)
        requests = plan(report)
        self.assertEqual([r['tool_name'] for r in requests], ['securities_get_profile', 'get_index_kline'])
        self.assertEqual(requests[1]['arguments']['windcode'], '8841431.WI')
        result, summary = apply(report, self.root)
        row = result['market_data']['special_indices']['rows'][0]
        self.assertEqual(row['name'], identity['profile_name'])
        self.assertEqual(row['price_type'], 'total_return')
        self.assertEqual(row['previous_close'], row['history'][-2]['close'])
        self.assertEqual(summary['special_indices_filled'], 1)
        self.assertEqual(report, before)
        self.assertEqual(result['sepa'], before['sepa'])
        self.assertEqual(plan(result), [])
        self.assertEqual(apply(result, self.root)[0], result)

    def test_microcap_january_request_also_covers_full_bias25_window(self):
        _, report = self.micro_fixture()
        report['date'] = '2027-01-05'
        report['market_data']['calendar_basis']['bias25_dates'] = ['2026-11-26', '2027-01-05']
        self.assertEqual(plan(report)[1]['arguments']['begin_date'], '2026-11-26')

    def test_microcap_rejects_other_index_price_version_and_stale_tail(self):
        for mutation in [lambda p: p.update(windCode='868008.WI'),
                         lambda p: p['items'][1].update(value='价格指数')]:
            identity, report = self.micro_fixture()
            self.mutate('profile-8841431.WI.json', mutation)
            with self.assertRaises(WindError):
                read_microcap(self.root, identity, report)
            result, summary = apply(report, self.root)
            self.assertEqual(result['market_data']['special_indices']['rows'], [])
            self.assertEqual(result['sepa'], report['sepa'])
            self.assertTrue(summary['issues'])
        identity, report = self.micro_fixture()
        self.mutate('history-8841431.WI.json', lambda p: p['data']['rows'].pop())
        with self.assertRaises(WindError):
            read_microcap(self.root, identity, report)

    def test_microcap_missing_exact_previous_session_is_not_replaced_by_nearby_day(self):
        identity, report = self.micro_fixture()
        self.mutate('history-8841431.WI.json', lambda p: p['data']['rows'].pop(-2))
        row = read_microcap(self.root, identity, report)
        self.assertIsNone(row['previous_close'])
        self.assertEqual(row['previous_close_date'], report['market_data']['calendar_basis']['bias25_dates'][-2])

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
