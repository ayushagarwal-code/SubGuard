const assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const path = require("node:path");
const root = path.join(__dirname, "..");
const listeners = {}, calls = [], currentCache = { match: async (req) => {calls.push("own match"); return {cached:true};}, addAll: async()=>{}, put: async()=>{} };
let skip = 0;
const self = {registration:{scope:"https://example.github.io/SubGuard/"}, addEventListener:(event, fn)=>listeners[event]=fn,
  skipWaiting:()=>{skip++;}, clients:{claim:()=>Promise.resolve()}};
const cachePrefix = "subguard-mobile-";
const caches={open: async name=>{assert.ok(name.startsWith(cachePrefix)); return currentCache;},
  keys:async()=>[cachePrefix+"old","unrelated-app-123"],delete: async key=>calls.push("deleted "+key),
  match:async()=>{throw new Error("global cache lookup forbidden");}};
const context={self,caches,URL,Response,Set,fetch:async()=>{throw Error("unexpected network");}};
vm.runInNewContext(fs.readFileSync(path.join(root,"sw.js"),"utf8"),context);
(async()=>{
 let result;
 listeners.install({waitUntil:p=>result=p}); await result; assert.equal(skip,0);
 listeners.activate({waitUntil:p=>result=p}); await result; assert.deepEqual(calls,["deleted "+cachePrefix+"old"]);
 listeners.fetch({request:{method:"GET",url:"https://example.github.io/OTHER/index.html"},respondWith:()=>{throw Error("other app touched");}});
 listeners.fetch({request:{method:"GET",url:"https://example.github.io/SubGuard/api/private"},respondWith:()=>{throw Error("private API cached");}});
 listeners.fetch({request:{method:"GET",url:"https://example.github.io/SubGuard/index.html"},respondWith:p=>result=p});
 assert.equal((await result).cached,true);
 listeners.message({data:{type:"OTHER"}}); assert.equal(skip,0);
 listeners.message({data:{type:"ACTIVATE_UPDATE"},source:{url:"https://example.github.io/OTHER/"}}); assert.equal(skip,0);
 listeners.message({data:{type:"ACTIVATE_UPDATE"},source:{url:"https://example.github.io/SubGuard/"}}); assert.equal(skip,1);
 const html = fs.readFileSync(path.join(root,"index.html"),"utf8");
 assert.ok(html.includes("https://github.com/ayushagarwal-code/SubGuard/releases/latest"));
 console.log("PASS app-scoped cache, safe activation, official update link");
})().catch(e=>{console.error(e);process.exitCode=1;});
