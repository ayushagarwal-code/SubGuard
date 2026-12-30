const assert=require('node:assert/strict');global.window=global;
const key='subguard_mobile_fallback_v1';
let value='{corrupt synthetic data', writes=0;
global.localStorage={getItem:()=>value,setItem:()=>writes++};
require('../finance.js');require('../store.js');
(async()=>{
 await assert.rejects(SubGuardStore.loadAllData(),/preserved/);
 await assert.rejects(SubGuardStore.importDrafts([],{filename:'synthetic'}),/preserved/);
 assert.equal(writes,0);assert.equal(value,'{corrupt synthetic data');
 console.log('PASS corrupt fallback data is never overwritten');
})().catch(e=>{console.error(e);process.exitCode=1});
