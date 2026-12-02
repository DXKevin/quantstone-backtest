/** Lazy, bounded DOM for potentially very large diagnostic lists. */
export function warningDetails<T>(title:string, rows:readonly T[], format:(row:T)=>string, description='') {
    const details=document.createElement('details');
    details.className='warning-details';
    const summary=document.createElement('summary');
    summary.textContent=title;
    details.append(summary);
    let page=0, initialized=false;
    const size=50, pages=Math.max(1,Math.ceil(rows.length/size));
    const body=document.createElement('div'), list=document.createElement('div');
    list.className='warning-page-rows';
    const navigation=document.createElement('div');
    navigation.className='warning-pagination';
    const previous=document.createElement('button'), next=document.createElement('button'), status=document.createElement('span');
    previous.type=next.type='button';
    previous.textContent='上一页';next.textContent='下一页';
    status.setAttribute('aria-live','polite');
    const render=()=>{
        list.replaceChildren(...rows.slice(page*size,(page+1)*size).map(item=>{
            const row=document.createElement('div');row.textContent=format(item);return row;
        }));
        status.textContent=`第 ${page+1} / ${pages} 页 · 共 ${rows.length.toLocaleString()} 条`;
        previous.disabled=page===0;next.disabled=page===pages-1;
    };
    previous.onclick=()=>{if(page>0){page--;render();}};
    next.onclick=()=>{if(page<pages-1){page++;render();}};
    navigation.append(previous,status,next);
    details.addEventListener('toggle',()=>{
        if(!details.open||initialized)return;
        initialized=true;
        if(description){const note=document.createElement('p');note.textContent=description;body.append(note);}
        if(rows.length){body.append(navigation,list);render();}
        details.append(body);
    });
    return details;
}
