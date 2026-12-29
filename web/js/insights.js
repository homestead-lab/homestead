/* Read-only, shared health advice for the dashboard and Cluster Health.
   Missing observations stay unknown; advice never changes cluster configuration. */
const HealthInsights = (() => {
  const titles = {health:"Health suggestions", workloads:"App and VM health", containers:"Containers", vms:"Virtual machines", backups:"Backup freshness", updates:"Updates awaiting review", jobs:"Running and failed jobs"};
  const sources = {alerts:"/api/alerts",overview:"/api/overview",cluster:"/api/cluster", protection:"/api/lh/overview", nodes:"/api/nodes", self:"/api/self/health", settings:"/api/settings", workloads:"/api/workloads", vms:"/api/vms", updates:"/api/image-updates", jobs:"/api/operations", components:"/api/cluster/components", hosts:"/api/os-updates", copies:"/api/longhorn/one-host-copies", leftovers:"/api/storage/leftovers"};
  const needs = {health:["cluster","protection","nodes","self","settings","overview","alerts","copies","leftovers"], workloads:["workloads","vms"], containers:["workloads"], vms:["vms"], backups:["protection"], updates:["updates","components","hosts"], jobs:["jobs"]};
  const rank = {critical:0,medium:1,low:2};
  const tone = severity => ({critical:"bad",medium:"warn",low:"",healthy:"ok"}[severity] ?? "");
  const item = (id,severity,title,detail,route) => ({id,severity,title,detail,route});
  const known = n => typeof n === "number" && Number.isFinite(n);
  function advice(data) {
    const rows=[], cp=data.cluster?.control_plane;
    if (cp?.etcd_total > 0) {
      if (known(cp.etcd_ready) && cp.etcd_ready < Math.floor(cp.etcd_total/2)+1)
        rows.push(item("quorum","critical","Too few voting hosts are running","The cluster cannot store changes, because a majority of its voting hosts (etcd quorum) is not running. Bring the voting hosts back before changing the cluster.","cluster"));
      else if (cp.etcd_total === 1)
        rows.push(item("quorum","low","One voting host","This cluster's state is stored on one host, so there is no failover. If that host fails, the cluster can be restored only from an etcd snapshot. This is normal for a single-host cluster. Keep snapshots (k3s takes one every 12 hours, and the host doctor can take one now) and copy them to another machine. Three server hosts would survive the loss of one.","cluster"));
      else if (cp.etcd_total === 2)
        rows.push(item("quorum","medium","Two voting hosts must stay online","Add a third voting host so the cluster can keep working when one goes offline.","cluster"));
      else if (cp.quorum_margin === 0)
        rows.push(item("quorum","medium","Keep the remaining voting hosts online",`${cp.etcd_ready} of ${cp.etcd_total} voting hosts are ready. Bring the others back before restarting another host.`,"cluster"));
    }
    if (data.cluster?.unavailable?.length) rows.push(item("cluster-partial","low","Some platform checks are unavailable","Open Cluster to see what could not be checked.","cluster"));
    for (const n of data.cluster?.nodes || []) {
      if (n.ready === false) rows.push(item("node:"+n.name,"critical",n.name+" is not ready","Check this host before restarting or moving apps and VMs.","node:"+n.name));
      else if (n.pressure?.length) rows.push(item("pressure:"+n.name,"medium",n.name+" reports resource pressure",n.pressure.join(", ")+". Free capacity or move apps.","node:"+n.name));
    }
    const p=data.protection;
    if (p) {
      // Jobs that could not be read leave coverage, failed jobs and clashes unknown, not clear (#927).
      if (p.jobs_unread) rows.push(item("unknown:protection-jobs","low","Backup job checks unavailable",`${p.jobs_unread}. Backup coverage, failed backup jobs and schedule conflicts cannot be checked until the jobs are read.`,"retry"));
      const unprotected=(p.volumes || []).filter(v=>v.backed_up === false);
      if (unprotected.length) rows.push(item("backup-coverage","medium",`${unprotected.length} volume${unprotected.length===1?"":"s"} without scheduled backups`,"Assign a scheduled external backup. Volume copies and local snapshots do not replace a backup.","protect"));
      if (p.total > 0 && p.target?.configured === false) rows.push(item("backup-target","medium","Configure a backup destination","Choose a separate backup destination, then schedule backups.","protect"));
      else if (p.target?.configured && p.target.available === false) rows.push(item("backup-target","critical","Backup destination is unavailable",p.target.reason || "Restore access so backups can resume.","protect"));
      const failed=(p.jobs || []).filter(j=>j.task?.startsWith("backup") && j.last_failed);
      if (failed.length) rows.push(item("backup-failed","critical",`${failed.length} backup job${failed.length===1?"":"s"} failed`,"Check the job logs and confirm a successful backup after recovery.","protect"));
      const never=(p.volumes || []).filter(v=>v.backed_up && !v.last_backup_at);
      if (never.length) rows.push(item("backup-never","medium",`${never.length} scheduled volume${never.length===1?" has":"s have"} no recorded backup`,"Run a backup and check that it completes.","protect"));
      // The server's clashes (homestead_schedule_clashes): a trim or backup starting with a backup on a shared volume.
      const clashes=(p.clashes || []).filter(c=>c.severity==="clash");
      if (clashes.length) { const [first]=clashes, pvc=new Map((p.volumes || []).map(v=>[v.name,v.pvc || v.name]));
        const vols=(first.volumes || []).map(v=>pvc.get(v) || v), named=vols.length>1?`${vols.slice(0,-1).join(", ")} and ${vols.at(-1)}`:vols[0] || "a volume";
        rows.push(item("schedule-clash","medium",`${clashes.length} schedule clash${clashes.length===1?"":"es"} this week`,`${first.jobs?.[0]?.name} and ${first.jobs?.[1]?.name} start in the same minute on ${named}${clashes.length>1?`, and ${clashes.length-1} more pair${clashes.length===2?"":"s"}`:""}. Move one of them so they run apart.`,"schedule-week")); }
    }
    const temp=data.settings?.thresholds?.temperature, diskLimit=data.settings?.thresholds?.disk;
    for (const n of data.nodes || []) {
      if (diskLimit && known(n.fs_pct) && n.fs_pct >= diskLimit.warning) rows.push(item("disk-space:"+n.name,n.fs_pct>=diskLimit.critical?"critical":"medium",`${n.name}: disk ${Math.round(n.fs_pct)}% full`,"Free up space or add capacity before the disk fills.","node:"+n.name));
      // An unreachable probe's reading is old: no temperature verdict from it (#705).
      if (temp && n.probe?.state !== "unreachable" && known(n.temps?.max_c) && n.temps.max_c >= temp.warning) rows.push(item("temperature:"+n.name,n.temps.max_c>=temp.critical?"critical":"medium",`${n.name}: maximum ${n.temps.max_c}°C`,"Check the sensor and the cooling. Drive temperatures use their own thresholds.","node:"+n.name));
      for (const d of n.temps?.disks || []) {
        if (["critical","attention","degraded"].includes(d.health?.state)) rows.push(item("disk:"+n.name+":"+d.name,d.health.state==="critical"?"critical":"medium",`${n.name} / ${d.name}: drive needs attention`,d.health.summary || "Check SMART results and verify backups before replacing the drive.","disk:"+n.name+":"+d.name));
        // Asleep with no reading kept (#974): Homestead has nothing to judge it by.
        else if (!d.health || d.health.stale_probe || ["unknown","unsupported"].includes(d.health.state)
          || (d.health.state === "asleep" && !d.health.read_at)) rows.push(item("disk:"+n.name+":"+d.name,"low",`${n.name} / ${d.name}: drive health unknown`,"Check the node probe and SMART support.","disk:"+n.name+":"+d.name));
      }
    }
    // Keep the exact reasons behind the dashboard banner visible here too.
    // Volumes short of hosts are said once, in the offer's own row below (#841).
    const offerRow=data.copies?.state==="lower" && data.copies.volumes?.length;
    for(const issue of data.overview?.health_issues || []) {
      if(issue.one_host && offerRow)continue;
      const id=issue.kind==="Disk"?"disk:"+issue.name.replace("/",":"):issue.kind==="Node"?"node:"+issue.name:"condition:"+issue.kind+":"+issue.name;
      const existing=rows.findIndex(row=>row.id===id), severity=issue.severity==="critical"?"critical":"medium";
      // A volume only short of hosts (#841) opens the offer to match its copies.
      const route=issue.one_host?"one-host-copies":["Disk","Node"].includes(issue.kind)?id:({Volume:"storage",Backup:"protect",Trim:"protect",Workload:"workloads"})[issue.kind] || "cluster";
      const finding=item(id,severity,issue.headline || `${({Node:"Host",Workload:"App",Trim:"Weekly trim failed:"})[issue.kind] || issue.kind} ${issue.name}`,issue.detail || issue.reason || "Check this condition.",route);
      if(existing<0)rows.push(finding);
      else if(rank[severity]<rank[rows[existing].severity])rows[existing]=finding;
    }
    const h=data.self;
    if (h) {
      if (h.api?.ok === false) rows.push(item("self-api","critical","Homestead cannot reach Kubernetes",h.api.error || "Check the connection to the cluster.","settings:about#selfHealthCard"));
      if (h.replicas?.pods && h.replicas.pods.filter(p=>p.ready).length < h.replicas.desired) rows.push(item("self-replicas","medium","Some copies of Homestead are unavailable","Check its pods and their restart errors.","settings:about#replicaCard"));
      if (h.data_copies?.state === "can-keep-two") rows.push(item("self-data-copies","low","Homestead's data has one copy, and this cluster can now keep two","Keep a second copy on another host under Redundancy.","settings:about#replicaCard"));
      else if (h.data_copies?.state === "unknown") rows.push(item("self-data-copies","low","Homestead's data copies could not be read",h.data_copies.error || "Try again, or check access.","settings:about#replicaCard"));
      const loops=(h.loops || []).filter(l=>["failing","stale","error"].includes(l.state));
      if (loops.length) rows.push(item("self-loops","medium",`${loops.length} Homestead background check${loops.length===1?" needs":"s need"} attention`,loops.map(l=>l.label || l.name).join(", ")+". Review Homestead health.","settings:about#selfHealthCard"));
      if (h.permissions?.state === "error") rows.push(item("self-permissions","critical","Homestead permissions need repair",h.permissions.detail || "Check the installation's permissions.","about"));
      if (h.probe && (!h.probe.installed || h.probe.reporting < h.probe.desired)) rows.push(item("probe","low","Host monitoring is incomplete","Check the node probes to restore temperature and drive readings.","settings:about#selfHealthCard"));
      if (h.addresses?.problem || h.addresses?.clashes?.length) rows.push(item("addresses","critical","A service address conflicts with the cluster","Check the service addresses before changing hosts.","network:addresses"));
    }
    // App volumes asking for more copies than the hosts can hold (#841): an
    // admin reviews matching them, or putting them back once hosts join.
    const c=data.copies, n=c?.volumes?.length || 0, volumes=`${n} volume${n===1?"":"s"}`;
    if (c?.state === "lower" && n) rows.push(item("one-host-copies","medium",`${volumes} ask${n===1?"s":""} for more copies than this cluster has hosts`,`This cluster has ${c.hosts} host, so Longhorn keeps one copy of each and marks ${n===1?"it":"them"} degraded. An admin can lower ${n===1?"it":"them"} in Match copies to hosts.`,"one-host-copies"));
    else if (c?.state === "raise" && n) rows.push(item("one-host-copies","low",`${volumes} can have ${n===1?"its":"their"} copies back`,`${c.hosts} hosts can now hold the copies ${n===1?"it":"they"} asked for before this cluster had one host.`,"one-host-copies"));
    else if (c?.state === "unknown") rows.push(item("one-host-copies","low","The volume copies could not be read",c.error || "Try again, or check access.","storage"));
    rows.push(...leftoverRows(data.leftovers));
    for (const key of needs.health) if (key !== "alerts" && data[key] === null) rows.push(item("unknown:"+key,"low",`${({cluster:"Platform",protection:"Backup",nodes:"Host",self:"Homestead",settings:"Threshold",overview:"Cluster health",copies:"Volume copy",leftovers:"Leftover storage"})[key]} checks unavailable`,"Try again, or check access. Health cannot be confirmed without this data.","retry"));
    // A finding the cluster tracks as an alert can be acknowledged by this
    // account; it returns by itself when the condition gets worse.
    const alerts=new Map((data.alerts?.active || []).map(a=>[a.key,a]));
    for (const row of rows) {
      const alert=alerts.get(alertKey(row.id));
      if (alert?.version) row.alert={key:alert.key,version:alert.version,acknowledged:!!alert.acknowledged};
    }
    return rows.sort((a,b)=>Number(!!a.alert?.acknowledged)-Number(!!b.alert?.acknowledged) || rank[a.severity]-rank[b.severity] || a.id.localeCompare(b.id));
  }
  // What storage leaves behind (#932, homestead_storage_leftovers): Released
  // volumes a Retain class keeps, holding their space until each is deleted,
  // and a host's iSCSI sessions to an instance-manager that is gone, which
  // keep a volume from attaching there.
  const gib = bytes => {const g=(bytes || 0)/1024**3;return `${g>=10?Math.round(g):Math.round(g*10)/10} GiB`;};
  function leftoverRows(l) {
    const rows=[], r=l?.released, s=l?.iscsi;
    if (l?.shared?.state === "unknown") rows.push(item("share-heartbeat","low","Shared storage could not be checked","Refresh to check file server connections.","retry"));
    for (const v of l?.shared?.volumes || []) rows.push(item("share-heartbeat:"+v.volume,"critical",
      `${v.label} may block new connections`, `${v.reason} Running apps may still work. Check before updating or restarting.`,
      "share-recovery:"+v.volume));
    if (r?.state === "unknown") rows.push(item("released-volumes","low","Released volumes could not be read",r.error || "Try again, or check access.","storage"));
    else if (r?.volumes?.length) {
      const n=r.volumes.length, hosts=[...new Set(r.volumes.flatMap(v=>v.hosts || []))].sort();
      rows.push(item("released-volumes","low",`${n} Released volume${n===1?" holds":"s hold"} ${gib(r.volumes.reduce((sum,v)=>sum+(v.allocated_bytes || 0),0))}`,
        `${n===1?"Its claim was":"Their claims were"} deleted and ${n===1?"its class keeps":"their classes keep"} the data (Retain), so the space stays allocated${hosts.length?` on ${hosts.join(", ")}`:""} until ${n===1?"it is":"each is"} deleted. Review ${n===1?"it":"them"} to delete what is no longer needed.`,"released-volumes"));
    }
    if (s?.state === "unknown") rows.push(item("iscsi","low","The hosts' iSCSI sessions could not be checked",s.error || "Try again, or check access.","storage"));
    for (const h of s?.hosts || []) {
      const n=h.sessions?.length || 0;
      if (!n) continue;
      const addresses=[...new Set(h.sessions.map(x=>x.address))].join(", "), claims=[...new Set(h.sessions.map(x=>x.claim?`${x.namespace}/${x.claim}`:x.volume))].join(", ");
      rows.push(item("iscsi:"+h.node,"medium",`${h.node} keeps ${n===1?"a stale iSCSI session":`${n} stale iSCSI sessions`}`,
        `${n===1?"A session":`${n} sessions`} to a Longhorn instance-manager address that is gone (${addresses}). Attaching ${claims} on ${h.node} can fail in a loop until ${n===1?"it ends":"they end"}. Log ${n===1?"it":"them"} out on the host, or restart ${h.node}.`,"iscsi:"+h.node));
    }
    return rows;
  }
  // The alert behind a finding: health:<kind>:<name>, as the server names it.
  function alertKey(id) {
    if (id.startsWith("disk:")) { const [node,...disk]=id.slice(5).split(":"); return `health:Disk:${node}/${disk.join(":")}`; }
    if (id.startsWith("node:")) return "health:Node:"+id.slice(5);
    if (id.startsWith("condition:")) return "health:"+id.slice(10);
    return "";
  }
  // The version pairs running now (homestead_upgrade_check): one that KubeVirt
  // does not test, or on a Kubernetes past its end of life, is worth a review.
  // Supported and not-checked pairs show on Platform versions only.
  function pairRows(components) {
    const severity={outside:"medium",eol:"low"};
    return (components?.pairs || []).filter(p=>severity[p.status]).map(p=>item("pair:"+p.id,severity[p.status],p.title,p.detail,"settings:updates#settingsComponents"));
  }
  function backupRows(p, now=Date.now()) {
    return [...(p?.volumes || [])].sort((a,b)=>Number(!!a.last_backup_at)-Number(!!b.last_backup_at) || String(a.last_backup_at || "").localeCompare(String(b.last_backup_at || ""))).map(v=> {
      const stamp=Date.parse(v.last_backup_at), age=Number.isFinite(stamp)&&stamp<=now ? Math.floor((now-stamp)/86400000) : null;
      return item(v.name,!v.last_backup_at?"medium":"low",v.pvc || v.name,
        !v.last_backup_at?"No recorded backup":age===null?"Backup timestamp unavailable":`Last backup ${age===0?"today":age+"d ago"}`,"protect");
    });
  }

  function workloadSummary(workloads=[],vms=[]) {
    const active=workloads.filter(w=>w.desired>0), unhealthy=active.filter(w=>w.ready<w.desired);
    const vmIssues=vms.filter(v=>v.run_strategy!=="Halted" && v.status!=="Stopped" && v.status!=="Running");
    return {ready:active.length-unhealthy.length,active:active.length,stopped:workloads.filter(w=>w.desired===0).length,
      rows:[...unhealthy.map(w=>item(w.ns+"/"+w.name,"medium",w.name,`${w.ready || 0}/${w.desired} pods ready · ${w.ns}`,"workloads")),
        ...vmIssues.map(v=>item(v.name,"medium",v.name,v.status || "VM not ready","vms"))]};
  }
  // Both list widgets share row semantics and formatting with their collection pages.
  function resourceRows(id, records=[]) {
    return records.filter(r=>id!=="containers" || !r.platform).map(r=>{
      const vm=id==="vms", stopped=vm?r.status==="Stopped":r.desired===0;
      const ready=vm?r.status==="Running":r.desired>0 && r.ready>=r.desired;
      const status=vm?(typeof stateWords==="function"?stateWords(r.status):r.status) || "Unknown":stopped?"Stopped":ready?"Running":known(r.ready)&&known(r.desired)?`${r.ready}/${r.desired} ready`:"Unknown";
      return {record:r,name:r.name,ns:r.ns,status,tone:stopped?"neutral":ready?"ok":vm && /Error|Fail|Crash|BackOff/i.test(status)?"bad":"warn",
        cpu:stopped?null:vm?r.usage?.cpu_pct:known(r.cpu)?r.cpu*100:null,
        memory:stopped?null:vm?r.usage?.mem:known(r.mem_mb)?r.mem_mb*1024**2:null};
    }).sort((a,b)=>a.name.localeCompare(b.name) || String(a.ns).localeCompare(String(b.ns)));
  }
  function filteredRows(id, records, settings={}) {
    return resourceRows(id,records).filter(r=>(!settings.groups || settings.groups.includes(r.record.group || "")) &&
      (!settings.status || settings.status==="all" || (settings.status==="running"?r.status==="Running":settings.status==="stopped"?r.status==="Stopped":!["Running","Stopped"].includes(r.status))));
  }
  function resourceList(id, records, settings={}) {
    const rows=filteredRows(id,records,settings), running=rows.filter(r=>r.status==="Running").length;
    const header=`<thead><tr><th>Name</th><th>State</th><th title="${id==="vms"?"The launcher's CPU use as a percentage of its assigned cores":"100% is one fully used CPU core"}">CPU</th><th>Memory</th></tr></thead>`;
    const row=r=>`<tr${clusterAttr(r.record)}><td><div class="dashboard-resource-name">${UI.statusDot(r.tone)}<span title="${esc([r.ns,r.name].filter(Boolean).join("/"))}">${esc(r.name)}</span></div></td><td><span class="dashboard-resource-state ${r.tone}" title="${esc(r.record.problem || r.status)}">${esc(r.status)}</span></td><td class="mono">${known(r.cpu)?esc(Math.round(r.cpu*10)/10)+"%":"—"}</td><td class="mono">${known(r.memory)?esc(vmBytes(r.memory)):"—"}</td></tr>`;
    const groups=Array.from({length:Math.ceil(rows.length/4)},(_,i)=>rows.slice(i*4,i*4+4));
    const table=rows.length?`<div class="dashboard-resource-scroll" tabindex="0" role="region" aria-label="${titles[id]} list"><div class="dashboard-resource-columns">${groups.map(group=>`<table class="dashboard-resource-table">${header}<tbody>${group.map(row).join("")}</tbody></table>`).join("")}</div></div>`:'<div class="empty small">No '+(id==="vms"?"virtual machines":"app containers")+' match this view.</div>';
    return table+`<div class="dashboard-resource-footer">${rows.length} ${id==="vms"?"VMs":"containers"}<span>${running} running</span></div>`;
  }
  let data={}, request=null, requestFor=-1, generation=0, checkedAt=0;
  // A finding about one host or one drive opens that host's page, at the drive.
  const open = route => { if(route==="health")return go("cluster",{params:{section:"health"}});
    if(route.startsWith("node:"))return go("nodes",{params:{node:route.slice(5)}});
    if(route.startsWith("disk:")){const [node,...disk]=route.slice(5).split(":");return go("nodes",{params:{node,disk:disk.join(":")}});} if(route==="retry")return load(true);if(route==="about"){settingsTab("about");return go("settings");}if(route==="updates"){settingsTab("updates");return go("settings");}if(route==="jobs")return jobsDialog();
    // settings:<section>#<card>:<row> opens the section at that card, with the row marked.
    if(route.startsWith("settings:")){const [, topic, anchor="", mark=""]=route.match(/^settings:([^#]+)(?:#([^:]*))?(?::(.*))?$/) || [];settingsTab(topic);return go("settings",{anchor,mark});}
    if(route==="images")return imageUpdateCenter();
    if(route==="one-host-copies")return oneHostCopiesReview();
    if(route==="released-volumes")return releasedVolumesReview();
    if(route.startsWith("iscsi:"))return staleSessionsReview(route.slice(6));
    if(route.startsWith("share-recovery:"))return shareRecoveryReview(route.slice("share-recovery:".length));
    if(route.startsWith("network:"))return go("network",{params:{tab:route.slice(8)}});
    return go(route); };
  const list = (rows,limit=Infinity,full=false) => UI.insightList(rows.slice(0,limit).map(r=>{
    const acked=r.alert?.acknowledged, votes=full && r.id==="quorum", partial=full && r.id==="cluster-partial";
    const review=votes?"clusterReviewVotes()":partial?"focusInPage('cluster-missing')":`HealthInsights.open(${jsArg(r.route)})`;
    const action=votes?"View votes":partial?"View checks":full && r.id==="self-loops"?"View health":
      full && r.route?.startsWith("node:")?"View host":full && r.route==="storage"?"View volumes":"Review";
    const actionsHtml=r.alert ? UI.button(action,review)+UI.button(acked?"Undo":"Acknowledge",`HealthInsights.acknowledge(${jsArg(r.alert.key)},${jsArg(r.alert.version)},${acked})`,
      {attrs:`data-tip="${acked?"Show this finding as active again":"Mark as reviewed until it gets worse"}"`}) : "";
    const label=full?({critical:"Critical",medium:"Warning",low:"Info"})[r.severity]:r.severity;
    return {...r,tone:acked?"":r.tone || tone(r.severity),label:acked?"Acknowledged":r.label || label,action,onclick:review,actionsHtml};
  }));
  async function acknowledge(key,version,undo=false) {
    try{await api("/api/alerts/acknowledge",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({key,version,undo})});
      toast(undo?"Acknowledgement removed":"Acknowledged until this condition gets worse","ok");}
    catch(e){toast(e.message,"bad");}
    await load(true);
    window.refreshPwaAlerts?.(true);
  }
  function healthBody(compact=false) {
    // Hosts whose probe answers; an unreachable probe's reading is old (#705).
    const current=(data.nodes || []).filter(n=>n.probe?.state!=="unreachable");
    const rows=advice(data), max=Math.max(...current.map(n=>n.temps?.max_c).filter(known));
    // Where the hottest reading is: which host, and which of its sensors.
    const hottest=current.find(n=>n.temps?.max_c===max), where=hottest?[hottest.name,hottest.temps?.max_source].filter(Boolean).join(" · "):"";
    const open=rows.filter(r=>!r.alert?.acknowledged), acked=rows.length-open.length;
    if(!compact){
      const critical=open.filter(r=>r.severity==="critical").length;
      const visible=Math.max(3,critical);
      const title=open.length ? `${open.length} recommendation${open.length===1?"":"s"}` : "No open recommendations";
      // A Health review can refer to any open recommendation. Keep the
      // ordinary Cluster overview compact, even when a review lists more.
      const reviewing=window.location?.search && new URLSearchParams(window.location.search).get("section")==="health";
      const group=(id,label,entries)=>`<details id="cluster-${id}" class="cluster-more"${reviewing && id==="remaining"?" open":""}><summary>${esc(label)}</summary>${list(entries,Infinity,true)}</details>`;
      return `<div class="cluster-review-title insight-summary"><h3>${esc(title)}</h3>${Number.isFinite(max)?`<span class="cluster-temperature">Highest temperature ${esc(max)}°C${where?` (${esc(where)})`:""}</span>`:""}</div>`
        + (open.length?list(open,visible,true):"")
        + (open.length>visible?group("remaining",reviewing?`Other recommendations (${open.length-visible})`:`Show ${open.length-visible} more`,open.slice(visible)):"")
        + (acked?group("acknowledged",`Acknowledged (${acked})`,rows.slice(-acked)):"");
    }
    const counts=["critical","medium","low"].map(level=>`${open.filter(r=>r.severity===level).length} ${level}`).join(" · ")+(acked?` · ${acked} acknowledged`:"");
    return `<div class="insight-summary">${esc(counts)}${Number.isFinite(max)?`<span>Highest temperature ${esc(max)}°C${where?` (${esc(where)})`:""}</span>`:""}</div>`+
      (rows.length?list(rows,compact?3:Infinity):'<div class="empty small">No suggestions from the available checks.</div>')+
      (compact && rows.length>3?`<div class="ui-help">${rows.length-3} more in Cluster Health</div>`:"");
  }
  // Cluster Health's body as the page paints it: the last results while they are
  // checked again, so a refresh keeps the rows; the placeholder only before any (#834).
  function fullBody() {return needs.health.every(key=>key in data)?healthBody():'<div class="empty small">Loading checks…</div>';}
  function body(id, settings={}) {
    if (!needs[id].every(key=>key in data))return '<div class="empty small"><span class="spin2"></span>Loading checks…</div>';
    if(id==="health")return healthBody(true);
    if(id!=="updates" && needs[id].some(key=>data[key]===null))return UI.callout("warn","Checks unavailable","Try again to refresh this widget.")+UI.button("Try again","HealthInsights.load(true)");
    if(id==="containers" || id==="vms")return resourceList(id,data[id==="containers"?"workloads":"vms"],settings);
    if(id==="backups")return `<div class="ui-help">Recorded external backups, oldest first. Check the schedules under Data protection.</div>`+(data.protection.volumes.length ? list(backupRows(data.protection).map(r=>({...r,label:r.severity==="medium"?"Missing":"Recorded"})),4) : '<div class="empty small">No Longhorn volumes were reported.</div>');
    if(id==="workloads") {const s=workloadSummary(data.workloads,data.vms);return `<div class="insight-summary">${s.ready} of ${s.active} apps ready<span>${s.stopped} stopped</span></div>`+(s.rows.length?list(s.rows,4):'<div class="empty small">No active apps need attention.</div>');}
    if(id==="updates") {
      const r=data.updates, rows=(r?.workloads || []).filter(w=>w.available || w.images?.some(i=>i.error)).map(w=>item(w.ns+"/"+w.name,w.available?"low":"medium",w.name,w.available?"Image update available":"Registry check failed",w.homestead?"settings:updates#homesteadUpdateCard":"images"));
      for(const c of data.components?.components || [])if(c.next && (data.components.strategy!=="latest" || c.id==="longhorn"))rows.push(item("component:"+c.id,"low",c.name,`${c.installed} → ${c.next}`,"settings:updates#settingsComponents"));
      rows.push(...pairRows(data.components));
      for(const [name,h] of Object.entries(data.hosts?.hosts || {}))if(h.updates?.length || h.reboot)rows.push(item("host:"+name,h.security?"medium":"low",name,`${h.updates?.length || 0} package updates${h.reboot?" · restart needed":""}`,"settings:updates#settingsHostUpdates:"+name));
      const incomplete=needs.updates.some(k=>data[k]===null) || r?.partial || (Array.isArray(r?.errors)?r.errors.length:r?.errors) || (data.hosts?.applies && !Object.keys(data.hosts.hosts || {}).length);
      return `<div class="insight-summary">${rows.length} item${rows.length===1?"":"s"} to review</div>`+list(rows,4)+(rows.length?"":'<div class="empty small">No updates reported by the available checks.</div>')+(incomplete?'<div class="ui-help">Some update checks are unavailable or incomplete. Check Updates.</div>':"");
    }
    if(id==="jobs") {const jobs=data.jobs, active=jobs.filter(j=>!["succeeded","failed","cancelled"].includes(j.status)), failed=jobs.filter(j=>j.status==="failed");return `<div class="insight-summary">${active.length} running<span>${failed.length} failed</span></div>`+list([...failed,...active].map(j=>({...item(j.id,j.status==="failed"?"critical":"low",j.title,j.message || j.status,"jobs"),label:j.status,tone:j.status==="failed"?"bad":""})),4);}
    return "";
  }
  function widget(id, settings={}) {const resource=["containers","vms"].includes(id);const route={containers:"workloads",vms:"vms",health:"health",workloads:"workloads",backups:"protect",updates:"updates",jobs:"jobs"}[id];return `<div class="card flat insight-widget${resource?" dashboard-resource-widget":""}"${resource?` style="--resource-list-height:${settings.height || 360}px"`:""}>${UI.moduleHeader(titles[id],"",UI.button("View all",`HealthInsights.open('${route}')`,{attrs:`aria-label="View all ${titles[id].toLowerCase()}"`}))}<div data-insight="${id}">${body(id,settings)}</div></div>`;}
  // The dashboard banner: once this account has acknowledged every issue in
  // it, it says so quietly instead of warning.
  function paintBanner() {
    const banner=document.querySelector(".dash-alert[data-health]"), issues=data.overview?.health_issues || [];
    if(!banner || !data.alerts || !issues.length)return;
    const alerts=new Map((data.alerts.active || []).map(a=>[a.key,a]));
    const done=issues.every(i=>alerts.get(`health:${i.kind}:${i.name}`)?.acknowledged), title=banner.querySelector(".ui-callout b");
    title.dataset.text ||= title.textContent;
    banner.classList.toggle("acknowledged",done);
    title.textContent=done?"Acknowledged until it gets worse":title.dataset.text;
  }
  function paint() {paintBanner();for(const el of document.querySelectorAll("[data-insight]")){const next=el.cloneNode(false);next.innerHTML=el.dataset.insight==="full"?healthBody():body(el.dataset.insight,window.Dashboard?.settings(el.dataset.insight));morph(el,next);}window.Dashboard?.refreshOptions();window.applyRole?.();window.dropOrphanTooltip?.();}
  let seeded={};
  const SEED_FRESH=15000;
  function seed(key,value){if(value && typeof value==="object" && !value.error && (key!=="overview" || value.health_issues!==undefined)){data={...data,[key]:value};seeded[key]=Date.now();}}
  async function load(force=false) {
    // A load still running waits for its page; one from a page already left
    // was abandoned (its reads cancelled, #987) and never settles, so it is let go.
    if(request && requestFor===window.NAV_TOKEN){await request;return load(force);}
    const ids=[...document.querySelectorAll("[data-insight]")].map(el=>el.dataset.insight==="full"?"health":el.dataset.insight);
    const keys=[...new Set([...ids.flatMap(id=>needs[id] || []),...(document.querySelector(".dash-alert[data-health]")?["overview","alerts"]:[])])];if(!keys.length)return;
    if(!force && checkedAt>Date.now()-30000 && keys.every(key=>key in data)){paint();return;}
    const token=window.NAV_TOKEN, epoch=generation;
    requestFor=token;
    const mine=request=(async()=>{
      // What the page itself just read (the overview, every refresh) is not read twice (#705).
      const results=await Promise.all(keys.filter(key=>!(seeded[key] && Date.now()-seeded[key]<SEED_FRESH)).map(async key=>{
        if(key==="protection" && STATE.platform?.longhorn===false)return [key,{volumes:[]}];
        if(key==="copies" && STATE.platform?.longhorn===false)return [key,{state:"n/a",hosts:0,volumes:[]}];
        if(key==="vms" && STATE.platform?.kubevirt===false)return [key,[]];
        try{
          const value=await api(sources[key]);
          const arrays=["nodes","workloads","vms","jobs"], fields={alerts:"active",overview:"health_issues",cluster:"control_plane",protection:"volumes",self:"api",settings:"thresholds",updates:"workloads",components:"components",copies:"state",leftovers:"released"};
          const valid=arrays.includes(key)?Array.isArray(value):value && typeof value==="object" && !value.error && (!fields[key] || value[fields[key]]!==undefined);
          return [key,valid?value:null];
        }catch{return [key,null];}
      }));
      if(token!==window.NAV_TOKEN || epoch!==generation)return;
      data={...data,...Object.fromEntries(results)};checkedAt=Date.now();paint();
    })().finally(()=>{if(request===mine)request=null;});return mine;
  }
  function liveJobs(jobs,stale=false) {data.jobs=stale?null:jobs;for(const el of document.querySelectorAll('[data-insight="jobs"]'))paintPart(el,body("jobs"));window.dropOrphanTooltip?.();}
  return {titles,advice,acknowledge,alertKey,backupRows,pairRows,workloadSummary,resourceRows,filteredRows,groups:()=>data.workloads?.filter(w=>!w.platform).map(w=>w.group || ""),widget,load,open,liveJobs,seed,reset(){generation++;data={};seeded={};checkedAt=0;},healthBody,fullBody};
})();
if(typeof window!=="undefined")window.HealthInsights=HealthInsights;
if(typeof module!=="undefined")module.exports=HealthInsights;
