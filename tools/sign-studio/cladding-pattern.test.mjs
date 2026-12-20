import {test} from 'node:test';
import assert from 'node:assert/strict';
import {cleanJoints,hitJoint,moveJoint} from './public/cladding-pattern.js';
test('joint data excludes malformed and out-of-photo endpoints without mutating valid coordinates',()=>{
 const line=[[.2,.1],[.7,.8]],out=cleanJoints([line,[[0,0],[NaN,.2]],[[1.1,0],[0,0]],[[0,0],[0,'1']]]);
 assert.deepEqual(out,[line]);out[0][0][0]=.9;assert.equal(line[0][0],.2);assert.deepEqual(cleanJoints(null),[]);
});
test('joint hit targets account for displayed photo aspect ratio and prioritize endpoints',()=>{
 const lines=[[[.1,.2],[.9,.2]],[[.5,.1],[.5,.9]]];
 assert.deepEqual(hitJoint(lines,[.105,.205],1000,500),{index:0,end:0});
 assert.deepEqual(hitJoint(lines,[.35,.205],1000,500),{index:0,end:null});
 assert.equal(hitJoint(lines,[.35,.25],1000,500),null);
});
test('moving a joint against photo bounds preserves its direction and length',()=>{
 assert.deepEqual(moveJoint([[.2,.3],[.8,.5]],.6,-.8),[[.39999999999999997,0],[1,.2]]);
});
