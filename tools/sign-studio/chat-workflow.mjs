// Desktop chat helper: reads a prepared handoff or imports a generated image.
import {readFile} from 'node:fs/promises';
const root='http://127.0.0.1:'+(process.env.PORT||4317);
const [command,...args]=process.argv.slice(2);
const r=await fetch(root+'/api/chat-handoff');
const handoff=await r.json();if(!r.ok)throw Error(handoff.error);
if(command==='read'||!command)console.log(JSON.stringify(handoff,null,2));
else if(command==='import'){
 const [handoffId,file]=args;if(!handoffId||!file)throw Error('Usage: node chat-workflow.mjs import HANDOFF_ID IMAGE_PATH');
 const image='data:image/png;base64,'+(await readFile(file)).toString('base64');
 const res=await fetch(root+'/api/attach-generated-result',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({handoffId,image})});const result=await res.json();if(!res.ok)throw Error(result.error);console.log(JSON.stringify({projectId:result.id,revision:result.revision,resultId:result.renders.at(-1).id}));
}else throw Error('Use read or import');
