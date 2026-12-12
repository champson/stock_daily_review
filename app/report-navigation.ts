// Shared by the market and SEPA pages. Each provides reportApi and applyReport.
export const reportNavigationScript = String.raw`
var activeRequest=null,loading=false,lastLoaded=null;

function showSnapshot(snapshot,resetFilters){
  var select=el('archive'),url=new URL(location.href);
  select.replaceChildren();
  var options=snapshot.dates.slice();
  if(snapshot.date&&!options.includes(snapshot.date))options.unshift(snapshot.date);
  if(!snapshot.date)options.unshift('');
  options.forEach(function(day){
    var option=node('option',day||'暂无报告');
    option.value=day;
    select.append(option);
  });
  select.value=snapshot.date;
  if(snapshot.date)url.searchParams.set('date',snapshot.date);
  else url.searchParams.delete('date');
  if(url.href!==location.href)history.replaceState(history.state,'',url.href);
  applyReport(snapshot,resetFilters);
}

async function load(date){
  if(activeRequest)activeRequest.abort();
  var request=new AbortController();
  activeRequest=request;
  loading=true;
  el('toast').textContent='';
  el('refresh').disabled=true;
  el('export').disabled=true;
  el('report-tag').textContent='读取中';
  if(date&&lastLoaded&&lastLoaded.report&&date!==lastLoaded.date){
    el('notice-title').textContent='正在读取 '+date+' 的报告';
    el('notice-text').textContent='当前显示的数据仍为 '+lastLoaded.date+'。';
  }
  try{
    var options={cache:'no-store',signal:request.signal};
    var response=await fetch(reportApi+(date?'?date='+encodeURIComponent(date):''),options);
    if(request!==activeRequest)return;
    if(!response.ok)throw Error('报告读取失败（'+response.status+'）');
    var data=await response.json();
    if(request!==activeRequest)return;
    if(!data||!Array.isArray(data.dates)||!('report' in data))throw Error('报告格式无效');
    var day=data.date||data.report&&data.report.date||date||'';
    if(date&&day!==date||data.report&&(data.report.date!==day||!data.dates.includes(day))||
       data.report&&data.report.candidate_source&&data.report.candidate_source.data_date!==day)
      throw Error('报告日期与所选日期不符');
    // A market report predating SEPA is a valid empty SEPA view.
    if(!data.report&&lastLoaded&&lastLoaded.date&&(!data.dates.includes(day)||reportApi==='/api/reports'))
      throw Error('所选日报暂不可用');
    var connection=null;
    if(!data.report&&reportApi==='/api/reports'){
      try{
        var status=await fetch('/api/status',options);
        if(status.ok)connection=(await status.json()).source_connection||null;
      }catch(e){ /* The empty report is still usable without source status. */ }
      if(request!==activeRequest)return;
    }
    var snapshot={date:day,dates:data.dates,report:data.report,focus:data.focus,
                  market_matrix:data.market_matrix,connection:connection};
    loading=false;
    showSnapshot(snapshot,true);
    lastLoaded=snapshot;
  }catch(e){
    if(request!==activeRequest)return;
    loading=false;
    showSnapshot(lastLoaded||{date:date||'',dates:[],report:null},false);
    el('toast').textContent=e.message;
    el('report-tag').textContent='读取失败';
    el('notice-title').textContent='暂时无法读取报告';
    el('notice-text').textContent=lastLoaded&&lastLoaded.date?
      '已恢复显示 '+lastLoaded.date+' 的报告。':'请稍后刷新。';
  }finally{
    if(request===activeRequest){
      activeRequest=null;
      el('refresh').disabled=false;
    }
  }
}

el('archive').onchange=function(){return load(this.value)};
el('refresh').onclick=function(){return load(el('archive').value)};
`;
