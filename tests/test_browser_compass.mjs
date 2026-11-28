// Exercise the same conversion and diagnostics code served to the phone.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const html=readFileSync(new URL('../tools/web/phone_share.html',import.meta.url),'utf8');
const elements=new Map();
const context=vm.createContext({
  location:{hash:''}, history:{replaceState(){}}, screen:{orientation:{angle:0,addEventListener(){}}},
  document:{querySelector(id){if(!elements.has(id)) elements.set(id,{});return elements.get(id)}},
  window:{addEventListener(){}},DeviceOrientationEvent:{requestPermission:async absolute=>absolute?'denied':'granted'}
});
vm.runInContext(html.match(/<script>([\s\S]*?)<\/script>/)[1],context);
function derive(alpha,angle=0,overrides={}){
  context.event={type:'deviceorientationabsolute',absolute:true,alpha,beta:0,gamma:0,...overrides};
  context.angle=angle;
  return vm.runInContext('derive(event,angle)',context);
}
for(const angle of [0,90,180,270,-90]){
  for(const alpha of [0,90,180,270,359,1]){
    const delta=derive(alpha,angle).degrees-(angle-alpha+720)%360;
    assert.ok(Math.abs(((delta+540)%360)-180)<1e-9);
  }
}
assert.match(derive(5,0,{absolute:false}).why,/relative rotation only/);
for(const bad of [{alpha:null},{beta:null},{gamma:undefined},{beta:50}]){
  assert.ok(derive(0,0,bad).why);
}
assert.equal(derive(null,0,{webkitCompassHeading:15}).degrees,15);
assert.ok(derive(null,0,{webkitCompassHeading:15,webkitCompassAccuracy:-1}).why);
assert.ok(derive(0,undefined,{gamma:90}).why);
await vm.runInContext('compass.onclick()',context);
assert.match(elements.get('#diag').textContent,/permission denied/);
console.log('PASS orientation conversion, metadata fallback, relative rejection, permission denial');
