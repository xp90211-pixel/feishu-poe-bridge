const saved=(await chrome.storage.local.get('dailyLastStatus')).dailyLastStatus;
document.querySelector('#state').textContent=JSON.stringify({
  version:chrome.runtime.getManifest().version,
  mode:'dedicated_headless',
  state:saved?.state??'NOT_STARTED',
  code:saved?.code??'DAILY_HEADLESS_NOT_STARTED',
},null,2);
