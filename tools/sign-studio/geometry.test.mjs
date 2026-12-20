import {test} from 'node:test';
import assert from 'node:assert/strict';
import {fitArtwork,resizeLocked} from './public/geometry.js';
const ratio=(q,w,h)=>(q[1][0]-q[0][0])*w/((q[3][1]-q[0][1])*h);
test('wide and tall artwork imports retain their source aspect on different photos',()=>{
 for(const [w,h] of [[1400,900],[900,1400]])for(const r of [6,.2,1]){
  const q=fitArtwork([[.25,.24],[.75,.24],[.75,.39],[.25,.39]],w,h,r);
  assert.ok(Math.abs(ratio(q,w,h)-r)<1e-9);
  assert.ok(q.flat().every(x=>x>=0&&x<=1));
 }
});
test('all four handles preserve proportions and the opposite corner while resizing',()=>{
 const q=fitArtwork([[.25,.24],[.75,.24],[.75,.39],[.25,.39]],1400,900,5);
 for(let i=0;i<4;i++)for(const target of [[.01,.01],[.99,.99],[.6,.2]]){
  const resized=resizeLocked(q,i,target,1400,900);
  assert.ok(Math.abs(ratio(resized,1400,900)-5)<1e-8);
  assert.deepEqual(resized[(i+2)%4],q[(i+2)%4]);
  assert.ok(resized.flat().every(x=>x>=-1e-9&&x<=1+1e-9));
 }
});
