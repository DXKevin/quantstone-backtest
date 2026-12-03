export function trashIcon(): SVGSVGElement {
  const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true");
  path.setAttribute("d", "M4 7h16M9 7V4h6v3m3 0-1 13H7L6 7m4 4v5m4-5v5");
  svg.append(path); return svg;
}

export function confirmDeletion(title: string, detail: string): Promise<boolean> {
  const dialog = document.createElement("dialog"), shell = document.createElement("div"), heading = document.createElement("h2"), message = document.createElement("p"), warning = document.createElement("p"), actions = document.createElement("div"), cancel = document.createElement("button"), confirm = document.createElement("button");
  dialog.className = "delete-confirm-dialog"; shell.className = "delete-confirm-shell"; actions.className = "dialog-actions";
  heading.textContent = title; message.textContent = detail; warning.className = "delete-confirm-warning"; warning.textContent = "此操作无法撤销。";
  cancel.type = "button"; cancel.className = "secondary"; cancel.textContent = "取消";
  confirm.type = "button"; confirm.className = "danger-button"; confirm.textContent = "确认删除";
  actions.append(cancel, confirm); shell.append(heading, message, warning, actions); dialog.append(shell); document.body.append(dialog);
  return new Promise(resolve => {
    const finish = (accepted: boolean) => { dialog.close(); dialog.remove(); resolve(accepted); };
    cancel.onclick = () => finish(false); confirm.onclick = () => finish(true);
    dialog.onclick = event => { if(event.target === dialog) finish(false); };
    dialog.oncancel = event => { event.preventDefault(); finish(false); };
    dialog.showModal(); cancel.focus();
  });
}
