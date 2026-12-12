import limits from '../../config/report-limits.json' with {type:'json'};

export class ReportTooLarge extends Error {}

// Bound actual bytes, including chunked requests. Decode only after the caller
// has authenticated the writer, and never parse a truncated prefix.
export async function parseReportBody(request: Request) {
  const max = limits.max_request_bytes;
  if (Number(request.headers.get('content-length')) > max) throw new ReportTooLarge();
  if (!request.body) throw new Error('缺少报告正文');
  let bytes = 0;
  const decoder = new TextDecoder('utf-8', {fatal: true});
  const reader = request.body.getReader();
  const parts: string[] = [];
  for (;;) {
    const {done, value} = await reader.read();
    if (done) break;
    bytes += value.byteLength;
    if (bytes > max) {
      await reader.cancel();
      throw new ReportTooLarge();
    }
    parts.push(decoder.decode(value, {stream:true}));
  }
  parts.push(decoder.decode());
  return JSON.parse(parts.join(''));
}
