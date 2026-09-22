document.getElementById('permission').addEventListener('click',async()=>{
  try{const granted=await chrome.permissions.request({origins:['https://poe.com/*']});
    document.getElementById('result').textContent=granted?'已授予此候选访问 Poe 的权限；尚未连接业务。':'尚未授予。';
  }catch{document.getElementById('result').textContent='POE_PERMISSION_UNCONFIRMED';}
});
document.getElementById('status').addEventListener('click',async()=>{
  const saved=(await chrome.storage.local.get('headlessLabRun')).headlessLabRun;
  document.getElementById('result').textContent=JSON.stringify(saved??{state:'NOT_RUN',mode:'isolated_probe'},null,2);
});
