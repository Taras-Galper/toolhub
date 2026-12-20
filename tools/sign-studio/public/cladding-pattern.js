// Photo-normalized segments keep the same placement at every preview resolution.
export function cleanJoints(value){return Array.isArray(value)?value.filter(line=>Array.isArray(line)&&line.length===2&&line.every(p=>Array.isArray(p)&&p.length===2&&p.every(n=>typeof n==='number'&&Number.isFinite(n)&&n>=0&&n<=1))).slice(0,250).map(line=>line.map(p=>[...p])):[];}
export function hitJoint(lines,p,width,height,radius=14){
 let best=null,distance=radius;
 lines.forEach((line,index)=>line.forEach((q,end)=>{const d=Math.hypot((q[0]-p[0])*width,(q[1]-p[1])*height);if(d<distance){distance=d;best={index,end};}}));
 if(best)return best;
 lines.forEach(([a,b],index)=>{const ax=a[0]*width,ay=a[1]*height,dx=(b[0]-a[0])*width,dy=(b[1]-a[1])*height,t=Math.max(0,Math.min(1,((p[0]*width-ax)*dx+(p[1]*height-ay)*dy)/(dx*dx+dy*dy||1))),d=Math.hypot(p[0]*width-ax-t*dx,p[1]*height-ay-t*dy);if(d<distance){distance=d;best={index,end:null};}});
 return best;
}
export function moveJoint(line,dx,dy){const xs=line.map(p=>p[0]),ys=line.map(p=>p[1]);dx=Math.max(-Math.min(...xs),Math.min(1-Math.max(...xs),dx));dy=Math.max(-Math.min(...ys),Math.min(1-Math.max(...ys),dy));return line.map(([x,y])=>[x+dx,y+dy]);}
export function drawJoints(c,lines,width,height,{handles=false,selected=-1,draft=null}={}){
 c.save();c.lineCap='round';c.lineJoin='round';
 const stroke=(line,index)=>{const points=line.map(([x,y])=>[x*width,y*height]);c.beginPath();c.moveTo(...points[0]);c.lineTo(...points[1]);c.strokeStyle='#123c46';c.lineWidth=Math.max(3,width/420);c.stroke();c.strokeStyle=index===selected?'#ffdc71':'#38e6f2';c.lineWidth=Math.max(1.5,width/850);c.stroke();
 if(handles){for(const[x,y]of points){c.beginPath();c.arc(x,y,Math.max(4,width/230),0,Math.PI*2);c.fillStyle=index===selected?'#ffdc71':'#fff';c.fill();c.lineWidth=Math.max(1,width/1000);c.strokeStyle='#123c46';c.stroke();}c.font=`600 ${Math.max(12,width/105)}px Segoe UI`;c.lineWidth=3;c.strokeStyle='#123c46';c.strokeText(`J${index+1}`,points[0][0]+9,points[0][1]-10);c.fillStyle='#fff';c.fillText(`J${index+1}`,points[0][0]+9,points[0][1]-10);}};
 lines.forEach(stroke);if(draft)stroke(draft,lines.length);c.restore();
}
