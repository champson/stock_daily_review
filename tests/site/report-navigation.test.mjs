import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {setImmediate} from 'node:timers/promises';
import test from 'node:test';
import {runInNewContext} from 'node:vm';
import {reportNavigationScript} from '../../app/report-navigation.ts';
import {sectorBoardScript} from '../../app/sector-board-ui.ts';

const dates = ['2026-12-09','2026-12-10','2026-12-11'];

function response(date, sepa, extra = {}) {
  const report = sepa ? {
    date, status:'available', candidate_source:{data_date:date, fetched_at:date}, candidate_count:1,
    rows:[{symbol:'sz002100', name:'样本', bars:[], category:'A'}]
  } : {date, status:'complete', sections:{}};
  const focus = {rows:{sz002100:{state:'ready'}}};
  return {ok:true,json:async()=>({dates, date, report, focus, ...extra})};
}

// Exercise each page's actual script (including render, refresh and export)
// against a tiny DOM and deferred requests, without connecting to the site.
async function page(sepa) {
  const location = new URL(sepa?'https://test.invalid/sepa':'https://test.invalid/');
  const history = {replaceState(_, title, url){location.href=url}};
  const pending=[], downloads=[], elements=new Map();
  function element(){
    return {
      value:'', textContent:'', dataset:{}, style:{}, children:[],
      setAttribute(){}, append(...nodes){this.children.push(...nodes)},
      replaceChildren(...nodes){this.children=nodes},
      click(){downloads.push(this.download)}
    };
  }
  function el(id){
    if(!elements.has(id))elements.set(id,element());
    return elements.get(id);
  }
  const document={getElementById:el,createElement:element,createElementNS:element,
                  createTextNode:element,querySelectorAll:()=>[]};
  function fetch(url,options){
    const d=Promise.withResolvers();
    pending.push({...d,url,signal:options.signal});
    return d.promise;
  }
  const file=sepa?'sepa-ui.ts':'ui.ts';
  const source=readFileSync(new URL('../../app/'+file,import.meta.url),'utf8');
  const js=source.split('<script>')[1].split('</script>')[0]
    .replace('${reportNavigationScript}',()=>reportNavigationScript)
    .replace('${sectorBoardScript}',()=>sectorBoardScript);
  runInNewContext(js,{document,location,history,fetch,URL,URLSearchParams,AbortController,Blob,setTimeout:fn=>fn()});
  pending.shift().resolve(response(dates[0],sepa));
  await setImmediate();
  function select(date){
    el('archive').value=date;
    const done=el('archive').onchange();
    return {...pending.shift(),done};
  }
  function verify(date){
    assert.equal(el('archive').value,date);
    assert.equal(location.searchParams.get('date'),date);
    assert.equal(el('export').disabled,false,el('toast').textContent);
    el('export').onclick();
    assert.equal(downloads.at(-1),sepa?'sepa-'+date+'.csv':'market-review-'+date+'.json');
  }
  verify(dates[0]);
  return {el,select,verify,location,downloads};
}

for(const sepa of [false,true]){
  const name=sepa?'SEPA':'market';
  test(name+' restores the displayed date after a failed or mismatched switch',async()=>{
    const {el,select,verify,location,downloads}=await page(sepa);
    for(const rejected of [
      {ok:false,status:503},
      response(dates[2],sepa),
      response(dates[1],sepa,{report:{date:dates[2]}})
    ]){
      const change=select(dates[1]);
      assert.equal(location.searchParams.get('date'),dates[0]);
      el('search').oninput();
      assert.equal(el('export').disabled,true);
      const count=downloads.length;
      el('export').onclick();
      assert.equal(downloads.length,count);
      change.resolve(rejected);
      await change.done;
      assert.match(el('notice-text').textContent,/2026-12-09/);
      verify(dates[0]);
    }
  });
  test(name+' ignores stale failures and successes during rapid date changes',async()=>{
    const {el,select,verify}=await page(sepa);
    const stale=select(dates[1]), newer=select(dates[2]);
    assert.equal(stale.signal.aborted,true);
    newer.resolve(response(dates[2],sepa));
    await newer.done;
    stale.reject(Error('stale request'));
    await stale.done;
    assert.equal(el('toast').textContent,'');
    verify(dates[2]);
    const old=select(dates[0]), fresh=select(dates[1]);
    old.resolve(response(dates[0],sepa));
    await old.done;
    assert.equal(el('export').disabled,true);
    fresh.resolve(response(dates[1],sepa));
    await fresh.done;
    verify(dates[1]);
  });
}

test('an older market report without SEPA has no exportable rows',async()=>{
  const {el,select,location}=await page(true);
  const change=select(dates[1]);
  change.resolve(response(dates[1],true,{report:null}));
  await change.done;
  assert.equal(location.searchParams.get('date'),dates[1]);
  assert.equal(el('archive').value,dates[1]);
  assert.equal(el('export').disabled,true);
  assert.equal(el('details').hidden,true);
});
