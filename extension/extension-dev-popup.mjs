const output=document.getElementById('dev-result');
const show=value=>{output.textContent=typeof value==='string'?value:JSON.stringify(value,null,2);};
for(const action of ['dev-enable','dev-disable','dev-status']){
  document.getElementById(action).addEventListener('click',async()=>{
    try{show(await chrome.runtime.sendMessage({action}));}
    catch{show('调试连接不可用，请检查已加载版本和本机 Host。');}
  });
}
document.getElementById('dev-poe-permission').addEventListener('click',async()=>{
  try{
    // Request only from an explicit click, never from a Native command.
    const granted=await chrome.permissions.request({origins:['https://poe.com/*']});
    show(granted?'已允许访问 Poe。连接和发送仍受本机测试授权限制。':'未授予 Poe 权限；版本检查和重载仍可使用。');
  }catch{show('未完成权限设置，请查看 Chrome 的权限提示。');}
});
