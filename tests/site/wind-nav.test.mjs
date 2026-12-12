import test from 'node:test';
import assert from 'node:assert/strict';
import {validateWindNav} from '../../app/lib/wind-nav-validation.mjs';
test('Wind unit NAV must be same-date CNY and agree with the displayed premium',()=>{
 const row={symbol:'sh510050',date:'2026-11-30',close:2.1,nav:2,nav_date:'2026-11-30',nav_currency:'CNY',nav_unit:'元/份',nav_basis:'公布单位净值（非累计净值、非复权净值、非IOPV）',premium_pct:5,nav_provenance:{provider:'wind',wind_code:'510050.SH',data_date:'2026-11-30',source_url:'https://www.wind.com.cn/',tool_name:'fund_get_nav',transport:'connected_mcp',source_name:'ETF测试',fetched_at:'2026-11-30T10:00:00Z',capture_sha256:'a'.repeat(64)}};
 validateWindNav(row,row.date);
 for(const patch of [{nav_date:'2026-11-27'},{nav_currency:'USD'},{nav:0},{nav_basis:'IOPV'},{premium_pct:6},{symbol:'sz159919'}])assert.throws(()=>validateWindNav({...row,...patch},row.date),/Wind/);
 assert.throws(()=>validateWindNav({...row,nav_provenance:{...row.nav_provenance,capture_sha256:''}},row.date),/Wind/);
 assert.throws(()=>validateWindNav({...row,nav_provenance:{...row.nav_provenance,source_name:'   '}},row.date),/Wind/);
 validateWindNav({symbol:'sh510050'},row.date);
});
