export function validateWindNav(row, reportDate) {
    const p=row.nav_provenance;
    if(p?.provider!=='wind')return;
    const code=/^(sh|sz)(\d{6})$/.exec(row.symbol||'');
    const expected=code ? code[2]+'.'+code[1].toUpperCase() : null;
    if(!expected || p.wind_code!==expected || p.data_date!==reportDate || row.nav_date!==reportDate
        || row.date!==reportDate || row.nav_currency!=='CNY' || row.nav_unit!=='元/份'
        || row.nav_basis!=='公布单位净值（非累计净值、非复权净值、非IOPV）'
        || typeof row.nav!=='number' || !Number.isFinite(row.nav) || row.nav<=0
        || p.source_url!=='https://www.wind.com.cn/' || p.tool_name!=='fund_get_nav' || p.transport!=='connected_mcp'
        || typeof p.source_name!=='string' || !p.source_name.trim() || !Number.isFinite(Date.parse(p.fetched_at))
        || !/^[a-f0-9]{64}$/.test(p.capture_sha256)
        || typeof row.premium_pct!=='number' || !Number.isFinite(row.premium_pct)
        || Math.abs(row.premium_pct-(row.close/row.nav-1)*100)>.000050001)
        throw new Error('Wind净值日期、币种、口径或折溢价无效');
}
