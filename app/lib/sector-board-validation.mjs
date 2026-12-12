import windConfig from '../../config/wind.json' with {type: 'json'};
const method = 'ln-close-minus-ema20-ln-close-v1';
function day(v) { return typeof v === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(v) && Number.isFinite(Date.parse(v)) && new Date(v).toISOString().slice(0, 10) === v; }
function text(v) { return typeof v === 'string' && v.length > 0; }
function positive(v) { return typeof v === 'number' && Number.isFinite(v) && v > 0; }
function near(a, b) { return typeof a === 'number' && Number.isFinite(a) && Math.abs(a - b) < 1e-7; }
function fail() { throw new Error('板块EMA观察格式、日期或计算值无效'); }
function validProvenance(r, group) {
    const p=r.provenance;
    if(!p || !text(p.source_name) || !Number.isFinite(Date.parse(p.fetched_at)))return false;
    if(p.provider==='wind') {
        const identity=windConfig.indices[r.secid];
        return identity && group.key===identity.group && p.wind_code===identity.wind_code && r.code===p.wind_code.split('.')[0]
            && p.source_name===identity.profile_name && p.source_url==='https://www.wind.com.cn/'
            && p.tool_name==='get_index_kline' && p.transport==='connected_mcp'
            && p.currency===r.currency && p.price_type==='price_index' && p.unit==='点'
            && p.data_date===r.date && p.history_start===r.history[0]?.date
            && /^[a-f0-9]{64}$/.test(p.capture_sha256) && /^[a-f0-9]{64}$/.test(p.profile_sha256);
    }
    const origin={eastmoney:'https://push2his.eastmoney.com/',csindex:'https://www.csindex.com.cn/',cnindex:'https://hq.cnindex.com.cn/'}[p.provider];
    return Boolean(origin && p.source_url?.startsWith(origin));
}
export function validateSectorBoard(board, reportDate) {
    if (!board || ![1,2].includes(board.version) || board.date !== reportDate || board.method !== method || board.period !== 20 || board.minimum_history !== 250 || board.formula_url !== 'https://xueqiu.com/3559889031/354857867' || !['available', 'partial', 'unavailable'].includes(board.status) || !Array.isArray(board.groups) || board.groups.length > 2 || !Array.isArray(board.observations) || !Array.isArray(board.provenance))
        fail();
    const groups = new Set(), securities = new Set();
    let valid = 0;
    for (const g of board.groups) {
        if (!g || !['CN', 'HK'].includes(g.key) || groups.has(g.key) || !text(g.name) || !Array.isArray(g.dates) || ![0, 10].includes(g.dates.length) || !Array.isArray(g.rows) || g.rows.length > 100 || g.configured_count !== g.rows.length || !Number.isInteger(g.sample_size) || !Array.isArray(g.observations))
            fail();
        groups.add(g.key);
        if (g.dates.some((d, i) => !day(d) || d > reportDate || (i > 0 && d >= g.dates[i - 1])) || g.previous_date !== (g.dates[1] || null))
            fail();
        if (g.dates.length && Date.parse(reportDate) - Date.parse(g.dates[0]) > 20 * 86400000)
            fail();
        // Version 1 mainland archives have no calendar proof. New rows must match
        // a complete trading-session suffix, including the entire EMA warmup.
        const sessions = g.history_dates === undefined ? [] : g.history_dates;
        if (!Array.isArray(sessions) || sessions.some((d,i)=>!day(d)||d>reportDate||(i>0&&d<=sessions[i-1]))) fail();
        if (sessions.length && (g.dates.length !== 10 || g.dates.some((d,i)=>d!==sessions[sessions.length-1-i]))) fail();
        if (board.version===2 && g.key==='CN' && g.dates.length && g.dates[0]!==reportDate) fail();
        let count = 0;
        for (const r of g.rows) {
            if (!r || !['name', 'official_name', 'code', 'issuer', 'currency', 'identity_url', 'secid', 'price_basis'].every(k => text(r[k])) || !['CNY', 'HKD'].includes(r.currency) || r.currency !== (g.key === 'CN' ? 'CNY' : 'HKD') || !r.identity_url.startsWith('https://') || securities.has(r.secid) || r.date !== (g.dates[0] || null) || !Array.isArray(r.history) || !Array.isArray(r.values) || typeof r.supplemental !== 'boolean')
                fail();
            securities.add(r.secid);
            if (r.status === 'unavailable') {
                if (!text(r.reason) || r.close !== null || r.change_pct !== null || r.history.length || r.values.length || r.provenance !== null)
                    fail();
                continue;
            }
            if (r.status !== 'available' || g.dates.length !== 10 || r.reason !== null || r.history.length < 259 || r.history.length > 640 || !positive(r.close) || !validProvenance(r,g))
                fail();
            let previous = '', ema;
            const values = new Map(), prices = new Map();
            for (let i = 0; i < r.history.length; i++) {
                const h = r.history[i];
                if (!h || !day(h.date) || h.date <= previous || h.date > r.date || !positive(h.close))
                    fail();
                previous = h.date;
                const log = Math.log(h.close);
                ema = ema === undefined ? log : 2 / 21 * log + 19 / 21 * ema;
                prices.set(h.date, h.close);
                if (i >= 249)
                    values.set(h.date, 100 * (log - ema));
            }
            if(board.version===2 || g.key==='HK' || sessions.length || r.provenance.provider==='wind') {
                const expected=sessions.filter(d=>d>=r.history[0].date);
                if(expected.length!==r.history.length||r.history.some((h,i)=>h.date!==expected[i]))fail();
            }
            if (previous !== r.date || !near(r.close, prices.get(r.date)) || !prices.has(g.previous_date) || !near(r.change_pct, (r.close / prices.get(g.previous_date) - 1) * 100) || r.values.length !== 10)
                fail();
            for (let i = 0; i < 10; i++) {
                const p = r.values[i];
                if (!p || p.date !== g.dates[i] || !values.has(p.date) || !near(p.value, values.get(p.date)))
                    fail();
            }
            count++;
        }
        const status = count === 0 ? 'unavailable' : count === g.rows.length ? 'available' : 'partial';
        if (g.sample_size !== count || g.status !== status)
            fail();
        valid += count;
    }
    const expected = valid === 0 ? 'unavailable' : board.groups.every((g) => g.status === 'available') ? 'available' : 'partial';
    if (board.status !== expected)
        fail();
}
