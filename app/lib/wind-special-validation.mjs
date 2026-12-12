import config from '../../config/wind.json' with {type:'json'};
export function validateWindSpecialIndex(row, reportDate, calendar) {
    const identity=config.microcap,p=row.provenance;
    if(row.matrix_key!==identity.matrix_key && row.provider!=='wind')return;
    const expected=calendar?.date===reportDate && calendar.bias25_dates?.length===25 ? calendar.bias25_dates[23] : null;
    const previous=expected ? row.history.find(h=>h.date===expected)?.close??null : null;
    if(row.provider!=='wind' || row.matrix_key!==identity.matrix_key || row.symbol!==identity.wind_code || row.name!==identity.profile_name
        || row.price_type!=='total_return' || row.currency!=='CNY' || row.unit!=='点'
        || row.price_basis!==identity.price_basis || row.identity_url!==identity.identity_url
        || row.previous_close_date!==expected || row.previous_close!==previous
        || !p || p.provider!=='wind' || p.wind_code!==row.symbol || p.source_name!==row.name
        || p.source_url!=='https://www.wind.com.cn/' || p.tool_name!=='get_index_kline'
        || p.transport!=='connected_mcp' || p.currency!=='CNY' || p.price_type!=='total_return' || p.unit!=='点'
        || p.data_date!==reportDate || p.history_start!==row.history[0]?.date
        || !Number.isFinite(Date.parse(p.fetched_at))
        || !/^[a-f0-9]{64}$/.test(p.capture_sha256) || !/^[a-f0-9]{64}$/.test(p.profile_sha256))
        throw new Error('Wind特色指数身份、全收益口径或前收盘基准无效');
}
