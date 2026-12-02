/* Shared, escaped report rendering for banking chat and finance chat. */
(function(){
  'use strict';
  let sequence=0;
  let resultClient=null;
  function init(client){
    resultClient=client;
    if(init.bound)return;init.bound=true;
    document.addEventListener('click',async event=>{
      const button=event.target.closest?.('[data-mr-result]');if(!button||button.disabled)return;
      const ref=button.getAttribute('data-mr-result');
      if(!/^[A-Za-z0-9_-]{1,80}$/.test(ref)||!resultClient)return;
      button.disabled=true;const label=button.textContent;button.textContent='正在读取…';
      try{
        const value=await resultClient.request('/api/integrations/results/'+encodeURIComponent(ref));
        const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json;charset=utf-8'}));
        const link=document.createElement('a');link.href=url;link.download='财经查询完整结果.json';link.click();
        setTimeout(()=>URL.revokeObjectURL(url),1000);button.textContent=label;
      }catch(error){button.textContent=error.message||'读取未完成，请重新查询';}
      finally{button.disabled=false;}
    });
  }
  const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  function safeURL(value){try{const u=new URL(value);return u.protocol==='https:'&&!u.username&&!u.password?u.href:'';}catch(_){return '';}}
  function render(research,{bodyOnly=false}={}){
    const report=research?.report;if(!report)return '';
    const prefix='market-report-'+(++sequence);
    const sources=Array.isArray(report.sources)?report.sources.filter(s=>/^R\d+$/.test(s.id)).slice(0,24):[];
    const known=new Set(sources.map(s=>s.id)),allowed=new Set(sources.flatMap(s=>(s.urls||[]).map(safeURL).filter(Boolean)));
    function inline(value){
      const text=String(value??'');let html='',last=0;
      const pattern=/\[(R\d+)\]|\*\*([^*\n]+)\*\*|\[([^\]\n]+)\]\((https:\/\/[^\s)]+)\)|https:\/\/[^\s<>"\]\[{}]+/g;
      for(const match of text.matchAll(pattern)){
        html+=esc(text.slice(last,match.index));last=match.index+match[0].length;
        if(match[1])html+=known.has(match[1])?`<a class="mr-citation" href="#${prefix}-${match[1]}">[${esc(match[1])}]</a>`:esc(match[0]);
        else if(match[2])html+='<strong>'+esc(match[2])+'</strong>';
        else {const url=safeURL(match[4]||match[0]);html+=allowed.has(url)?`<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(match[3]||'查看原文')} ↗</a>`:esc(match[3]||match[0]);}
      }
      return html+esc(text.slice(last));
    }
    function markdown(value){
      const lines=String(value||'').slice(0,24000).replace(/\r/g,'').split('\n');let html='',paragraph=[];
      const flush=()=>{if(paragraph.length){html+='<p>'+paragraph.map(inline).join('<br>')+'</p>';paragraph=[];}};
      const cells=line=>line.trim().replace(/^\||\|$/g,'').split('|').map(c=>c.trim()).slice(0,24);
      for(let i=0;i<lines.length;i++){
        const line=lines[i];
        if(!line.trim()){flush();continue;}
        const heading=/^#{1,4}\s+(.+)$/.exec(line);
        if(heading){flush();html+='<h3>'+inline(heading[1])+'</h3>';continue;}
        if(line.includes('|')&&/^[\s|:-]+$/.test(lines[i+1]||'')&&(lines[i+1]||'').includes('-')){
          flush();const headers=cells(line);i++;
          let rows='';let count=0;
          while(i+1<lines.length&&lines[i+1].includes('|')&&lines[i+1].trim()&&count<40){
            const row=cells(lines[++i]);rows+='<tr>'+headers.map((_,n)=>'<td>'+inline(row[n]??'—')+'</td>').join('')+'</tr>';count++;
          }
          html+='<div class="mr-table-wrap"><table><thead><tr>'+headers.map(h=>'<th scope="col">'+inline(h)+'</th>').join('')+'</tr></thead><tbody>'+rows+'</tbody></table></div>';continue;
        }
        const list=/^\s*(?:[-*]|\d+[.)、])\s+(.+)$/.exec(line);
        if(list){flush();const items=[list[1]];
          while(i+1<lines.length){const next=/^\s*(?:[-*]|\d+[.)、])\s+(.+)$/.exec(lines[i+1]);if(!next)break;items.push(next[1]);i++;}
          html+='<ul>'+items.map(item=>'<li>'+inline(item)+'</li>').join('')+'</ul>';continue;
        }
        paragraph.push(line);
      }
      flush();return html;
    }
    if(bodyOnly)return `<div class="mr-report mr-prose"><div class="mr-body">${markdown(report.markdown)}</div></div>`;
    const coverage=Array.isArray(research.coverageSummary)?research.coverageSummary.slice(0,8):[];
    const coverageHTML=coverage.length?`<details class="mr-coverage"><summary>本轮信息覆盖 <small>已取得、部分取得与未查询分别标注</small></summary><div>${coverage.map(item=>`<section><span>${esc(item.label)}</span><strong>${esc(item.status)}</strong><small>${esc(item.detail)}</small></section>`).join('')}</div></details>`:'';
    const attempts=Array.isArray(research.searchAttempts)?research.searchAttempts.slice(0,96):[];
    const attemptHTML=attempts.length?`<details><summary>查看检索过程（${attempts.length} 次）</summary><ol>${attempts.map(a=>`<li><b>${esc(a.source)} · ${esc({data:'已取得数据',empty:'未命中，已判断是否继续检索',error:'接口未完成'}[a.status]||a.status)}</b><p>${esc(a.query)}</p>${a.reason?`<small>${esc(a.reason)}</small>`:''}</li>`).join('')}</ol></details>`:'';
    const refs=sources.map(s=>`<li id="${prefix}-${s.id}"><b>[${esc(s.id)}] ${esc(s.provider)} · ${esc(s.query)}</b><small>获取于 ${esc(s.fetchedAt||'未提供')}</small>${(s.urls||[]).map(safeURL).filter(Boolean).slice(0,8).map((url,i)=>`<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">原文 ${i+1} ↗</a>`).join(' · ')}${[s.resultRef,s.metricResultRef].filter(ref=>typeof ref==='string'&&/^[A-Za-z0-9_-]{1,80}$/.test(ref)).map((ref,i)=>`<button type="button" class="btn" data-mr-result="${esc(ref)}">下载${i?'补查':''}完整结果</button>`).join('')}${s.resultRef?'<small>完整结果临时保留约 30 分钟；摘要用于阅读，未展示不代表来源未返回。</small>':''}<details><summary>查看此项查询依据${s.previewTruncated?'（节选）':''}</summary><pre>${esc(s.summary||'未提供摘要')}</pre>${(s.toolOutcomes||[]).length?`<ul>${s.toolOutcomes.map(o=>`<li>${esc(o.domain||'')} · ${esc(o.tool)}：${esc(o.status==='error'?(o.reason||'查询未完成'):'接口已返回')}</li>`).join('')}</ul>`:''}</details></li>`).join('');
    return `<article class="mr-report"><header><span class="mr-label">${report.synthesis==='model'?'财经研究 · 模型解读':'财经研究 · 数据与基础分析'}</span><h2>${esc(report.title)}</h2></header>${research.synthesisNotice?`<p class="mr-notice">${esc(research.synthesisNotice)}</p>`:''}${coverageHTML}<div class="mr-body">${markdown(report.markdown)}</div><footer><h3>参考来源</h3><p class="mr-source-count">依据本次 ${sources.length} 项查询返回的数据；获取时间与数据日期分别核对。</p><ol class="mr-sources">${refs}</ol>${attemptHTML}</footer></article>`;
  }
  window.TroposMarketReport={init,render,format:text=>render({report:{markdown:text,sources:[]}},{bodyOnly:true})};
})();
