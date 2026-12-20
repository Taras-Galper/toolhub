// Deterministic image placement. No fonts, image synthesis, blur or color edits.
export function projectiveMap(from,to){const a=[],b=[];from.forEach(([u,v],i)=>{const[x,y]=to[i];a.push([u,v,1,0,0,0,-u*x,-v*x]);b.push(x);a.push([0,0,0,u,v,1,-u*y,-v*y]);b.push(y);});for(let i=0;i<8;i++){let k=i;for(let j=i+1;j<8;j++)if(Math.abs(a[j][i])>Math.abs(a[k][i]))k=j;[a[i],a[k]]=[a[k],a[i]];[b[i],b[k]]=[b[k],b[i]];const d=a[i][i];if(Math.abs(d)<1e-12)return null;for(let j=i;j<8;j++)a[i][j]/=d;b[i]/=d;for(let k=0;k<8;k++){if(k===i)continue;const f=a[k][i];for(let j=i;j<8;j++)a[k][j]-=f*a[i][j];b[k]-=f*b[i];}}return(u,v)=>{const d=b[6]*u+b[7]*v+1;return[(b[0]*u+b[1]*v+b[2])/d,(b[3]*u+b[4]*v+b[5])/d];};}
export function placementQuad(settings,w,h){const p=settings.points||settings.signPoints||[[.25,.24],[.75,.24],[.75,.39],[.25,.39]],cx=p.reduce((s,p)=>s+p[0],0)/4,cy=p.reduce((s,p)=>s+p[1],0)/4,k=Number(settings.scale||100)/100;return p.map(([x,y])=>[(cx+(x-cx)*k)*w,(cy+(y-cy)*k)*h]);}
export function isFoliage(r,g,b){return g>r*1.06&&g>b*1.08&&g-r>5&&g<185;}
export function rasterize(source,sw,sh,w,h,quad,background=null,protectFoliage=false){
 const result=new Uint8ClampedArray(w*h*4),map=projectiveMap(quad,[[0,0],[1,0],[1,1],[0,1]]);if(!map)return result;
 const left=Math.max(0,Math.floor(Math.min(...quad.map(p=>p[0])))),right=Math.min(w,Math.ceil(Math.max(...quad.map(p=>p[0])))),top=Math.max(0,Math.floor(Math.min(...quad.map(p=>p[1])))),bottom=Math.min(h,Math.ceil(Math.max(...quad.map(p=>p[1]))));
 for(let y=top;y<bottom;y++)for(let x=left;x<right;x++){const[u,v]=map(x+.5,y+.5);if(u<0||u>1||v<0||v>1)continue;const out=(y*w+x)*4;if(background&&protectFoliage&&isFoliage(background[out],background[out+1],background[out+2]))continue;
 const sx=u*sw-.5,sy=v*sh-.5,x0=Math.floor(sx),y0=Math.floor(sy),fx=sx-x0,fy=sy-y0;let alpha=0,red=0,green=0,blue=0;
 for(let yy=0;yy<2;yy++)for(let xx=0;xx<2;xx++){const px=x0+xx,py=y0+yy;if(px<0||px>=sw||py<0||py>=sh)continue;const i=(py*sw+px)*4,weight=(xx?fx:1-fx)*(yy?fy:1-fy),a=source[i+3]/255*weight;alpha+=a;red+=source[i]*a;green+=source[i+1]*a;blue+=source[i+2]*a;}
 if(alpha){result[out]=red/alpha;result[out+1]=green/alpha;result[out+2]=blue/alpha;result[out+3]=alpha*255;}
 }return result;
}
export async function compositeArtwork(background,artwork,settings){
 const canvas=document.createElement('canvas');canvas.width=background.width;canvas.height=background.height;const c=canvas.getContext('2d',{willReadFrequently:true});c.drawImage(background,0,0);
 const src=document.createElement('canvas');src.width=artwork.width;src.height=artwork.height;const sc=src.getContext('2d',{willReadFrequently:true});sc.drawImage(artwork,0,0);
 const pixels=rasterize(sc.getImageData(0,0,src.width,src.height).data,src.width,src.height,canvas.width,canvas.height,placementQuad(settings,canvas.width,canvas.height),c.getImageData(0,0,canvas.width,canvas.height).data,settings.protectFoliage!==false);
 const layer=document.createElement('canvas');layer.width=canvas.width;layer.height=canvas.height;layer.getContext('2d').putImageData(new ImageData(pixels,canvas.width,canvas.height),0,0);
 // Approximate solid returns are repeated source silhouettes, never generated shapes.
 const sign=document.createElement('canvas');sign.width=canvas.width;sign.height=canvas.height;const signContext=sign.getContext('2d',{willReadFrequently:true}),q=placementQuad(settings,canvas.width,canvas.height),faceWidth=Math.hypot(q[1][0]-q[0][0],q[1][1]-q[0][1]);
 const depth=settings.type==='Flat panel'?0:Math.min(12,Math.max(0,Number(settings.depth)||0)/Math.max(1,Number(settings.width)||2000)*faceWidth);
 if(depth>0){signContext.save();signContext.filter='brightness(.42)';for(let d=depth;d>0;d-=.5)signContext.drawImage(layer,d*.75,d*.45);signContext.restore();}
 signContext.drawImage(layer,0,0);
 if(settings.protectFoliage!==false){const bg=c.getImageData(0,0,canvas.width,canvas.height).data,im=signContext.getImageData(0,0,canvas.width,canvas.height);for(let i=0;i<im.data.length;i+=4)if(im.data[i+3]&&isFoliage(bg[i],bg[i+1],bg[i+2]))im.data[i+3]=0;signContext.putImageData(im,0,0);}
 // Front illumination keeps the source-colored face only. It never creates rear glow.
 if(['Warm halo','Cool halo'].includes(settings.light)){c.save();c.filter=`drop-shadow(0 0 5px ${settings.light==='Warm halo'?'#ffe5b4':'#def6ff'})`;c.drawImage(layer,0,0);c.restore();}
 c.drawImage(sign,0,0);return canvas.toDataURL('image/png');
}
