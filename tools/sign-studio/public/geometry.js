// Points use photo-relative coordinates; aspect ratios use actual photo pixels.
export function fitArtwork(points,w,h,ratio){
 const cx=points.reduce((s,p)=>s+p[0],0)/4,cy=points.reduce((s,p)=>s+p[1],0)/4;
 let width=Math.hypot((points[1][0]-points[0][0])*w,(points[1][1]-points[0][1])*h);
 width=Math.min(width||w*.5,w*.9,h*.8*ratio);
 const rw=width/w,rh=width/ratio/h;
 const x=Math.max(rw/2,Math.min(1-rw/2,cx)),y=Math.max(rh/2,Math.min(1-rh/2,cy));
 return [[x-rw/2,y-rh/2],[x+rw/2,y-rh/2],[x+rw/2,y+rh/2],[x-rw/2,y+rh/2]];
}
export function resizeLocked(q,index,p,w,h){
 const anchor=q[(index+2)%4],start=q[index];
 const vx=(start[0]-anchor[0])*w,vy=(start[1]-anchor[1])*h;
 let k=Math.max(.05,((p[0]-anchor[0])*w*vx+(p[1]-anchor[1])*h*vy)/(vx*vx+vy*vy));
 for(const point of q)for(let axis=0;axis<2;axis++){
  const delta=point[axis]-anchor[axis];
  if(delta>0)k=Math.min(k,(1-anchor[axis])/delta);
  if(delta<0)k=Math.min(k,-anchor[axis]/delta);
 }
 return q.map(point=>point.map((v,axis)=>anchor[axis]+(v-anchor[axis])*k));
}
