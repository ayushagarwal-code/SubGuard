const assert = require("node:assert/strict");
global.window = global;
require("fake-indexeddb/auto");
require("../finance.js");
require("../store.js");
const S = SubGuardStore, F = SubGuardFinance;
const row = {txn_date:"2026-12-01",description:"Synthetic recovery merchant",merchant:"Synthetic",amount_minor:12345n,direction:"debit",currency:"INR",category:"Other",reference:"qa",account_label:"QA checking"};
async function resign(obj) {obj.sha256=await F.sha256Hex(JSON.stringify(obj.payload));return JSON.stringify(obj);}
(async()=>{
  await S.importDrafts([row, {...row, currency:"USD"}, {...row, description:"Second purchase"}],{currency:"INR",account_label:"QA checking"});
  let initial=await S.loadAllData();
  await S.updateTransaction(initial.transactions[0].id,{account_label:"QA rewards",is_reimbursable:true,is_transfer:true});
  await S.setSubscriptionState("usd|synthetic","cancelled","QA state");
  await S.setCurrency("USD");
  const file=await S.exportBackup();
  const data=await S.inspectBackup(file);
  assert.equal(data.transactions.length,3);
  assert.equal(data.imports.length,1);
  assert.equal(data.currency,"USD");
  assert(data.transactions.some(t=>t.currency==="INR"));
  assert(data.transactions.some(t=>t.currency==="USD"));
  assert(data.transactions.some(t=>t.account_label==="QA rewards"&&t.is_reimbursable&&t.is_transfer&&t.transfer_locked));
  assert.deepEqual(data.sub_states.map(t=>t.status),["cancelled"]);
  await assert.rejects(S.restoreBackup(file),/empty local ledger/);
  assert.equal((await S.loadAllData()).transactions.length,3);
  let tamper=JSON.parse(file);tamper.payload.transactions[0].amount_minor="999999";
  await assert.rejects(S.inspectBackup(JSON.stringify(tamper)),/checksum mismatch/);
  let invalid=JSON.parse(file);invalid.payload.transactions[1].fingerprint=invalid.payload.transactions[0].fingerprint;
  await assert.rejects(S.inspectBackup(await resign(invalid)),/duplicate or invalid transaction/);
  invalid=JSON.parse(file);invalid.payload.transactions[0].txn_date="2026-02-30";
  await assert.rejects(S.inspectBackup(await resign(invalid)),/transaction date/);
  invalid=JSON.parse(file);invalid.payload.transactions[0].currency="AUD";
  await assert.rejects(S.inspectBackup(await resign(invalid)),/currency/);
  invalid=JSON.parse(file);invalid.payload.transactions[0].amount_minor="1.5";
  await assert.rejects(S.inspectBackup(await resign(invalid)),/exact amount/);
  await S.clearAllData();
  // A synchronous mid-write failure must abort the entire multi-store write.
  const originalAdd=IDBObjectStore.prototype.add;
  let writes=0;
  IDBObjectStore.prototype.add=function(...args){
    if(this.name==="transactions"&&++writes===2)throw new Error("injected write failure");
    return originalAdd.apply(this,args);
  };
  try {await assert.rejects(S.restoreBackup(file),/injected write failure|aborted/);}
  finally {IDBObjectStore.prototype.add=originalAdd;}
  let empty=await S.loadAllData();
  assert.equal(empty.transactions.length,0);assert.equal(empty.imports.length,0);assert.deepEqual(empty.subscriptionStates,{});
  const two=await Promise.allSettled([S.restoreBackup(file),S.restoreBackup(file)]);
  assert.equal(two.filter(r=>r.status==="fulfilled").length,1);
  assert.equal(two.filter(r=>r.status==="rejected").length,1);
  assert.deepEqual(await S.inspectBackup(await S.exportBackup()),data);
  // Subsequent import dedupe is unchanged for the unaltered transactions.
  const result=await S.importDrafts([row,{...row,currency:"USD"}],{currency:"INR"});
  assert.equal(result.duplicate_rows,2);
  console.log("PASS portable backup, exact currencies/flags, checksum/schema rejects, atomic failure rollback, concurrent empty-only restore, deduplication");
})().catch(e=>{console.error(e);process.exitCode=1;});
