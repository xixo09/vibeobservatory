import { spawn, execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import net from 'node:net';
import { fileURLToPath } from 'node:url';
const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
// Refuse to attach to a user's existing server or debugging browser.
for (const port of [8799, 9338]) {
 await new Promise((resolve,reject)=>{
  const probe=net.createServer();probe.once('error',reject);
  probe.listen(port,'127.0.0.1',()=>probe.close(resolve));
 });
}
const root = fs.mkdtempSync(path.join(os.tmpdir(), 'observatory-browser-'));
const env = { ...process.env, PYTHONPATH: repo, HOME: root, USERPROFILE: root,
 OBSERVATORY_DATA_DIR: path.join(root,'demo','data'), OBSERVATORY_T3_DIR: path.join(root,'demo','t3'),
 CODEX_HOME: path.join(root,'codex'), CLAUDE_CONFIG_DIR: path.join(root,'claude'), OBSERVATORY_HOST:'127.0.0.1',
 OBSERVATORY_FRONTEND_DIR: process.env.OBSERVATORY_FRONTEND_DIR || path.join(repo,'frontend','dist'), OBSERVATORY_LOG_FILE:'0' };
delete env.OBSERVATORY_ACCESS_TOKEN;
const python = path.join(repo,'.venv','Scripts','python.exe');
execFileSync(python, [path.join(repo,'scripts','demo_data.py'), path.join(root,'demo')], {cwd:repo,env});
const server = spawn(python, ['-m','vibeobservatory','serve','--port','8799'], {cwd:repo,env,windowsHide:true,stdio:'ignore'});
const edgePath = process.env.OBSERVATORY_TEST_EDGE || path.join(process.env['ProgramFiles(x86)'], 'Microsoft','Edge','Application','msedge.exe');
const edge = spawn(edgePath, ['--headless=new','--disable-gpu','--no-first-run','--no-default-browser-check','--remote-debugging-port=9338',`--user-data-dir=${path.join(root,'edge')}`,'about:blank'], {windowsHide:true,stdio:'ignore'});
const delay = ms => new Promise(r=>setTimeout(r,ms));
let ws;
try {
 let tabs;
 for(let i=0;i<60;i++){ try { tabs=await (await fetch('http://127.0.0.1:9338/json')).json(); if(tabs.length && (await fetch('http://127.0.0.1:8799/healthz')).ok)break; } catch{} await delay(300); }
 ws = new WebSocket(tabs.find(t=>t.type==='page').webSocketDebuggerUrl);
 await new Promise((r,j)=>{ws.onopen=r;ws.onerror=j});
 let seq=0; const pending=new Map(); const errors=[]; let socketOpened=false;
 ws.onmessage=e=>{const m=JSON.parse(e.data);if(m.id){ const p=pending.get(m.id);pending.delete(m.id);m.error?p.reject(m.error):p.resolve(m.result); }
 if(m.method==='Runtime.exceptionThrown') errors.push(m.params.exceptionDetails);
 if(m.method==='Runtime.consoleAPICalled' && m.params.type==='error')errors.push(m.params.args);
 if(m.method==='Network.webSocketHandshakeResponseReceived')socketOpened=m.params.response.status===101;
 };
 const send=(method,params={})=>new Promise((resolve,reject)=>{const id=++seq;pending.set(id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));});
 const evaluate=async expression=>{const r=await send('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});if(r.exceptionDetails)throw Error(JSON.stringify(r.exceptionDetails));return r.result.value;};
 await send('Runtime.enable');await send('Network.enable');await send('Page.enable');
 for(const width of [1440,390]){
  await send('Emulation.setDeviceMetricsOverride',{width,height:1000,deviceScaleFactor:1,mobile:false});
  for(const view of ['','history','stats','settings']){
   await send('Page.navigate',{url:`http://127.0.0.1:8799/#/${view}`});await delay(1200);
   console.log(width,view||'fleet',await evaluate('document.querySelector("h1")?.textContent'), 'ws',socketOpened);
   if(!await evaluate('document.querySelector("#root")?.textContent.length > 100'))throw Error('blank page');
  }
 }
 await send('Page.navigate',{url:'http://127.0.0.1:8799/#/history'});await delay(900);
 await evaluate(`(async()=>{
 const original=window.fetch.bind(window);
 const seed=await (await original('/api/sessions?limit=1')).json();
 window.fetch=async (url,options)=>{
  const u=new URL(url,location.href), q=u.searchParams.get('q');
  if(u.pathname==='/api/sessions' && (q==='old' || q==='new')){
   await new Promise(r=>setTimeout(r,q==='old'?1200:20));
   return new Response(JSON.stringify({sessions:[{...seed.sessions[0],session_key:q,display_title:q==='old'?'OLD_RESULT':'NEW_RESULT'}]}),{status:200,headers:{'Content-Type':'application/json'}});
  } return original(url,options);
 };
 })()`);
 await evaluate(`document.querySelector('.filters input').focus()`);
 await send('Input.insertText',{text:'old'});await delay(400);
 await evaluate(`document.querySelector('.filters input').select()`);
 await send('Input.insertText',{text:'new'});await delay(1700);
 if(!await evaluate(`document.body.textContent.includes('NEW_RESULT') && !document.body.textContent.includes('OLD_RESULT')`))throw Error('stale filter response overwrote latest result');
 console.log('PASS: slow previous filter cannot replace current results');
 await send('Page.navigate',{url:'http://127.0.0.1:8799/#/agent/%'});await delay(700);
 if(!await evaluate('document.querySelector("#root")?.textContent.length > 100'))throw Error('malformed hash blank page');
 await send('Page.navigate',{url:'http://127.0.0.1:8799/#/'});await delay(900);
 console.log('badge geometry',await evaluate(`Array.from(document.querySelectorAll('.subcount,.subtoggle')).filter(e=>e.querySelector('i')).map(e=>{const i=e.querySelector('i'),r=document.createRange();r.selectNodeContents(e.lastChild);return {text:e.textContent,dotRight:i.getBoundingClientRect().right,textLeft:r.getBoundingClientRect().left}})`));
 if(!await evaluate(`Array.from(document.querySelectorAll('.subcount .pulse,.subtoggle .pulse')).every(e=>getComputedStyle(e).animationName==='blink' && getComputedStyle(e).boxShadow==='none')`))throw Error('badge halo overlaps count');
 await evaluate(`document.querySelector('.content').scrollTop=650`);
 const image=await send('Page.captureScreenshot',{format:'png'});
 fs.writeFileSync(path.join(os.tmpdir(),'observatory-fleet-390.png'),Buffer.from(image.data,'base64'));
 console.log('screenshot',path.join(os.tmpdir(),'observatory-fleet-390.png'));
 if(errors.length)throw Error(JSON.stringify(errors));if(!socketOpened)throw Error('WebSocket not connected');
 console.log('PASS: 8 views, malformed route, no console errors, WebSocket connected');
 await send('Browser.close');
} finally {
 if(ws)ws.close();server.kill();edge.kill();await delay(1000);
 fs.rmSync(root,{recursive:true,force:true,maxRetries:10,retryDelay:300});
}
