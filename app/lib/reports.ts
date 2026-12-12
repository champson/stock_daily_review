import { env } from 'cloudflare:workers';
import { validateReport } from './report-validation';
import { listReportKeys, readStoredReport, writeStoredReport } from './report-store';
export { ReportConflict } from './report-store';
export { kinds, validDate, validateReport } from './report-validation';
export function bucket(): R2Bucket {
  const value = (env as unknown as {BUCKET?: R2Bucket}).BUCKET;
  if (!value) throw new Error('报告存储尚未绑定');
  return value;
}
export async function listKeys(): Promise<string[]> {
  return listReportKeys(bucket());
}
export async function readReport(date?: string) {
  return readStoredReport(bucket(), date);
}
export async function writeReport(report: unknown, baseRevision?: string | null) {
  validateReport(report);
  return writeStoredReport(bucket(), report, baseRevision);
}
