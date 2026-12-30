const assert = require("node:assert/strict");
global.window=global;
// Isolated localStorage fallback, deliberately no IndexedDB available.
const vals=new Map();let refuseWrites=false;
global.localStorage={getItem:k=>vals.get(k)||null,setItem:(k,v)=>{if(refuseWrites)throw new Error("quota exceeded");vals.set(k,String(v));}};
require("../finance.js");require("../store.js");
const S=SubGuardStore;
(async()=>{
 const txn={txn_date:"2026-12-01",description:"QA fallback",merchant:"QA",amount_minor:9999999999999999999n,direction:"debit",currency:"EUR",category:"Other",reference:"",account_label:"QA"};
 await S.importDrafts([txn],{currency:"EUR"});await S.setCurrency("EUR");await S.setSubscriptionState("eur|qa","ignored","note");
 const raw=await S.exportBackup();
 assert.equal((await S.inspectBackup(raw)).transactions[0].amount_minor,"9999999999999999999");
 await assert.rejects(S.restoreBackup(raw),/empty local ledger/);
 await S.clearAllData();const before=Array.from(vals.entries());refuseWrites=true;
 await assert.rejects(S.restoreBackup(raw),/quota exceeded/);
 assert.deepEqual(Array.from(vals.entries()),before);
 refuseWrites=false;await S.restoreBackup(raw);
 assert.deepEqual(await S.inspectBackup(await S.exportBackup()),await S.inspectBackup(raw));
 const next=await S.importDrafts([{...txn,description:"QA new row"}],{currency:"EUR"});
 assert.equal(next.inserted_rows,1);assert.equal((await S.loadAllData()).transactions.length,2);
 console.log("PASS fallback recovery exact BigInt, nonempty refusal, quota rollback, new IDs");
})().catch(e=>{console.error(e);process.exitCode=1;});
