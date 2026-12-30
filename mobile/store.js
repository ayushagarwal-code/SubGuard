"use strict";

/* SubGuard Mobile v1.2.4 — IndexedDB local persistence with clean localStorage fallback.
 * Stores BigInt minor units safely as decimal integer strings (zero float precision loss).
 */

(function () {
  var DB_NAME = "subguard_mobile_v1";
  var DB_VERSION = 1;
  var LS_KEY = "subguard_mobile_fallback_v1";
  var F = window.SubGuardFinance;

  var dbInstance = null;
  var useFallback = false;

  function serializeTxn(txn) {
    return {
      id: txn.id,
      fingerprint: txn.fingerprint,
      import_id: txn.import_id || 0,
      txn_date: txn.txn_date,
      description: txn.description,
      merchant: txn.merchant,
      amount_minor: F.toBigInt(txn.amount_minor).toString(),
      direction: txn.direction,
      currency: txn.currency,
      category: txn.category,
      category_locked: Boolean(txn.category_locked),
      reference: txn.reference || "",
      account_label: F.sanitizeAccountLabel(txn.account_label),
      is_reimbursable: Boolean(txn.is_reimbursable),
      is_transfer: Boolean(txn.is_transfer),
      transfer_locked: Boolean(txn.transfer_locked),
      created_at: txn.created_at,
    };
  }

  function hydrateTxn(raw) {
    return Object.assign({}, raw, {
      amount_minor: F.toBigInt(raw.amount_minor),
      category_locked: Boolean(raw.category_locked),
      account_label: F.sanitizeAccountLabel(raw.account_label),
      is_reimbursable: Boolean(raw.is_reimbursable),
      is_transfer: Boolean(raw.is_transfer),
      transfer_locked: Boolean(raw.transfer_locked),
    });
  }

  function readFallbackState() {
    var raw;
    try { raw = window.localStorage.getItem(LS_KEY); }
    catch (_err) { throw new Error("Local fallback storage is unavailable; nothing was overwritten."); }
    if (raw !== null) {
      try {
        var parsed = JSON.parse(raw);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed) ||
            !Array.isArray(parsed.transactions) || !Array.isArray(parsed.imports)) {
          throw new Error("Invalid fallback storage schema.");
        }
        return {
          nextTxnId: parsed.nextTxnId || 1,
          nextImportId: parsed.nextImportId || 1,
          transactions: parsed.transactions,
          imports: parsed.imports,
          subStates: parsed.subStates && typeof parsed.subStates === "object" ? parsed.subStates : {},
          settings: parsed.settings && typeof parsed.settings === "object" ? parsed.settings : {},
        };
      } catch (_err) {
        throw new Error("Local fallback data could not be read; existing data was preserved. Do not clear app data until recovered.");
      }
    }
    return {nextTxnId:1,nextImportId:1,transactions:[],imports:[],subStates:{},settings:{}};
  }

  function writeFallbackState(state) {
    window.localStorage.setItem(LS_KEY, JSON.stringify(state));
  }

  function openDb() {
    if (useFallback) return Promise.resolve(null);
    if (dbInstance) return Promise.resolve(dbInstance);
    if (typeof window === "undefined" || !("indexedDB" in window)) {
      useFallback = true;
      return Promise.resolve(null);
    }

    return new Promise(function (resolve) {
      try {
        var req = window.indexedDB.open(DB_NAME, DB_VERSION);
        req.onupgradeneeded = function (event) {
          var db = event.target.result;
          if (!db.objectStoreNames.contains("transactions")) {
            var txStore = db.createObjectStore("transactions", { keyPath: "id", autoIncrement: true });
            txStore.createIndex("fingerprint", "fingerprint", { unique: true });
            txStore.createIndex("txn_date", "txn_date", { unique: false });
          }
          if (!db.objectStoreNames.contains("imports")) {
            db.createObjectStore("imports", { keyPath: "id", autoIncrement: true });
          }
          if (!db.objectStoreNames.contains("sub_states")) {
            db.createObjectStore("sub_states", { keyPath: "merchant_key" });
          }
          if (!db.objectStoreNames.contains("settings")) {
            db.createObjectStore("settings", { keyPath: "key" });
          }
        };
        req.onsuccess = function (event) {
          dbInstance = event.target.result;
          dbInstance.onversionchange = function () {
            dbInstance.close();
            dbInstance = null;
          };
          resolve(dbInstance);
        };
        req.onerror = function () {
          useFallback = true;
          resolve(null);
        };
      } catch (_err) {
        useFallback = true;
        resolve(null);
      }
    });
  }

  function idbGetAll(storeName) {
    return openDb().then(function (db) {
      if (!db) return null;
      return new Promise(function (resolve, reject) {
        var tx = db.transaction(storeName, "readonly");
        var req = tx.objectStore(storeName).getAll();
        req.onsuccess = function () { resolve(req.result || []); };
        req.onerror = function () { reject(req.error); };
      });
    });
  }

  async function loadAllData() {
    var db = await openDb();
    if (!db) {
      var st = readFallbackState();
      var prefix = F.normalizeCurrencyCode(st.settings.currency || "INR").toLowerCase() + "|";
      var migrated = false;
      Object.keys(st.subStates).forEach(function(k) {
        if (!/^(?:inr|usd|eur|gbp)\|/.test(k)) {
          if (!st.subStates[prefix + k]) st.subStates[prefix + k] = st.subStates[k];
          delete st.subStates[k]; migrated = true;
        }
      });
      if (migrated) writeFallbackState(st);
      return {
        engine: "localStorage",
        currency: F.normalizeCurrencyCode(st.settings.currency || "INR"),
        transactions: st.transactions.map(hydrateTxn).sort(sortNewest),
        imports: st.imports.slice().sort(function (a, b) { return b.id - a.id; }),
        subscriptionStates: st.subStates,
      };
    }

    var txns = await idbGetAll("transactions");
    var imports = await idbGetAll("imports");
    var subRows = await idbGetAll("sub_states");
    var settingRows = await idbGetAll("settings");

    var settings = {};
    settingRows.forEach(function (r) { settings[r.key] = r.value; });
    var subStates = {};
    var legacy = subRows.filter(function(r) { return !/^(?:inr|usd|eur|gbp)\|/.test(r.merchant_key); });
    if (legacy.length) {
      var prefix = F.normalizeCurrencyCode(settings.currency || "INR").toLowerCase() + "|";
      await new Promise(function(resolve, reject) {
        var tx = db.transaction("sub_states", "readwrite"), store = tx.objectStore("sub_states");
        legacy.forEach(function(r) {
          var prevKey = r.merchant_key;
          r.merchant_key = prefix + prevKey;
          if (!subRows.some(function(other) { return other !== r && other.merchant_key === r.merchant_key; })) store.put(r);
          store.delete(prevKey);
        });
        tx.oncomplete = resolve; tx.onerror = function() { reject(tx.error); }; tx.onabort = function() { reject(tx.error); };
      });
    }
    subRows.forEach(function (r) {
      subStates[r.merchant_key] = { status: r.status, note: r.note || "", updated_at: r.updated_at || "" };
    });

    return {
      engine: "IndexedDB",
      currency: F.normalizeCurrencyCode(settings.currency || "INR"),
      transactions: txns.map(hydrateTxn).sort(sortNewest),
      imports: imports.slice().sort(function (a, b) { return b.id - a.id; }),
      subscriptionStates: subStates,
    };
  }

  function sortNewest(a, b) {
    if (a.txn_date !== b.txn_date) return a.txn_date > b.txn_date ? -1 : 1;
    return (b.id || 0) - (a.id || 0);
  }

  async function setSetting(key, value) {
    var db = await openDb();
    if (!db) {
      var st = readFallbackState();
      st.settings[key] = value;
      writeFallbackState(st);
      return;
    }
    return new Promise(function (resolve, reject) {
      var tx = db.transaction("settings", "readwrite");
      tx.objectStore("settings").put({ key: key, value: value });
      tx.oncomplete = function () { resolve(); };
      tx.onerror = function () { reject(tx.error); };
    });
  }

  async function setCurrency(currency) {
    var code = F.normalizeCurrencyCode(currency);
    await setSetting("currency", code);
    return code;
  }

  async function setSubscriptionState(merchantKey, status, note) {
    var safeKey = String(merchantKey || "").trim().toLowerCase();
    var safeStatus = status === "ignored" || status === "cancelled" ? status : "active";
    var entry = {
      merchant_key: safeKey,
      status: safeStatus,
      note: String(note || "").slice(0, 240),
      updated_at: new Date().toISOString(),
    };
    var db = await openDb();
    if (!db) {
      var st = readFallbackState();
      st.subStates[safeKey] = { status: entry.status, note: entry.note, updated_at: entry.updated_at };
      writeFallbackState(st);
      return entry;
    }
    return new Promise(function (resolve, reject) {
      var tx = db.transaction("sub_states", "readwrite");
      tx.objectStore("sub_states").put(entry);
      tx.oncomplete = function () { resolve(entry); };
      tx.onerror = function () { reject(tx.error); };
    });
  }

  async function importDrafts(drafts, meta) {
    var opts = meta || {};
    var safeName = String(opts.filename || "statement.csv").slice(0, 140);
    var fileType = String(opts.file_type || "csv");
    var currency = F.normalizeCurrencyCode(opts.currency || "INR");
    var skippedRows = Number(opts.skipped_rows || 0);
    var defaultAcct = F.sanitizeAccountLabel(opts.account_label);
    var nowIso = new Date().toISOString();

    /* Compute SHA-256 fingerprints asynchronously BEFORE opening IDB transaction. */
    var seen = new Map();
    var prepared = [];
    for (var i = 0; i < drafts.length; i += 1) {
      var d = drafts[i];
      var rowAcct = F.sanitizeAccountLabel(d.account_label || defaultAcct);
      var descNorm = String(d.description || "").trim().toLowerCase().replace(/\s+/g, " ");
      var minor = F.toBigInt(d.amount_minor);
      var sig = d.txn_date + "|" + minor.toString() + "|" + d.direction + "|" + descNorm + "|" + rowAcct.toLowerCase();
      var occ = seen.get(sig) || 0;
      seen.set(sig, occ + 1);
      var fp = await F.computeFingerprint(d.txn_date, minor, d.direction, d.description, occ, rowAcct);
      var rowCurr = F.normalizeCurrencyCode(d.currency, currency);
      var alternateFp = await F.sha256Hex("currency-v2|" + fp + "|" + rowCurr);
      var category = F.categorizeTransaction(d.merchant, d.description, d.direction);
      var isKwTrf = F.isSelfTransferNarration(d.merchant, d.description);
      prepared.push({
        fingerprint: fp,
        alternate_fingerprint: alternateFp,
        txn_date: d.txn_date,
        description: d.description,
        merchant: d.merchant,
        amount_minor: minor.toString(),
        direction: d.direction,
        currency: rowCurr,
        category: category,
        category_locked: false,
        reference: String(d.reference || "").slice(0, 120),
        account_label: rowAcct,
        is_reimbursable: Boolean(d.is_reimbursable),
        is_transfer: isKwTrf,
        transfer_locked: false,
        created_at: nowIso,
      });
    }

    var db = await openDb();
    if (!db) {
      var st = readFallbackState();
      var existingFps = new Map(st.transactions.map(function (t) { return [t.fingerprint, t.currency]; }));
      var impId = st.nextImportId++;
      var ins = 0;
      var dups = 0;
      for (var k = 0; k < prepared.length; k += 1) {
        var p = prepared[k];
        if ((existingFps.has(p.fingerprint) && existingFps.get(p.fingerprint) !== p.currency) ||
            existingFps.has(p.alternate_fingerprint)) p.fingerprint = p.alternate_fingerprint;
        delete p.alternate_fingerprint;
        if (existingFps.has(p.fingerprint)) {
          dups += 1;
          continue;
        }
        existingFps.set(p.fingerprint, p.currency);
        p.id = st.nextTxnId++;
        p.import_id = impId;
        st.transactions.push(p);
        ins += 1;
      }
      var rec = {
        id: impId,
        filename: safeName,
        file_type: fileType,
        currency: currency,
        account_label: defaultAcct,
        total_rows: prepared.length,
        inserted_rows: ins,
        duplicate_rows: dups,
        skipped_rows: skippedRows,
        imported_at: nowIso,
      };
      st.imports.push(rec);
      writeFallbackState(st);
      return rec;
    }

    /* IndexedDB transaction: check unique fingerprint index before insert */
    return new Promise(function (resolve, reject) {
      var tx = db.transaction(["transactions", "imports"], "readwrite");
      var impStore = tx.objectStore("imports");
      var txnStore = tx.objectStore("transactions");

      var impRecord = {
        filename: safeName,
        file_type: fileType,
        currency: currency,
        account_label: defaultAcct,
        total_rows: prepared.length,
        inserted_rows: 0,
        duplicate_rows: 0,
        skipped_rows: skippedRows,
        imported_at: nowIso,
      };

      var existingReq = txnStore.getAll();
      var existingSet;
      var inserted = 0;
      var duplicates = 0;

      existingReq.onsuccess = function () {
        existingSet = new Map(existingReq.result.map(function (r) { return [r.fingerprint, r.currency]; }));
        var impReq = impStore.add(impRecord);
        impReq.onsuccess = function () {
        var impId = impReq.result;
        impRecord.id = impId;
        for (var j = 0; j < prepared.length; j += 1) {
          var item = prepared[j];
          if ((existingSet.has(item.fingerprint) && existingSet.get(item.fingerprint) !== item.currency) ||
              existingSet.has(item.alternate_fingerprint)) item.fingerprint = item.alternate_fingerprint;
          delete item.alternate_fingerprint;
          if (existingSet.has(item.fingerprint)) {
            duplicates += 1;
            continue;
          }
          existingSet.set(item.fingerprint, item.currency);
          item.import_id = impId;
          txnStore.add(item);
          inserted += 1;
        }
        impRecord.inserted_rows = inserted;
        impRecord.duplicate_rows = duplicates;
        impStore.put(impRecord);
        };
      };

      tx.oncomplete = function () { resolve(impRecord); };
      tx.onabort = tx.onerror = function () { reject(tx.error || new Error("Import transaction aborted.")); };
    });
  }

  async function updateTransaction(txnId, patch) {
    var db = await openDb();
    if (!db) {
      var st = readFallbackState();
      var found = null;
      for (var i = 0; i < st.transactions.length; i += 1) {
        if (st.transactions[i].id === txnId) {
          var cur = st.transactions[i];
          if (patch.account_label !== undefined) cur.account_label = F.sanitizeAccountLabel(patch.account_label);
          if (patch.is_reimbursable !== undefined) cur.is_reimbursable = Boolean(patch.is_reimbursable);
          if (patch.is_transfer !== undefined) {
            cur.is_transfer = Boolean(patch.is_transfer);
            cur.transfer_locked = true;
          }
          found = hydrateTxn(cur);
          break;
        }
      }
      writeFallbackState(st);
      return found;
    }

    return new Promise(function (resolve, reject) {
      var tx = db.transaction("transactions", "readwrite");
      var store = tx.objectStore("transactions");
      var req = store.get(txnId);
      var resultRow = null;
      req.onsuccess = function () {
        var cur = req.result;
        if (!cur) return;
        if (patch.account_label !== undefined) cur.account_label = F.sanitizeAccountLabel(patch.account_label);
        if (patch.is_reimbursable !== undefined) cur.is_reimbursable = Boolean(patch.is_reimbursable);
        if (patch.is_transfer !== undefined) {
          cur.is_transfer = Boolean(patch.is_transfer);
          cur.transfer_locked = true;
        }
        store.put(cur);
        resultRow = hydrateTxn(cur);
      };
      tx.oncomplete = function () { resolve(resultRow); };
      tx.onerror = function () { reject(tx.error); };
    });
  }

  async function clearAllData() {
    var db = await openDb();
    if (!db) {
      var st = readFallbackState();
      st.nextTxnId = 1;
      st.nextImportId = 1;
      st.transactions = [];
      st.imports = [];
      st.subStates = {};
      writeFallbackState(st);
      return;
    }
    return new Promise(function (resolve, reject) {
      var tx = db.transaction(["transactions", "imports", "sub_states"], "readwrite");
      tx.objectStore("transactions").clear();
      tx.objectStore("imports").clear();
      tx.objectStore("sub_states").clear();
      tx.oncomplete = function () { resolve(); };
      tx.onerror = function () { reject(tx.error); };
    });
  }

  window.SubGuardStore = {
    loadAllData: loadAllData,
    setCurrency: setCurrency,
    setSetting: setSetting,
    setSubscriptionState: setSubscriptionState,
    importDrafts: importDrafts,
    updateTransaction: updateTransaction,
    clearAllData: clearAllData,
    serializeTxn: serializeTxn,
  };
})();
