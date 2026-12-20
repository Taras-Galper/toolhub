import {test,after} from 'node:test';
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {mkdtemp,rm,readFile} from 'node:fs/promises';
import path from 'node:path';
import {promptFor} from './bundle.mjs';
const dir=await mkdtemp(path.join(import.meta.dirname,'.sign-studio-test-'));
const child=spawn(process.execPath,['server.mjs'],{cwd:import.meta.dirname,env:{...process.env,TOOLHUB_OUT:dir,PORT:'14317'},stdio:['ignore','pipe','pipe']});
await new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(Error('Server startup timeout')),10000);child.stdout.once('data',()=>{clearTimeout(timer);resolve();});child.on('error',reject);child.on('exit',code=>{if(code)reject(Error('Server exited '+code));});});
after(async()=>{child.kill();await new Promise(r=>child.exitCode!==null?r():child.once('exit',r));assert.ok(dir.startsWith(path.join(import.meta.dirname,'.sign-studio-test-')));await rm(dir,{recursive:true,force:true});});
const png='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aD1sAAAAASUVORK5CYII=';
test('scene changes and night lighting are passed to ChatGPT without contradictory preservation rules',()=>{
 const night=promptFor({settings:{sceneLighting:'Night',sceneNotes:'Add anthracite aluminum cladding and remove old sign',nightNotes:'Warm street lighting',light:'Warm halo'}});
 assert.match(night,/Add anthracite aluminum cladding and remove old sign/);assert.match(night,/Convert the scene to Night/);assert.match(night,/Warm street lighting/);assert.match(night,/Warm halo/);assert.match(night,/except the location changes explicitly requested/);assert.doesNotMatch(night,/Improve only/);
 const day=promptFor({settings:{sceneLighting:'Daylight',nightNotes:'SHOULD_NOT_APPLY'}});assert.doesNotMatch(day,/SHOULD_NOT_APPLY/);assert.match(day,/Night-specific instructions do not apply/);
});
test('signage generation prepares an empty background and explicitly forbids front-lit halo',()=>{const p=promptFor({settings:{light:'Face illuminated',sceneNotes:'White composite panels'}});assert.match(p,/DO NOT render the new sign/);assert.match(p,/White composite panels/);assert.match(p,/NO rear halo/);assert.match(p,/NO backlighting/);assert.match(p,/NO colored glow or light spill/);assert.match(p,/app will composite the original uploaded artwork/);});
test('façade instructions describe cladding, preserve openings, and omit new sign artwork',()=>{
 const p=promptFor({settings:{visualizationMode:'facade',facadeMaterial:'HPL panels',facadeFinish:'Oak grain',facadeLayout:'Vertical grid',panelWidth:600,panelHeight:2400,jointGap:10,facadeDetails:'Wrap the soffit and preserve window reveals',sceneLighting:'Night',nightNotes:'Add a concealed warm wall washer'}});
 assert.match(p,/HPL panels/);assert.match(p,/Oak grain/);assert.match(p,/600 mm/);assert.match(p,/2400 mm/);assert.match(p,/10 mm/);assert.match(p,/Wrap the soffit/);assert.match(p,/Convert the full scene to Night/);assert.match(p,/No sign artwork is required/);assert.match(p,/do not fill window or door openings/);assert.doesNotMatch(p,/Depth:|Raised letters|03-artwork/);
});
const call=async(url,body,extra={})=>{const r=await fetch('http://127.0.0.1:14317'+url,{method:body?'POST':'GET',headers:{'content-type':'application/json',...extra},body:body?JSON.stringify(body):undefined});return{status:r.status,data:await r.json()};};
test('personal app serves without API credentials',async()=>{const r=await fetch('http://127.0.0.1:14317/');assert.equal(r.status,200);const html=await r.text();assert.match(html,/Personal edition/);assert.match(html,/Save ChatGPT files/);assert.doesNotMatch(html,/Generate AI presentation/);assert.equal((await call('/api/status')).data.generation,'chatgpt-manual');assert.equal((await call('/api/jobs',{})).status,404);});
test('rejects cross-origin mutation',async()=>{assert.equal((await call('/api/projects',{}, {origin:'http://elsewhere.invalid'})).status,403);});
test('persists projects and prevents overwrites',async()=>{const p=(await call('/api/projects',{name:'Sign',photo:png,art:png,settings:{}})).data;const updates=await Promise.all(['one','two'].map(name=>call('/api/projects',{...p,name})));assert.deepEqual(updates.map(r=>r.status).sort(),[200,409]);assert.equal((await call('/api/projects/invalid')).status,400);assert.equal((await call('/api/projects',{name:'Bad',photo:'data:image/png;base64,AAAA',art:png})).status,400);});
test('exports a complete ChatGPT kit and imports a result without external calls',async()=>{
let p=(await call('/api/projects',{name:'Halo sign',photo:png,art:png,settings:{type:'Raised letters',material:'Brushed aluminum',width:2500,depth:40,light:'Warm halo',notes:'Preserve Hebrew lettering',keepProportions:true}})).data;
const prompt=(await call('/api/chatgpt-prompt',{projectId:p.id})).data.prompt;assert.match(prompt,/Brushed aluminum/);assert.match(prompt,/Warm halo/);assert.match(prompt,/Preserve Hebrew lettering/);
const response=await fetch('http://127.0.0.1:14317/api/chatgpt-export',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({projectId:p.id,revision:p.revision,base:png})});assert.equal(response.status,200);const data=Buffer.from(await response.arrayBuffer());const entries=new Map();let offset=0;while(data.readUInt32LE(offset)===0x04034b50){const length=data.readUInt32LE(offset+18),n=data.readUInt16LE(offset+26),extra=data.readUInt16LE(offset+28),start=offset+30+n+extra;const name=data.subarray(offset+30,offset+30+n).toString();entries.set(name,data.subarray(start,start+length));offset=start+length;}assert.deepEqual([...entries.keys()],['01-placement.png','02-location.png','03-artwork.png','04-prompt.txt','START-HERE.txt']);assert.deepEqual(entries.get('01-placement.png'),Buffer.from(png.split(',')[1],'base64'));assert.equal(entries.get('04-prompt.txt').toString(),prompt);assert.equal(data.readUInt32LE(offset),0x02014b50);assert.equal(data.readUInt32LE(data.length-22),0x06054b50);
const imported=await call('/api/import-result',{projectId:p.id,revision:p.revision,image:png});assert.equal(imported.status,200);p=imported.data;assert.equal(p.renders[0].source,'manual-import');assert.equal(p.renders[0].image,png);assert.equal(p.revision,2);assert.equal((await call('/api/projects/'+p.id)).data.renders.length,1);assert.equal((await call('/api/import-result',{projectId:p.id,revision:1,image:png})).status,409);
});
test('desktop handoff preserves reference images and attaches a result to its source revision',async()=>{
let p=(await call('/api/projects',{name:'Desktop render',photo:png,art:png,settings:{sceneLighting:'Night'}})).data;
const h=(await call('/api/chat-handoff',{projectId:p.id,revision:p.revision,base:png})).data;
assert.equal(h.projectId,p.id);assert.match(h.prompt,/Convert the scene to Night/);
assert.equal(h.renderPipeline,'background-plus-source-artwork');assert.deepEqual(Object.keys(h.generationImages),['location']);
for(const file of Object.values(h.images)){assert.ok(file.startsWith(dir));assert.deepEqual(await readFile(file),Buffer.from(png.split(',')[1],'base64'));}
assert.equal((await call('/api/chat-handoff')).data.id,h.id);
p=(await call('/api/projects',{...p,name:'Edited after preparation'})).data;
const result=await call('/api/attach-generated-result',{handoffId:h.id,image:png});assert.equal(result.status,200);assert.equal(result.data.name,p.name);assert.equal(result.data.renders[0].sourceRevision,h.revision);assert.equal(result.data.renders[0].source,'desktop-chat');assert.equal(result.data.revision,p.revision+1);
const render=result.data.renders[0];assert.equal(render.backgroundOnly,true);assert.equal(render.sourceArtwork,png);assert.equal(render.sourceSettings.sceneLighting,'Night');assert.match(render.sourceArtworkSha256,/^[0-9a-f]{64}$/);
assert.equal((await call('/api/save-composite',{projectId:p.id,renderId:render.id,image:png,sourceArtworkSha256:'wrong'})).status,409);
assert.equal((await call('/api/save-composite',{projectId:p.id,renderId:render.id,image:png,sourceArtworkSha256:render.sourceArtworkSha256})).status,200);
const saved=(await call('/api/projects/'+p.id)).data.renders[0];assert.equal(saved.artworkLocked,true);assert.equal(saved.backgroundImage,png);assert.equal(saved.compositeMethod,'source-image-projective-resampling');
assert.equal((await call('/api/attach-generated-result',{handoffId:'../bad',image:png})).status,400);
});
test('photo-only façade project saves, exports, and prepares a handoff without artwork',async()=>{
const created=await call('/api/projects',{name:'Façade test',photo:png,settings:{visualizationMode:'facade',facadeMaterial:'Fibre cement panels',facadeFinish:'Warm white',sceneLighting:'Daylight'}});assert.equal(created.status,200);const p=created.data;assert.equal(p.art,'');
const loaded=(await call('/api/projects/'+p.id)).data;assert.equal(loaded.settings.visualizationMode,'facade');assert.equal((await call('/api/projects')).data.find(x=>x.id===p.id).kind,'facade');
const h=(await call('/api/chat-handoff',{projectId:p.id,revision:p.revision,base:png})).data;assert.equal(h.visualizationMode,'facade');assert.deepEqual(Object.keys(h.images),['placement','location']);assert.match(h.prompt,/Fibre cement panels/);
const response=await fetch('http://127.0.0.1:14317/api/chatgpt-export',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({projectId:p.id,revision:p.revision,base:png})});assert.equal(response.status,200);const zip=Buffer.from(await response.arrayBuffer());assert.ok(zip.includes(Buffer.from('01-placement.png')));assert.ok(zip.includes(Buffer.from('02-location.png')));assert.ok(!zip.includes(Buffer.from('03-artwork.png')));
assert.equal((await call('/api/projects',{name:'Sign without artwork',photo:png,settings:{visualizationMode:'signage'}})).status,400);
});

test('custom cladding joints travel with signage and façade handoffs, prompts and ZIPs',async()=>{
 for(const visualizationMode of ['signage','facade']){
 const settings={visualizationMode,claddingJoints:[[[.2,.3],[.7,.35]],[[.45,.2],[.46,.6]]],claddingPatternEnabled:true};
 const p=(await call('/api/projects',{name:'Custom panel layout',photo:png,art:visualizationMode==='signage'?png:undefined,settings})).data;
 assert.deepEqual((await call('/api/projects/'+p.id)).data.settings.claddingJoints,settings.claddingJoints);
 assert.equal((await call('/api/chat-handoff',{projectId:p.id,revision:p.revision,base:png})).status,400);
 const prepared=await call('/api/chat-handoff',{projectId:p.id,revision:p.revision,base:png,pattern:png});assert.equal(prepared.status,200);
 const h=prepared.data;assert.match(h.prompt,/2 cyan joint segments/);assert.match(h.prompt,/J1: \(20.00, 30.00\) to \(70.00, 35.00\)/);assert.match(h.prompt,/take priority over/);assert.equal(h.generationImages.pattern,h.images.pattern);assert.deepEqual(await readFile(h.images.pattern),Buffer.from(png.split(',')[1],'base64'));
 if(visualizationMode==='signage')assert.deepEqual(Object.keys(h.generationImages),['location','pattern']);
 const response=await fetch('http://127.0.0.1:14317/api/chatgpt-export',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({projectId:p.id,revision:p.revision,base:png,pattern:png})});assert.equal(response.status,200);const zip=Buffer.from(await response.arrayBuffer());assert.ok(zip.includes(Buffer.from('05-cladding-pattern.png')));
 const disabled=promptFor({settings:{...settings,claddingPatternEnabled:false}});assert.doesNotMatch(disabled,/CUSTOM CLADDING JOINT GUIDE|J1:/);
 }
 assert.equal((await fetch('http://127.0.0.1:14317/cladding-pattern.js')).status,200);
});

test('ToolHub saves PNG exports and imported results under TOOLHUB_OUT',async()=>{
 const saved=await call('/api/export-png',{image:png,name:'../panel/night:scene'});assert.equal(saved.status,200);assert.ok(saved.data.path.startsWith(path.join(dir,'results')+path.sep));assert.match(saved.data.filename,/\.png$/);assert.equal(path.basename(saved.data.path),saved.data.filename);assert.deepEqual(await readFile(saved.data.path),Buffer.from(png.split(',')[1],'base64'));
 assert.equal((await call('/api/export-png',{image:'invalid',name:'bad'})).status,400);
 const p=(await call('/api/projects',{name:'ToolHub export',photo:png,art:png,settings:{}})).data;
 const imported=await call('/api/import-result',{projectId:p.id,revision:p.revision,image:png});assert.equal(imported.status,200);const render=imported.data.renders.at(-1);assert.deepEqual(await readFile(path.join(dir,'results',render.id+'.png')),Buffer.from(png.split(',')[1],'base64'));
 const exported=await fetch('http://127.0.0.1:14317/api/chatgpt-export',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({projectId:p.id,revision:imported.data.revision,base:png})});assert.equal(exported.status,200);const filename=exported.headers.get('X-ToolHub-Result');assert.match(filename,/^Sign-Studio-ChatGPT-[0-9a-f-]+\.zip$/);assert.deepEqual(await readFile(path.join(dir,'results',filename)),Buffer.from(await exported.arrayBuffer()));
});
