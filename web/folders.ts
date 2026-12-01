/** Shared folder creation dialog for strategy and factor research. */
export function bindFolderCreation(buttonId:string, endpoint:string, refresh:()=>Promise<void>) {
 const trigger=document.getElementById(buttonId);if(!trigger)return;
 const dialog=document.createElement('dialog');dialog.className='folder-create-dialog';
 dialog.innerHTML='<form><h2>新建文件夹</h2><label>文件夹名称<input name="name" required maxlength="120" autocomplete="off" placeholder="例如：价量研究"></label><p role="alert" hidden></p><div class="folder-create-actions"><button type="button" class="secondary">取消</button><button type="submit" class="primary">创建</button></div></form>';
 document.body.append(dialog);const form=dialog.querySelector('form')!,input=dialog.querySelector('input')!,error=dialog.querySelector('p')!,submit=dialog.querySelector<HTMLButtonElement>('[type=submit]')!;
 trigger.onclick=()=>{form.reset();error.hidden=true;dialog.showModal();input.focus();};
 dialog.querySelector<HTMLButtonElement>('[type=button]')!.onclick=()=>dialog.close();
 form.onsubmit=async event=>{event.preventDefault();if(submit.disabled)return;const name=input.value.trim();if(!name){error.textContent='请输入文件夹名称';error.hidden=false;return;}submit.disabled=true;
 try{const response=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json','X-Quantstone-Client':'workbench'},body:JSON.stringify({name})});const data=await response.json();if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'创建失败');await refresh();dialog.close();}
 catch(reason){error.textContent=reason instanceof Error?reason.message:String(reason);error.hidden=false;}finally{submit.disabled=false;}};
}
