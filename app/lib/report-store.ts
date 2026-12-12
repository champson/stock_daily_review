import {coverage, losesCoverage} from './report-coverage.mjs';

export class ReportConflict extends Error {}

type Manifest = {revision: string; coverage: ReturnType<typeof coverage>};
type Current = {revision: string; key: string; etag?: string; coverage?: Manifest['coverage']};
const metadata = {contentType: 'application/json; charset=utf-8'};
const revisionKey = (date: string, hash: string) => 'report-revisions/' + date + '/' + hash + '.json';
const headKey = (date: string) => 'reports/' + date + '/current.json';
const createOnly = () => new Headers({'If-None-Match': '*'});

export async function listReportKeys(bucket: R2Bucket, prefix = 'reports/'): Promise<string[]> {
  const keys: string[] = [];
  let cursor: string | undefined;
  do {
    const page = await bucket.list({prefix, limit: 1000, cursor});
    for (const {key} of page.objects) {
      if (/^reports\/\d{4}-\d{2}-\d{2}\/(current|\d+-[a-f0-9]+)\.json$/.test(key)) keys.push(key);
    }
    cursor = page.truncated ? page.cursor : undefined;
  } while (cursor);
  // A promoted pointer sorts before all legacy timestamps for that date.
  return keys.sort().reverse();
}

async function current(bucket: R2Bucket, key?: string): Promise<Current | null> {
  if (!key) return null;
  if (!key.endsWith('/current.json')) {
    return {key, revision: key.slice(key.lastIndexOf('-') + 1, -5)};
  }
  const pointer = await bucket.get(key);
  if (!pointer) throw new Error('日报版本记录丢失');
  const data = await pointer.json<Manifest>();
  if (!/^[a-f0-9]{64}$/.test(data.revision) || !data.coverage?.sets || !data.coverage?.sepa) {
    throw new Error('日报版本记录无效');
  }
  return {...data, key: revisionKey(key.split('/')[1], data.revision), etag: pointer.etag};
}

async function readBody(bucket: R2Bucket, version: Current) {
  const object = await bucket.get(version.key);
  if (!object) throw new Error('日报版本正文丢失');
  const report = await object.json<{date: string}>();
  if (report.date !== version.key.split('/')[1]) throw new Error('日报存储日期不符');
  return report;
}

export async function readStoredReport(bucket: R2Bucket, date?: string) {
  const keys = await listReportKeys(bucket);
  const dates = [...new Set(keys.map(k => k.split('/')[1]))];
  const version = await current(bucket, keys.find(k => !date || k.split('/')[1] === date));
  return {report: version ? await readBody(bucket, version) : null, dates, revision: version?.revision ?? 'none'};
}

async function stage(bucket: R2Bucket, date: string, value: unknown) {
  const bytes = new TextEncoder().encode(JSON.stringify(value));
  const digest = await crypto.subtle.digest('SHA-256', bytes);
  const hash = [...new Uint8Array(digest)].map(x => x.toString(16).padStart(2, '0')).join('');
  const key = revisionKey(date, hash);
  // A concurrent identical write may already have staged this immutable body.
  // R2 verifies the supplied SHA-256 against the bytes before storing them.
  await bucket.put(key, bytes, {onlyIf: createOnly(), httpMetadata: metadata, sha256: digest});
  const check = await bucket.head(key);
  if (!check || check.size !== bytes.length || check.checksums.toJSON().sha256 !== hash) {
    throw new Error('报告写入后校验失败');
  }
  return {key, hash};
}

// The caller validates the candidate before it reaches the store. The only
// visible change is a conditional pointer swap after body verification.
export async function writeStoredReport(bucket: R2Bucket, report: unknown, baseRevision?: string | null) {
  const {date, status} = report as {date: string; status: string};
  const keys = await listReportKeys(bucket, 'reports/' + date + '/');
  const previous = await current(bucket, keys[0]);
  if (previous ? previous.revision !== baseRevision : baseRevision != null && baseRevision !== 'none') {
    throw new ReportConflict('日报版本已变化，请重新读取并合并');
  }
  const next = coverage(report);
  if (previous && losesCoverage(previous.coverage ?? coverage(await readBody(bucket, previous)), next)) {
    throw new ReportConflict('同日有效数据减少，请合并后重试');
  }
  const {key, hash} = await stage(bucket, date, report);
  const onlyIf = previous?.etag ? {etagMatches: previous.etag} : createOnly();
  const pointer = JSON.stringify({revision: hash, coverage: next});
  if (!await bucket.put(headKey(date), pointer, {onlyIf, httpMetadata: metadata})) {
    throw new ReportConflict('其他任务已更新日报，请重新读取并合并');
  }
  return {date, status, key, sha256: hash, revision: hash};
}
