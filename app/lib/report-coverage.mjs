// Keep the coverage manifest separate from prices and source diagnostics.
// Comparing counts alone misses an equal-size swap of securities or dates.
export function coverage(report) {
  const sets = Object.create(null);
  const add = (key, id) => (sets[key] ??= []).push(id);
  const market = report.market_data || {}, calendar = market.calendar_basis;
  const periods = ['year', 'month', 'week'];
  for (const period of periods) {
    const day = calendar?.anchors?.[period];
    if (day) add('calendar.' + period, day);
  }
  const window = calendar?.bias25_dates || [];
  if (window.length) add('calendar.bias25', window.join(','));

  const sections = {...report.sections, convertibles: market.convertibles,
    sector_indices: market.sector_indices, special_indices: market.special_indices};
  for (const [kind, section] of Object.entries(sections)) {
    if (!section?.rows?.length) continue;
    if (section.status === 'available') add('available', kind);
    if (section.status !== 'unavailable') add('usable', kind);
    for (const row of section.rows) {
      const id = kind === 'special_indices' ? row.matrix_key : row.symbol;
      add(kind, id);
      if (row.previous_close > 0) add(kind + '.previous_close', id);
      if (kind === 'etfs' && row.nav > 0 && row.nav_date === report.date) add('etfs.nav', id);
      if (kind === 'convertibles' && row.underlying_symbol) add('convertibles.underlying', id);
      if (kind === 'indices' || kind === 'special_indices') {
        if (Number.isFinite(row.amount)) add(kind + '.amount', id);
        const dates = new Set((row.history || []).filter(h => h.close > 0).map(h => h.date));
        for (const period of periods) {
          if (dates.has(calendar?.anchors?.[period])) add(kind + '.' + period, id);
        }
        if (window.length === 25 && window.every(d => dates.has(d))) add(kind + '.bias25', id);
        if (dates.size) add(kind + '.history', id);
      }
    }
  }
  for (const kind of ['stocks', 'convertibles']) {
    for (const row of market.period_prices?.[kind]?.rows || []) {
      for (const period of periods) {
        if (row[period]) add(kind + '.' + period + '.' + row[period].date, row.symbol);
      }
    }
  }
  for (const group of market.sector_board?.groups || []) {
    for (const row of group.rows) {
      if (row.status === 'available') add('board.' + group.key + '.' + group.dates.join(','), row.secid);
    }
  }
  // A complete replacement snapshot can have different constituents. Never
  // construct a candidate list by joining two observations of the same day.
  const sepa = report.sepa;
  return {sets, sepa: {
    status: sepa?.status || 'unavailable',
    count: sepa?.rows?.length || 0,
    usable: sepa?.rows?.filter(r => r.category !== 'unavailable' && r.category !== 'insufficient').length || 0,
  }};
}

export function losesCoverage(before, after) {
  if ((before.sepa.status === 'available' && after.sepa.status !== 'available') ||
      (before.sepa.status === 'partial' && after.sepa.status === 'unavailable') ||
      (before.sepa.count > 0 && !after.sepa.count) ||
      (after.sepa.status === 'partial' && after.sepa.usable < before.sepa.usable)) return true;
  for (const [key, values] of Object.entries(before.sets)) {
    const current = new Set(after.sets[key]);
    if (values.some(id => !current.has(id))) return true;
  }
  return false;
}
