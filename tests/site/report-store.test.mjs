import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {stripTypeScriptTypes} from 'node:module';
import test from 'node:test';
import {Miniflare} from 'miniflare';
import {coverage, losesCoverage} from '../../app/lib/report-coverage.mjs';

const day = '2026-12-09', previous = '2026-12-04';
const fixture = {
  date: day, status: 'partial', generated_at: day + 'T18:00:00+08:00',
  sepa: {status: 'available', rows: [{category: 'A', symbol: 'sh600001'}]},
  sections: {
    stocks: {status: 'partial', rows: [{symbol: 'sh600001', previous_close: 10}]},
    indices: {status: 'available', rows: [{symbol: 'sh000001', history: [{date: previous, close: 12}]}]},
    etfs: {status: 'partial', rows: [{symbol: 'sh510300', nav_date: day, nav: 3}]},
  },
  market_data: {
    calendar_basis: {anchors: {week: previous}},
    period_prices: {stocks: {rows: [{symbol: 'sh600001', week: {date: previous}}]}},
    sector_board: {groups: [{key: 'CN', dates: [day], rows: [{status: 'available', secid: '1.000819'}]}]},
  },
};

test('same-day coverage protects symbols, available sections, NAVs, anchored returns, boards and SEPA', () => {
  const before = coverage(fixture);
  for (const mutate of [
    r => {r.sections.stocks.rows[0].symbol = 'sh600002'},
    r => {r.sections.indices.status = 'partial'},
    r => {r.sections.indices.rows[0].history[0].date = '2026-12-03'},
    r => {r.sections.etfs.rows[0].nav_date = previous},
    r => {delete r.market_data.period_prices.stocks.rows[0].week},
    r => {r.market_data.period_prices.stocks.rows[0].week.date = '2026-12-03'},
    r => {r.market_data.sector_board.groups[0].rows[0].status = 'unavailable'},
    r => {r.market_data.sector_board.groups[0].rows[0].secid = '1.000820'},
    r => {r.market_data.sector_board.groups[0].dates = [previous]},
    r => {delete r.sepa},
    r => {r.sepa.status = 'partial'},
    r => {r.sepa.rows = []},
  ]) {
    const next = structuredClone(fixture);
    mutate(next);
    assert.equal(losesCoverage(before, coverage(next)), true, String(mutate));
  }
  const next = structuredClone(fixture);
  next.sepa.rows[0].symbol = 'sh600002';
  assert.equal(losesCoverage(before, coverage(next)), false);
  next.sepa.status = 'partial';
  const partial = coverage(next);
  next.sepa.rows[0].category = 'unavailable';
  assert.equal(losesCoverage(partial, coverage(next)), true);
});

// Run the unmodified store against an isolated, non-persistent workerd R2
// binding. A Map fake would not exercise the actual ETag and digest options.
test('legacy reports remain readable and only the winning verified R2 revision is visible', async t => {
  const source = name => readFileSync(new URL('../../app/lib/' + name, import.meta.url), 'utf8');
  const worker = `
    import {readStoredReport, writeStoredReport, ReportConflict} from './report-store.ts';
    export default {async fetch(request, {TEST: bucket}) {
      const {op, key, report, base, date} = await request.json();
      if (op === 'seed') return Response.json(Boolean(await bucket.put(key, JSON.stringify(report))));
      if (op === 'read') return Response.json(await readStoredReport(bucket, date));
      try {return Response.json(await writeStoredReport(bucket, report, base))}
      catch (e) {if (e instanceof ReportConflict) return Response.json('conflict'); throw e}
    }};
  `;
  const mf = new Miniflare({cf: false, host: '127.0.0.1', port: 0, r2Buckets: ['TEST'], modules: [
    {type: 'ESModule', path: 'test-worker.mjs', contents: worker},
    {type: 'ESModule', path: 'report-store.ts', contents: stripTypeScriptTypes(source('report-store.ts'))},
    {type: 'ESModule', path: 'report-coverage.mjs', contents: source('report-coverage.mjs')},
  ]});
  t.after(() => mf.dispose());
  const run = async body => (await mf.dispatchFetch('http://localhost/', {
    method: 'POST', body: JSON.stringify(body),
  })).json();
  await run({op: 'seed', key: 'report-revisions/' + day + '/unpublished.json', report: fixture});
  assert.deepEqual(await run({op: 'read'}), {report: null, dates: [], revision: 'none'});
  const legacy = 'd'.repeat(64);
  await run({op: 'seed', key: 'reports/' + previous + '/1-' + legacy + '.json', report: {date: previous}});
  await run({op: 'seed', key: 'reports/' + day + '/2-' + legacy + '.json', report: fixture});
  assert.deepEqual(await run({op: 'read'}), {report: fixture, dates: [day, previous], revision: legacy});
  for (const base of [null, 'none', 'stale']) assert.equal(await run({report: fixture, base}), 'conflict');
  assert.equal(await run({report: {...fixture, sepa: null}, base: legacy}), 'conflict');
  const amended = {...fixture, generated_at: day + 'T17:59:00+08:00', extra: 'fill'};
  const saved = await run({report: amended, base: legacy});
  assert.match(saved.revision, /^[a-f\d]{64}$/);
  assert.deepEqual(await run({report: amended, base: saved.revision}), saved);
  assert.equal(await run({report: fixture, base: legacy}), 'conflict');
  assert.equal(await run({report: {...fixture, sepa: null}, base: saved.revision}), 'conflict');
  const attempts = await Promise.all(['a', 'b'].map(extra => run({report: {...amended, extra}, base: saved.revision})));
  assert.equal(attempts.filter(r => r === 'conflict').length, 1);
  const winner = attempts.findIndex(r => r !== 'conflict');
  const result = await run({op: 'read', date: day});
  assert.equal(result.revision, attempts[winner].revision);
  assert.deepEqual(result.report, {...amended, extra: ['a', 'b'][winner]});
  assert.deepEqual(result.dates, [day, previous]);
  assert.deepEqual((await run({op: 'read', date: previous})).report, {date: previous});
  const fresh = {...fixture, date: '2026-12-10'};
  const created = await run({report: fresh, base: 'none'});
  assert.equal((await run({op: 'read'})).revision, created.revision);
});
