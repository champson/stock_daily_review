import test from 'node:test';
import assert from 'node:assert/strict';
import {parseReportBody, ReportTooLarge} from '../../app/lib/report-body.ts';
import limits from '../../config/report-limits.json' with {type: 'json'};

const request = body => new Request('https://example.org/', {method: 'POST', body});
test('combined reports over eight million characters pass the byte limit', async () => {
  const data = await parseReportBody(request(JSON.stringify({bars:'a'.repeat(8_100_000)})));
  assert.equal(data.bars.length, 8_100_000);
});
test('reject oversized bodies with or without a Content-Length header', async () => {
  const declared = request('{}');
  declared.headers.set('content-length', String(limits.max_request_bytes + 1));
  await assert.rejects(parseReportBody(declared), ReportTooLarge);
  const large = request(JSON.stringify('股'.repeat(Math.ceil(limits.max_request_bytes/3))));
  await assert.rejects(parseReportBody(large), ReportTooLarge);
});
