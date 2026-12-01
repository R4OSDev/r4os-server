"use strict";
(() => {
  const U=window.R4,E=U.esc;
  let value=null,inflight=null,again=false,scheduled=null,scheduleRequest=null,scheduleError='';
  const statuses={queued:'Queued',running:'Running',receiving:'Receiving',validating:'Validating'};
  function render(ctx,partial=true){
    if(ctx?.view!=='jobs'||ctx.sub!=='active'||ctx.generation!==U.generation)return;
    let html=!value?.complete?'<p class="workspace-notice" role="status">'+(value?'Some job sources are unavailable. The active count is incomplete.':'Job status is currently unavailable. Retrying automatically.')+'</p>':'';
    html+='<section id="active-jobs" class="record-section" aria-label="Active jobs">'+(value?.jobs.length?U.records(value.jobs.map(job=>{
      const progress=job.progress,percent=Number(progress?.percent),known=progress?.percent!==null&&progress?.percent!==undefined&&Number.isFinite(percent);
      const content='<h2 class="record-name">'+E(job.title)+'</h2><span class="record-subline">'+E(job.target)+'</span>'+U.fields([['Area',E(job.area)],['Status','<span class="badge">'+E(statuses[job.status]||job.status)+'</span>'],['Step',E(job.phase||'Waiting for the worker')],['Started',E(U.date(job.started||job.created))]])+(progress?'<progress class="job-progress" max="100"'+(known?' value="'+Math.min(100,Math.max(0,percent))+'"':'')+' aria-label="Job progress"></progress>':'');
      const actions=(job.log?'<button class="button subtle" data-repo-action="job" data-name="'+E(job.id)+'">Log</button>':'')+(job.details?'<button class="button subtle" data-update-id="'+E(job.id)+'">Details</button>':'')+(job.cancellable?'<button class="button subtle" data-job-cancel="'+E(job.id)+'">Cancel</button>':'');
      return U.record(content,actions,' data-record-key="'+E(job.key)+'"');
    }),'Active jobs'):U.empty(value?.complete?'No active jobs':value?'No available job data':'Loading jobs',value?'Queued and running work appears here across all areas.':''))+'</section>';
    U.page(ctx,'Jobs','',html,'',true,partial);
  }
  function scheduledDate(value,zone){
    return value?new Date(value).toLocaleString('en-GB',{timeZone:zone,dateStyle:'medium',timeStyle:'short'})+' ('+zone+')':'—';
  }
  function renderScheduled(ctx,partial=true){
    if(ctx?.view!=='jobs'||ctx.sub!=='scheduled'||ctx.generation!==U.generation)return;
    const notice=scheduleError||(!scheduled?.scheduler_available?'The scheduler is unavailable. Scheduled work resumes when the worker is running.':'');
    let html=notice?'<p class="workspace-notice" role="status">'+E(notice)+'</p>':'';
    html+='<section id="scheduled-jobs" class="record-section" aria-label="Scheduled jobs">'+(scheduled?.schedules.length?U.records(scheduled.schedules.map(item=>{
      const last=item.last_run;
      const state=last?.status==='waiting'?'<span class="badge badge-queued">Waiting for repositories</span>':last?U.badge(last.status):'Not run yet';
      const content='<h2 class="record-name">'+E(item.name)+'</h2><span class="record-subline">Daily at '+E(item.time_of_day)+' · '+E(item.timezone)+'</span>'+U.fields([
        [last?.status==='waiting'?'Waiting since':'Next run',E(scheduledDate(item.next_run,item.timezone))],
        ['Last scheduled run',last?E(scheduledDate(last.scheduled_for,item.timezone)):'—'],['Status',state]
      ])+(last?.detail?'<p class="record-subline">'+E(last.detail)+'</p>':'');
      const actions=last?.job_id?'<button class="button subtle" data-repo-action="job" data-name="'+E(last.job_id)+'">Log</button>':'';
      return U.record(content,actions,' data-record-key="'+E(item.id)+'"');
    }),'Scheduled jobs'):U.empty(scheduled?'No scheduled jobs':'Loading schedules',scheduled?'Recurring work appears here once the worker has started.':''))+'</section>';
    U.page(ctx,'Scheduled jobs','',html,'',true,partial);
  }
  function refreshScheduled(){
    if(scheduleRequest)return scheduleRequest;
    scheduleRequest=U.api('jobs/scheduled').then(data=>{scheduled=data;scheduleError='';})
      .catch(error=>{scheduleError=error.message;})
      .finally(()=>{scheduleRequest=null;renderScheduled(U.current);});
    return scheduleRequest;
  }
  function badge(){
    const node=document.querySelector('#jobs-count');if(!node)return;
    const label=value?.complete?U.count(value.count):value?.known_count?U.count(value.known_count)+'+':'—';
    if(node.textContent!==label)node.textContent=label;
    node.toggleAttribute('data-incomplete',!value?.complete);
    node.title=value?.complete?value.count+' active jobs':'Job count is incomplete; a service is unavailable.';
  }
  function refresh(){
    if(U.current?.view==='jobs'&&U.current.sub==='scheduled')refreshScheduled();
    if(inflight){again=true;return inflight;}
    inflight=U.api('jobs').then(data=>{
      const identity=items=>JSON.stringify(items?.map(job=>[job.key,job.status,job.cancellable]));
      const changed=identity(value?.jobs)!==identity(data.jobs);
      value=data;badge();render(U.current);
      if(changed)window.dispatchEvent(new Event('jobs-updated'));
    })
      .catch(()=>{value=value?{...value,complete:false}:null;badge();render(U.current);})
      .finally(()=>{inflight=null;if(again){again=false;refresh();}});
    return inflight;
  }
  U.jobs={refresh};
  U.views.jobs=async ctx=>{
    if(!['active','scheduled'].includes(ctx.sub))ctx.sub='active';
    U.side(ctx,[['active','Active'],['scheduled','Scheduled']]);U.context(ctx);
    if(ctx.sub==='scheduled'){await refreshScheduled();renderScheduled(ctx);}
    else{await refresh();render(ctx);}
  };
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-job-cancel]');if(!button)return;
    button.disabled=true;
    try{await U.api('repositories/jobs/'+button.dataset.jobCancel+'/cancel',{method:'POST',body:{}});}
    catch(error){U.status(error.message,true);}
    finally{refresh();if(button.isConnected)button.disabled=false;}
  });
  document.addEventListener('DOMContentLoaded',()=>{refresh();setInterval(refresh,2500);});
})();
