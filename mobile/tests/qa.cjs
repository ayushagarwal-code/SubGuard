const assert=require("node:assert/strict");
global.window=global;require("../finance.js");
const F=SubGuardFinance;
const a={id:1,txn_date:"2026-12-01",merchant:"Store",description:"QA debit",currency:"INR",account_label:"Checking",direction:"debit",amount_minor:10000n,category:"Shopping"};
const b={...a,id:2,currency:"USD",account_label:"Card",direction:"credit",description:"QA credit"};
assert.equal(F.detectInternalTransferIndices([a,b]).size,0);
assert.equal(F.detectInternalTransferIndices([a,{...b,currency:"INR"}]).size,0);
assert.equal(F.detectInternalTransferIndices([{...a,reference:"test"},{...b,currency:"INR",reference:"test"}]).size,2);
const rows=[a,{...a,id:2,currency:"USD"}];
assert.equal(F.buildFullReport(rows,{currency:"INR"}).summary.total_spend_minor,10000n);
assert.equal(F.buildFullReport(rows,{currency:"USD"}).summary.total_spend_minor,10000n);
assert.throws(()=>F.parseAmountToMinor("1,2,3"));
const stressDebits=Array.from({length:2500},(_,i)=>({...a,id:i,description:"synthetic debit",reference:"ref-"+i}));
const stressCredits=stressDebits.map((d,i)=>({...d,id:i+2500,direction:"credit",account_label:"Other account",description:"synthetic credit"}));
assert.equal(F.detectInternalTransferIndices(stressDebits.concat(stressCredits)).size,5000);
console.log("SubGuard JS regression fixtures and 5,000-record transfer stress passed");
require("fake-indexeddb/auto");
require("../store.js");
(async () => {
  const result = await Promise.all([SubGuardStore.importDrafts([a],{filename:"sample.csv"}),SubGuardStore.importDrafts([a],{filename:"same.csv"})]);
  assert.equal(result.reduce((sum,r)=>sum+r.inserted_rows,0),1);
  assert.equal(result.reduce((sum,r)=>sum+r.duplicate_rows,0),1);
  assert.equal((await SubGuardStore.loadAllData()).transactions.length,1);
  console.log("PASS concurrent IndexedDB import deduplication");

  const first = {...a, description:"Coffee", reference:"TX1"};
  const second = {...first, reference:"TX2"};
  assert.equal((await SubGuardStore.importDrafts([first])).inserted_rows,1);
  assert.equal((await SubGuardStore.importDrafts([second])).inserted_rows,1);
  assert.equal((await SubGuardStore.importDrafts([second,first])).duplicate_rows,2);
  assert.equal((await SubGuardStore.importDrafts([{...first,account_label:"Other"}])).inserted_rows,1);
  assert.equal((await SubGuardStore.importDrafts([a])).unreferenced_duplicates,1);

  // Separate statement description for mixed-currency regression.
  const day="2026-02-01";
  const debit={...a,txn_date:day,description:"cross-currency synthetic",currency:"INR"};
  const usd={...debit,currency:"USD"};
  assert.equal((await SubGuardStore.importDrafts([debit],{currency:"INR"})).inserted_rows,1);
  assert.equal((await SubGuardStore.importDrafts([usd],{currency:"USD"})).inserted_rows,1);
  assert.equal((await SubGuardStore.importDrafts([usd],{currency:"USD"})).duplicate_rows,1);
  console.log("PASS distinct currencies retain distinct imported records");
})().catch(e=>{console.error(e);process.exitCode=1;});
