"use strict";

/* SubGuard Mobile v1.2.5 — IndexedDB local persistence with clean localStorage fallback.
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

  function referenceKey(row) {
    var ref = String(row.reference || "").trim().slice(0, 120);
    if (!ref) return "";
    return JSON.stringify(["reference-v1", row.txn_date, String(row.amount_minor), row.direction,
      row.currency, F.sanitizeAccountLabel(row.account_label).toLowerCase(), ref,
      String(row.description || "").trim().toLowerCase().replace(/\s+/g, " ")]);
  }

  // Include pre-upgrade records, whose stored fingerprints omit the bank ID.
  function makeMatcher(rows) {
    var refs = new Set(rows.map(referenceKey).filter(Boolean));
    var fps = new Map(rows.map(function (r) { return [r.fingerprint, r.currency]; }));
    return function (item) {
      var ref = referenceKey(item);
      if (!ref && ((fps.has(item.fingerprint) && fps.get(item.fingerprint) !== item.currency) ||
          fps.has(item.alternate_fingerprint))) item.fingerprint = item.alternate_fingerprint;
      delete item.alternate_fingerprint;
      if ((ref && refs.has(ref)) || fps.has(item.fingerprint)) return true;
      if (ref) refs.add(ref);
      fps.set(item.fingerprint, item.currency);
      return false;
    };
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
      var rowCurr = F.normalizeCurrencyCode(d.currency, currency);
      var reference = String(d.reference || "").trim().slice(0, 120);
      var fp, alternateFp = "";
      if (reference) {
        fp = await F.sha256Hex(referenceKey({reference: reference, account_label: rowAcct, description: d.description,
          amount_minor: minor, txn_date: d.txn_date, direction: d.direction, currency: rowCurr}));
      } else {
        var sig = JSON.stringify([d.txn_date, minor.toString(), d.direction, descNorm, rowAcct.toLowerCase(), rowCurr]);
        var occ = seen.get(sig) || 0;
        seen.set(sig, occ + 1);
        fp = await F.computeFingerprint(d.txn_date, minor, d.direction, d.description, occ, rowAcct);
        alternateFp = await F.sha256Hex("currency-v2|" + fp + "|" + rowCurr);
      }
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
        reference: reference,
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
      var duplicate = makeMatcher(st.transactions);
      var uncertain = 0;
      var impId = st.nextImportId++;
      var ins = 0;
      var dups = 0;
      for (var k = 0; k < prepared.length; k += 1) {
        var p = prepared[k];
        if (duplicate(p)) {
          dups += 1;
          if (!p.reference) uncertain++;
          continue;
        }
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
        unreferenced_duplicates: uncertain,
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
      var isDuplicate;
      var uncertainCount = 0;
      var inserted = 0;
      var duplicates = 0;

      existingReq.onsuccess = function () {
        isDuplicate = makeMatcher(existingReq.result);
        var impReq = impStore.add(impRecord);
        impReq.onsuccess = function () {
        var impId = impReq.result;
        impRecord.id = impId;
        for (var j = 0; j < prepared.length; j += 1) {
          var item = prepared[j];
          if (isDuplicate(item)) {
            duplicates += 1;
            if (!item.reference) uncertainCount++;
            continue;
          }
          item.import_id = impId;
          txnStore.add(item);
          inserted += 1;
        }
        impRecord.inserted_rows = inserted;
        impRecord.duplicate_rows = duplicates;
        impRecord.unreferenced_duplicates = uncertainCount;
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

  /* Portable local recovery. Export is a consistent read snapshot; restore is
     intentionally only into an empty ledger and is one atomic IDB transaction. */
  var BACKUP_SCHEMA = "subguard-mobile-backup/v1";
  var MAX_BACKUP_BYTES = 16 * 1024 * 1024;
  var MAX_BACKUP_ROWS = 20000;
  var BACKUP_STORES = ["transactions", "imports", "sub_states", "settings"];

  function backupInvalid(label) {
    throw new Error("Invalid backup: " + label + ". Existing data was not changed.");
  }

  function backupObject(value, label) {
    if (!value || typeof value !== "object" || Array.isArray(value)) backupInvalid(label);
  }

  function backupText(value, label, max, allowEmpty) {
    if (typeof value !== "string" || value.length > max || (!allowEmpty && !value.trim())) backupInvalid(label);
    return value;
  }

  function backupInt(value, label, min) {
    if (!Number.isSafeInteger(value) || value < min || value >= Number.MAX_SAFE_INTEGER - 1) backupInvalid(label);
    return value;
  }

  function backupCurrency(value) {
    if (!Object.prototype.hasOwnProperty.call(F.SUPPORTED_CURRENCIES, value)) backupInvalid("currency");
    return value;
  }

  function backupDate(value, label) {
    if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) backupInvalid(label);
    var date = new Date(value + "T00:00:00Z");
    if (Number.isNaN(date.valueOf()) || date.toISOString().slice(0, 10) !== value) backupInvalid(label);
    return value;
  }

  function backupBool(value, label) {
    if (typeof value !== "boolean") backupInvalid(label);
    return value;
  }

  function backupRows(rows, label) {
    if (!Array.isArray(rows) || rows.length > MAX_BACKUP_ROWS) backupInvalid(label + " count");
    return rows;
  }

  function validateBackupPayload(payload) {
    backupObject(payload, "payload");
    var importIds = new Set(), txnIds = new Set(), fingerprints = new Set(), stateKeys = new Set();
    var imports = backupRows(payload.imports, "imports").map(function (row) {
      backupObject(row, "import row");
      var id = backupInt(row.id, "import ID", 1);
      if (importIds.has(id)) backupInvalid("duplicate import ID");
      importIds.add(id);
      return {
        id: id,
        filename: backupText(row.filename, "filename", 140, false),
        file_type: backupText(row.file_type, "file type", 20, false),
        currency: backupCurrency(row.currency),
        account_label: backupText(row.account_label, "account", 60, false),
        total_rows: backupInt(row.total_rows, "total rows", 0),
        inserted_rows: backupInt(row.inserted_rows, "inserted rows", 0),
        duplicate_rows: backupInt(row.duplicate_rows, "duplicate rows", 0),
        skipped_rows: backupInt(row.skipped_rows, "skipped rows", 0),
        imported_at: backupText(row.imported_at, "import timestamp", 80, false),
      };
    });
    var transactions = backupRows(payload.transactions, "transactions").map(function (row) {
      backupObject(row, "transaction row");
      var id = backupInt(row.id, "transaction ID", 1);
      var fingerprint = backupText(row.fingerprint, "fingerprint", 64, false);
      if (!/^[0-9a-f]{64}$/.test(fingerprint) || txnIds.has(id) || fingerprints.has(fingerprint)) backupInvalid("duplicate or invalid transaction identity");
      txnIds.add(id); fingerprints.add(fingerprint);
      var impId = backupInt(row.import_id, "source import ID", 0);
      if (impId && !importIds.has(impId)) backupInvalid("unknown source import");
      var minor = backupText(row.amount_minor, "exact amount", 40, false);
      if (!/^(0|[1-9]\d{0,39})$/.test(minor)) backupInvalid("exact amount");
      if (row.direction !== "debit" && row.direction !== "credit") backupInvalid("direction");
      var account = backupText(row.account_label, "account", 60, false);
      if (F.sanitizeAccountLabel(account) !== account) backupInvalid("account");
      return {
        id: id, fingerprint: fingerprint, import_id: impId,
        txn_date: backupDate(row.txn_date, "transaction date"),
        description: backupText(row.description, "description", 20000, true),
        merchant: backupText(row.merchant, "merchant", 20000, true),
        amount_minor: minor, direction: row.direction, currency: backupCurrency(row.currency),
        category: backupText(row.category, "category", 120, false),
        category_locked: backupBool(row.category_locked, "category flag"),
        reference: backupText(row.reference, "reference", 120, true),
        account_label: account,
        is_reimbursable: backupBool(row.is_reimbursable, "reimbursement flag"),
        is_transfer: backupBool(row.is_transfer, "transfer flag"),
        transfer_locked: backupBool(row.transfer_locked, "transfer lock"),
        created_at: backupText(row.created_at, "creation timestamp", 80, false),
      };
    });
    var subStates = backupRows(payload.sub_states, "subscription states").map(function (row) {
      backupObject(row, "subscription state");
      var key = backupText(row.merchant_key, "subscription identity", 20000, false);
      if (!/^(?:inr|usd|eur|gbp)\|.+/.test(key) || stateKeys.has(key)) backupInvalid("subscription identity");
      if (["active", "ignored", "cancelled"].indexOf(row.status) === -1) backupInvalid("subscription status");
      stateKeys.add(key);
      return {merchant_key:key, status:row.status, note:backupText(row.note,"subscription note",240,true), updated_at:backupText(row.updated_at,"subscription timestamp",80,true)};
    });
    return {transactions:transactions, imports:imports, sub_states:subStates, currency:backupCurrency(payload.currency)};
  }

  /* Read all four stores on the same readonly transaction, not four snapshots. */
  async function backupSnapshot() {
    var db = await openDb();
    if (!db) {
      var st = readFallbackState();
      return {transactions:st.transactions,imports:st.imports,sub_states:Object.keys(st.subStates).map(function(key){return Object.assign({},st.subStates[key],{merchant_key:key});}),settings:Object.keys(st.settings).map(function(key){return {key:key,value:st.settings[key]};})};
    }
    return new Promise(function (resolve, reject) {
      var tx = db.transaction(BACKUP_STORES, "readonly"), result = {};
      BACKUP_STORES.forEach(function (name) {
        var req = tx.objectStore(name).getAll();
        req.onsuccess = function () {result[name] = req.result;};
      });
      tx.oncomplete = function(){resolve(result);};
      tx.onabort = tx.onerror = function(){reject(tx.error || new Error("Backup snapshot could not be read."));};
    });
  }

  async function exportBackup() {
    var source = await backupSnapshot();
    var setting = source.settings.find(function(row){return row.key === "currency";});
    var currency = F.normalizeCurrencyCode(setting ? setting.value : "INR");
    // Legacy unscoped subscription keys belonged to the then-active currency.
    var states = source.sub_states.filter(function(row){
      return /^(?:inr|usd|eur|gbp)\|/.test(row.merchant_key) || !source.sub_states.some(function(other){return other.merchant_key === currency.toLowerCase() + "|" + row.merchant_key;});
    }).map(function(row){
      return {merchant_key:/^(?:inr|usd|eur|gbp)\|/.test(row.merchant_key)?row.merchant_key:currency.toLowerCase()+"|"+row.merchant_key,status:row.status,note:row.note||"",updated_at:row.updated_at||""};
    });
    var payload = validateBackupPayload({transactions:source.transactions.map(serializeTxn),imports:source.imports,sub_states:states,currency:currency});
    var body = JSON.stringify(payload);
    var wrapper = JSON.stringify({schema:BACKUP_SCHEMA, payload:payload, sha256:await F.sha256Hex(body)});
    if (new TextEncoder().encode(wrapper).length > MAX_BACKUP_BYTES) throw new Error("Ledger exceeds the 16 MiB recovery file limit. No data was changed.");
    return wrapper;
  }

  async function inspectBackup(text) {
    if (typeof text !== "string" || new TextEncoder().encode(text).length > MAX_BACKUP_BYTES) backupInvalid("file size");
    var wrapper;
    try {wrapper=JSON.parse(text);} catch (_err){backupInvalid("malformed JSON");}
    backupObject(wrapper,"file");
    if (wrapper.schema !== BACKUP_SCHEMA || typeof wrapper.sha256 !== "string" || !/^[0-9a-f]{64}$/.test(wrapper.sha256)) backupInvalid("format or checksum");
    backupObject(wrapper.payload,"payload");
    if (await F.sha256Hex(JSON.stringify(wrapper.payload)) !== wrapper.sha256) backupInvalid("checksum mismatch");
    return validateBackupPayload(wrapper.payload);
  }

  async function restoreBackup(text) {
    var data = await inspectBackup(text), db = await openDb();
    var busyMessage = "Restore requires an empty local ledger (including import history and subscription choices). Existing data was not changed.";
    if (!db) {
      var st = readFallbackState();
      if (st.transactions.length || st.imports.length || Object.keys(st.subStates).length) throw new Error(busyMessage);
      var subStates = Object.create(null);
      data.sub_states.forEach(function(row){subStates[row.merchant_key]={status:row.status,note:row.note,updated_at:row.updated_at};});
      st.transactions = data.transactions; st.imports = data.imports; st.subStates = subStates;
      st.nextTxnId = Math.max(0,...data.transactions.map(function(row){return row.id;}))+1;
      st.nextImportId = Math.max(0,...data.imports.map(function(row){return row.id;}))+1;
      st.settings.currency = data.currency;
      writeFallbackState(st); // one storage operation, quota failure preserves original
      return data.transactions.length;
    }
    return new Promise(function(resolve,reject){
      var tx = db.transaction(BACKUP_STORES,"readwrite"), pending=3, occupied=false, failure;
      function fail(error){failure=error;tx.abort();}
      function checkComplete(){
        pending -= 1;
        if(pending) return;
        if(occupied){fail(new Error(busyMessage));return;}
        try {
          data.transactions.forEach(function(row){tx.objectStore("transactions").add(row);});
          data.imports.forEach(function(row){tx.objectStore("imports").add(row);});
          data.sub_states.forEach(function(row){tx.objectStore("sub_states").add(row);});
          tx.objectStore("settings").put({key:"currency",value:data.currency});
        } catch(err){fail(err);}
      }
      ["transactions","imports","sub_states"].forEach(function(name){
        var req=tx.objectStore(name).count();
        req.onsuccess=function(){occupied=occupied||req.result>0;checkComplete();};
      });
      tx.oncomplete=function(){resolve(data.transactions.length);};
      tx.onabort=tx.onerror=function(){reject(failure||tx.error||new Error("Recovery transaction aborted; existing data was preserved."));};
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
    exportBackup: exportBackup,
    inspectBackup: inspectBackup,
    restoreBackup: restoreBackup,
    MAX_BACKUP_BYTES: MAX_BACKUP_BYTES,
  };
})();
