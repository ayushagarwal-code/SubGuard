"use strict";

/* SubGuard Mobile v1.2.5 — Exact BigInt minor-unit finance engine (zero binary float).
 * Exposes window.SubGuardFinance with pure browser JS accounting, smart CSV parsing,
 * UPI/brand normalization, SHA-256 deduplication, renewals, anomalies, and safe exports.
 */

(function () {
  var SUPPORTED_CURRENCIES = {
    INR: "₹",
    USD: "$",
    EUR: "€",
    GBP: "£",
  };

  var CURRENCY_LABELS = {
    INR: "₹ INR",
    USD: "$ USD",
    EUR: "€ EUR",
    GBP: "£ GBP",
  };

  var CURRENCY_SYMBOL_TO_CODE = {
    "₹": "INR",
    "rs.": "INR",
    rs: "INR",
    inr: "INR",
    $: "USD",
    "us$": "USD",
    usd: "USD",
    "€": "EUR",
    eur: "EUR",
    "£": "GBP",
    gbp: "GBP",
  };

  var DEFAULT_ACCOUNT_LABEL = "Main Account";

  var DEFAULT_CATEGORIES = [
    "Food & Dining",
    "Subscriptions",
    "Shopping",
    "Bills & Utilities",
    "Travel & Transport",
    "Health",
    "Entertainment",
    "Transfers",
    "Income",
    "Other",
  ];

  var CATEGORY_SLUGS = {
    "Bills & Utilities": "bills",
    Subscriptions: "subs",
    Shopping: "shopping",
    "Food & Dining": "food",
    "Travel & Transport": "travel",
    Entertainment: "entertainment",
    Health: "health",
    Transfers: "transfers",
    Income: "income",
    Other: "other",
  };

  var SELF_TRANSFER_KEYWORDS = [
    "self transfer",
    "internal transfer",
    "own account",
    "own a/c",
    "to own acc",
    "from own acc",
    "transfer to savings",
    "transfer from savings",
    "transfer to checking",
    "transfer from checking",
    "transfer to main",
    "transfer from main",
    "account transfer",
    "savings sweep",
    "sweep to fd",
    "sweep from fd",
    "moved to savings",
    "moved from savings",
  ];

  var DANGEROUS_CSV_PREFIXES = ["=", "+", "-", "@", "\t", "\r"];

  /* ------------------------------------------------------------------------
   * Exact BigInt Money Math
   * ------------------------------------------------------------------------ */

  function toBigInt(value) {
    if (typeof value === "bigint") return value;
    if (typeof value === "string") {
      var trimmed = value.trim();
      if (/^-?\d+$/.test(trimmed)) return BigInt(trimmed);
      throw new Error("Invalid integer minor-unit string: " + value);
    }
    if (typeof value === "number" && Number.isInteger(value) && Number.isSafeInteger(value)) {
      return BigInt(value);
    }
    throw new Error("Expected BigInt or integer minor-unit string");
  }

  function absBigInt(v) {
    return v < 0n ? -v : v;
  }

  function roundDivBigInt(num, den) {
    var n = toBigInt(num);
    var d = toBigInt(den);
    if (d === 0n) return 0n;
    var neg = (n < 0n) !== (d < 0n);
    var a = absBigInt(n);
    var b = absBigInt(d);
    var q = a / b;
    var r = a % b;
    var rounded = r * 2n >= b ? q + 1n : q;
    return neg && rounded !== 0n ? -rounded : rounded;
  }

  function normalizeCurrencyCode(raw, fallback) {
    var fb = fallback && SUPPORTED_CURRENCIES[fallback] ? fallback : "INR";
    if (!raw) return fb;
    var cleaned = String(raw).trim();
    var upper = cleaned.toUpperCase();
    if (SUPPORTED_CURRENCIES[upper]) return upper;
    var lower = cleaned.toLowerCase();
    if (CURRENCY_SYMBOL_TO_CODE[lower]) return CURRENCY_SYMBOL_TO_CODE[lower];
    var keys = Object.keys(CURRENCY_SYMBOL_TO_CODE);
    for (var i = 0; i < keys.length; i += 1) {
      if (lower.indexOf(keys[i]) !== -1) return CURRENCY_SYMBOL_TO_CODE[keys[i]];
    }
    return fb;
  }

  function detectCurrencyFromText(text, fallback) {
    var fb = typeof fallback === "string" ? fallback : "INR";
    if (!text) return fb;
    var s = String(text);
    if (s.indexOf("₹") !== -1) return "INR";
    if (s.indexOf("€") !== -1) return "EUR";
    if (s.indexOf("£") !== -1) return "GBP";
    if (s.indexOf("$") !== -1) return "USD";
    var low = s.toLowerCase();
    if (/\binr\b/.test(low) || low.indexOf("rs.") !== -1) return "INR";
    if (/\busd\b/.test(low)) return "USD";
    if (/\beur\b/.test(low)) return "EUR";
    if (/\bgbp\b/.test(low)) return "GBP";
    return fb;
  }

  function parseAmountToMinor(raw) {
    if (typeof raw === "boolean" || raw === null || raw === undefined) {
      throw new Error("Invalid monetary amount");
    }
    if (typeof raw === "bigint") {
      return { minor: absBigInt(raw) * 100n, isNegative: raw < 0n, drcrHint: null };
    }
    var text = String(raw).trim();
    if (
      !text ||
      text === "-" ||
      text === "--" ||
      text === "N/A" ||
      text === "n/a" ||
      text === "nil" ||
      text === "NIL" ||
      text === "null" ||
      text === "NULL"
    ) {
      throw new Error("Empty or placeholder amount");
    }

    text = text
      .replace(/\u2212/g, "-")
      .replace(/\u2013/g, "-")
      .replace(/[\u00a0\u202f]/g, "")
      .trim();

    var drcrHint = null;
    if (/\b(?:DR|DEBIT)\.?$/i.test(text)) {
      drcrHint = "debit";
      text = text.replace(/\b(?:DR|DEBIT)\.?$/i, "").trim();
    } else if (/\b(?:CR|CREDIT)\.?$/i.test(text)) {
      drcrHint = "credit";
      text = text.replace(/\b(?:CR|CREDIT)\.?$/i, "").trim();
    }

    var isNegative = false;
    if (text.charAt(0) === "(" && text.charAt(text.length - 1) === ")") {
      isNegative = true;
      text = text.slice(1, -1).trim();
    }

    text = text.replace(
      /(?<![A-Za-z])(?:US\$|Rs\.?|INR|USD|EUR|GBP)(?![A-Za-z])/gi,
      ""
    );
    text = text.replace(/[₹$€£]/g, "").replace(/\s+/g, "").trim();
    if (!text) throw new Error("No numeric value found");

    if (text.endsWith("-") && !text.startsWith("-")) {
      isNegative = true;
      text = text.slice(0, -1);
    } else if (text.endsWith("+") && !text.startsWith("+")) {
      text = text.slice(0, -1);
    }
    if (text.startsWith("-")) {
      isNegative = true;
      text = text.slice(1);
    } else if (text.startsWith("+")) {
      text = text.slice(1);
    }

    if (!/^[\d.,]+$/.test(text)) {
      throw new Error("Unrecognized monetary format: " + raw);
    }

    var grouping = /^(?:\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})*,\d{3})$/;
    if (text.includes(",") && text.includes(".")) {
      var whole = text.slice(0, Math.max(text.lastIndexOf(","), text.lastIndexOf(".")));
      if (!(whole.includes(".") ? /^\d{1,3}(?:\.\d{3})+$/.test(whole) : grouping.test(whole))) throw new Error("Invalid grouping: " + raw);
    } else if (text.includes(",") && !/^\d+,\d{1,2}$/.test(text) && !grouping.test(text)) {
      throw new Error("Invalid grouping: " + raw);
    } else if (text.split(".").length > 2 && !/^\d{1,3}(?:\.\d{3})+$/.test(text)) {
      throw new Error("Invalid grouping: " + raw);
    }

    var hasComma = text.indexOf(",") !== -1;
    var hasDot = text.indexOf(".") !== -1;
    if (hasComma && hasDot) {
      if (text.lastIndexOf(",") > text.lastIndexOf(".")) {
        text = text.replace(/\./g, "").replace(",", ".");
      } else {
        text = text.replace(/,/g, "");
      }
    } else if (hasComma) {
      var parts = text.split(",");
      if (parts.length === 2 && (parts[1].length === 1 || parts[1].length === 2)) {
        text = parts[0] + "." + parts[1];
      } else {
        text = text.replace(/,/g, "");
      }
    } else if (hasDot && text.split(".").length > 2) {
      text = text.replace(/\./g, "");
    }

    if (!/^\d+(?:\.\d+)?$/.test(text)) {
      throw new Error("Invalid decimal digits: " + raw);
    }

    var segs = text.split(".");
    var wholeStr = segs[0] || "0";
    var fracStr = segs.length > 1 ? segs[1] : "";
    var fracPadded = (fracStr + "00").slice(0, 2);
    var minor = BigInt(wholeStr) * 100n + BigInt(fracPadded);

    /* Exact ROUND_HALF_UP if >2 decimal digits present */
    if (fracStr.length > 2 && fracStr.charCodeAt(2) >= 53 /* '5' */) {
      minor += 1n;
    }

    if (minor === 0n) isNegative = false;
    return { minor: minor, isNegative: isNegative, drcrHint: drcrHint };
  }

  function decimalStr(minor) {
    var val = toBigInt(minor);
    var neg = val < 0n;
    var abs = absBigInt(val);
    var whole = abs / 100n;
    var frac = abs % 100n;
    var fracStr = frac < 10n ? "0" + frac.toString() : frac.toString();
    return (neg ? "-" : "") + whole.toString() + "." + fracStr;
  }

  function groupIntegerStr(digits, indian) {
    if (digits.length <= 3) return digits;
    if (!indian) {
      var out = [];
      for (var i = digits.length; i > 0; i -= 3) {
        out.push(digits.slice(Math.max(0, i - 3), i));
      }
      return out.reverse().join(",");
    }
    var tail = digits.slice(-3);
    var head = digits.slice(0, -3);
    var pairs = [];
    for (var j = head.length; j > 0; j -= 2) {
      pairs.push(head.slice(Math.max(0, j - 2), j));
    }
    return pairs.reverse().join(",") + "," + tail;
  }

  function formatMinor(minor, currencyCode, signed) {
    var code = normalizeCurrencyCode(currencyCode);
    var symbol = SUPPORTED_CURRENCIES[code];
    var val = toBigInt(minor);
    var abs = absBigInt(val);
    var whole = abs / 100n;
    var frac = abs % 100n;
    var grouped = groupIntegerStr(whole.toString(), code === "INR");
    var fracStr = frac < 10n ? "0" + frac.toString() : frac.toString();
    var sign = "";
    if (val < 0n) sign = "-";
    else if (signed && val > 0n) sign = "+";
    return sign + symbol + grouped + "." + fracStr;
  }

  function formatCompactMinor(minor, currencyCode) {
    var code = normalizeCurrencyCode(currencyCode);
    var sym = SUPPORTED_CURRENCIES[code];
    var val = absBigInt(toBigInt(minor));
    if (val >= 10000000n) {
      var wholeK = roundDivBigInt(val, 100000n);
      return sym + wholeK.toString() + "k";
    }
    if (val >= 100000n) {
      var tenths = roundDivBigInt(val, 10000n);
      var w = tenths / 10n;
      var f = tenths % 10n;
      return sym + w.toString() + (f === 0n ? "" : "." + f.toString()) + "k";
    }
    return sym + (val / 100n).toString();
  }

  function formatTenths(tenthsBigInt) {
    var t = toBigInt(tenthsBigInt);
    var neg = t < 0n;
    var a = absBigInt(t);
    return (neg ? "-" : "") + (a / 10n).toString() + "." + (a % 10n).toString();
  }

  function pctTenthsStr(numerator, denominator) {
    var n = toBigInt(numerator);
    var d = toBigInt(denominator);
    if (d === 0n) return "0.0";
    return formatTenths(roundDivBigInt(n * 1000n, d));
  }

  /* Hamilton largest-remainder percentage shares summing strictly to 100.0% (1000n tenths). */
  function allocatePercentagesTenths(values) {
    if (!values || values.length === 0) return [];
    var safe = values.map(function (v) {
      var bi = toBigInt(v);
      return bi > 0n ? bi : 0n;
    });
    var total = 0n;
    for (var i = 0; i < safe.length; i += 1) total += safe[i];
    if (total === 0n) {
      return safe.map(function () {
        return "0.0";
      });
    }

    var target = 1000n;
    var floors = [];
    var remainders = [];
    var floorSum = 0n;
    for (var idx = 0; idx < safe.length; idx += 1) {
      var scaled = safe[idx] * target;
      var fl = scaled / total;
      var rem = scaled % total;
      floors.push(fl);
      floorSum += fl;
      remainders.push({ idx: idx, rem: rem, val: safe[idx] });
    }
    var shortfall = Number(target - floorSum);
    if (shortfall > 0) {
      remainders.sort(function (a, b) {
        if (b.rem !== a.rem) return b.rem > a.rem ? 1 : -1;
        if (b.val !== a.val) return b.val > a.val ? 1 : -1;
        return a.idx - b.idx;
      });
      for (var k = 0; k < shortfall && k < remainders.length; k += 1) {
        floors[remainders[k].idx] += 1n;
      }
    }
    return floors.map(formatTenths);
  }

  function monthlyEquivalentMinor(amountMinor, cadence) {
    var amt = toBigInt(amountMinor);
    if (cadence === "weekly") return roundDivBigInt(amt * 52n, 12n);
    if (cadence === "biweekly") return roundDivBigInt(amt * 26n, 12n);
    if (cadence === "monthly") return amt;
    if (cadence === "quarterly") return roundDivBigInt(amt, 3n);
    if (cadence === "yearly") return roundDivBigInt(amt, 12n);
    return amt;
  }

  function annualEquivalentMinor(amountMinor, cadence) {
    var amt = toBigInt(amountMinor);
    if (cadence === "weekly") return amt * 52n;
    if (cadence === "biweekly") return amt * 26n;
    if (cadence === "monthly") return amt * 12n;
    if (cadence === "quarterly") return amt * 4n;
    if (cadence === "yearly") return amt;
    return amt * 12n;
  }

  function medianDoubledBigInt(values) {
    if (!values || values.length === 0) return 0n;
    var sorted = values.map(toBigInt).sort(function (a, b) {
      return a < b ? -1 : a > b ? 1 : 0;
    });
    var mid = Math.floor(sorted.length / 2);
    if (sorted.length % 2 === 1) return sorted[mid] * 2n;
    return sorted[mid - 1] + sorted[mid];
  }

  /* ------------------------------------------------------------------------
   * Pure UTC Calendar-Day Arithmetic (Zero DST Drift)
   * ------------------------------------------------------------------------ */

  function isLeapYear(y) {
    return (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0;
  }

  function daysInMonth(y, m) {
    if (m === 2) return isLeapYear(y) ? 29 : 28;
    if (m === 4 || m === 6 || m === 9 || m === 11) return 30;
    return 31;
  }

  function isValidYmd(y, m, d) {
    return y >= 1900 && y <= 2200 && m >= 1 && m <= 12 && d >= 1 && d <= daysInMonth(y, m);
  }

  function pad2(n) {
    return n < 10 ? "0" + String(n) : String(n);
  }

  function formatIsoDate(y, m, d) {
    return String(y).padStart(4, "0") + "-" + pad2(m) + "-" + pad2(d);
  }

  function todayIsoLocal() {
    var now = new Date();
    return formatIsoDate(now.getFullYear(), now.getMonth() + 1, now.getDate());
  }

  function isoToDayNum(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || "").trim());
    if (!m) return null;
    var y = Number(m[1]);
    var mo = Number(m[2]);
    var d = Number(m[3]);
    if (!isValidYmd(y, mo, d)) return null;
    return Math.floor(Date.UTC(y, mo - 1, d) / 86400000);
  }

  function dayNumToIso(dayNum) {
    var dt = new Date(dayNum * 86400000);
    return formatIsoDate(dt.getUTCFullYear(), dt.getUTCMonth() + 1, dt.getUTCDate());
  }

  function diffDays(isoA, isoB) {
    var a = isoToDayNum(isoA);
    var b = isoToDayNum(isoB);
    if (a === null || b === null) return 0;
    return b - a;
  }

  function addDays(iso, days) {
    var n = isoToDayNum(iso);
    if (n === null) return iso;
    return dayNumToIso(n + days);
  }

  function addMonths(iso, months) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || "").trim());
    if (!m) return iso;
    var y = Number(m[1]);
    var mo = Number(m[2]);
    var d = Number(m[3]);
    var total = y * 12 + (mo - 1) + months;
    var ny = Math.floor(total / 12);
    var nm = (total % 12) + 1;
    var nd = Math.min(d, daysInMonth(ny, nm));
    return formatIsoDate(ny, nm, nd);
  }

  function advanceRenewalDate(baseIso, cadence, steps) {
    var st = typeof steps === "number" ? steps : 1;
    if (cadence === "weekly") return addDays(baseIso, 7 * st);
    if (cadence === "biweekly") return addDays(baseIso, 14 * st);
    if (cadence === "monthly") return addMonths(baseIso, st);
    if (cadence === "quarterly") return addMonths(baseIso, 3 * st);
    if (cadence === "yearly") return addMonths(baseIso, 12 * st);
    return addMonths(baseIso, st);
  }

  function prevMonthKey(monthKey) {
    var y = Number(monthKey.slice(0, 4));
    var m = Number(monthKey.slice(5, 7));
    if (m === 1) return String(y - 1).padStart(4, "0") + "-12";
    return String(y).padStart(4, "0") + "-" + pad2(m - 1);
  }

  /* ------------------------------------------------------------------------
   * Account Sanitization & SHA-256 Fingerprinting (Web Crypto + JS fallback)
   * ------------------------------------------------------------------------ */

  function sanitizeAccountLabel(raw) {
    var cleaned = String(raw || "")
      .replace(/[\x00-\x1f\x7f]+/g, " ")
      .replace(/\s+/g, " ")
      .trim();
    return cleaned ? cleaned.slice(0, 60) : DEFAULT_ACCOUNT_LABEL;
  }

  function isSelfTransferNarration(merchant, description) {
    var combined = (String(merchant || "") + " " + String(description || "")).toLowerCase();
    for (var i = 0; i < SELF_TRANSFER_KEYWORDS.length; i += 1) {
      if (combined.indexOf(SELF_TRANSFER_KEYWORDS[i]) !== -1) return true;
    }
    return false;
  }

  function normalizeDescKey(desc) {
    return String(desc || "")
      .trim()
      .toLowerCase()
      .replace(/\s+/g, " ");
  }

  function bytesToHex(buf) {
    var arr = new Uint8Array(buf);
    var hex = "";
    for (var i = 0; i < arr.length; i += 1) {
      var h = arr[i].toString(16);
      hex += h.length === 1 ? "0" + h : h;
    }
    return hex;
  }

  /* Compact pure-JS SHA-256 fallback strictly for rare non-secure contexts lacking crypto.subtle. */
  function sha256FallbackHex(str) {
    var utf8 = unescape(encodeURIComponent(str));
    var bytes = [];
    for (var i = 0; i < utf8.length; i += 1) bytes.push(utf8.charCodeAt(i));
    var bitLen = bytes.length * 8;
    bytes.push(0x80);
    while (bytes.length % 64 !== 56) bytes.push(0);
    var highBits = Math.floor(bitLen / 0x100000000);
    var lowBits = bitLen >>> 0;
    for (var s = 24; s >= 0; s -= 8) bytes.push((highBits >>> s) & 0xff);
    for (var t = 24; t >= 0; t -= 8) bytes.push((lowBits >>> t) & 0xff);

    var K = [
      0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
      0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
      0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
      0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
      0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
      0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
      0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
      0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
    ];
    var H = [
      0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
      0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
    ];
    function rotr(x, n) {
      return (x >>> n) | (x << (32 - n));
    }
    var w = new Array(64);
    for (var offset = 0; offset < bytes.length; offset += 64) {
      for (var j = 0; j < 16; j += 1) {
        w[j] =
          (bytes[offset + j * 4] << 24) |
          (bytes[offset + j * 4 + 1] << 16) |
          (bytes[offset + j * 4 + 2] << 8) |
          bytes[offset + j * 4 + 3];
      }
      for (var j2 = 16; j2 < 64; j2 += 1) {
        var s0 = rotr(w[j2 - 15], 7) ^ rotr(w[j2 - 15], 18) ^ (w[j2 - 15] >>> 3);
        var s1 = rotr(w[j2 - 2], 17) ^ rotr(w[j2 - 2], 19) ^ (w[j2 - 2] >>> 10);
        w[j2] = (w[j2 - 16] + s0 + w[j2 - 7] + s1) >>> 0;
      }
      var a = H[0], b = H[1], c = H[2], d = H[3];
      var e = H[4], f = H[5], g = H[6], h = H[7];
      for (var r = 0; r < 64; r += 1) {
        var S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
        var ch = (e & f) ^ (~e & g);
        var tmp1 = (h + S1 + ch + K[r] + w[r]) >>> 0;
        var S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
        var maj = (a & b) ^ (a & c) ^ (b & c);
        var tmp2 = (S0 + maj) >>> 0;
        h = g; g = f; f = e; e = (d + tmp1) >>> 0;
        d = c; c = b; b = a; a = (tmp1 + tmp2) >>> 0;
      }
      H[0] = (H[0] + a) >>> 0; H[1] = (H[1] + b) >>> 0;
      H[2] = (H[2] + c) >>> 0; H[3] = (H[3] + d) >>> 0;
      H[4] = (H[4] + e) >>> 0; H[5] = (H[5] + f) >>> 0;
      H[6] = (H[6] + g) >>> 0; H[7] = (H[7] + h) >>> 0;
    }
    return H.map(function (v) {
      return v.toString(16).padStart(8, "0");
    }).join("");
  }

  async function sha256Hex(payload) {
    if (
      typeof globalThis !== "undefined" &&
      globalThis.crypto &&
      globalThis.crypto.subtle &&
      typeof TextEncoder !== "undefined"
    ) {
      var data = new TextEncoder().encode(payload);
      var digest = await globalThis.crypto.subtle.digest("SHA-256", data);
      return bytesToHex(digest);
    }
    return sha256FallbackHex(payload);
  }

  async function computeFingerprint(txnDate, amountMinor, direction, description, occurrenceIdx, accountLabel) {
    var acct = sanitizeAccountLabel(accountLabel).toLowerCase();
    var payload =
      String(txnDate).trim() +
      "|" +
      toBigInt(amountMinor).toString() +
      "|" +
      String(direction).trim().toLowerCase() +
      "|" +
      normalizeDescKey(description) +
      "|" +
      String(occurrenceIdx);
    if (acct !== DEFAULT_ACCOUNT_LABEL.toLowerCase()) {
      payload += "|" + acct;
    }
    return sha256Hex(payload);
  }

  /* ------------------------------------------------------------------------
   * Merchant Normalization & Rule-Based Categorization
   * ------------------------------------------------------------------------ */

  var CANONICAL_MERCHANTS = [
    [/\bnetflix\b/i, "Netflix"],
    [/\bspotify\b/i, "Spotify"],
    [/\bamazon\s+prime\b|\bprime\s+video\b/i, "Amazon Prime"],
    [/\bamzn\b|\bamazon(?:\.in|\.com|\.co\.uk)?\b/i, "Amazon"],
    [/\bswiggy\s*\*?\s*instamart\b/i, "Swiggy Instamart"],
    [/\bswiggy\b/i, "Swiggy"],
    [/\bzomato\b/i, "Zomato"],
    [/\bopenai\b|\bchatgpt\b/i, "ChatGPT Plus"],
    [/\banthropic\b|\bclaude\b/i, "Claude"],
    [/\byoutube\s+premium\b|\byt\s+premium\b/i, "YouTube Premium"],
    [/\bdisney\+?\s*hotstar\b|\bhotstar\b/i, "Disney+ Hotstar"],
    [/\bdisney\+?\b/i, "Disney+"],
    [/\bicloud\b/i, "iCloud Storage"],
    [/\bgoogle\s+one\b/i, "Google One"],
    [/\bgoogle\s*\*?\s*cloud\b/i, "Google Cloud"],
    [/\bapple\.com\/bill\b/i, "Apple"],
    [/\bgithub\b/i, "GitHub"],
    [/\badobe\b/i, "Adobe"],
    [/\bdropbox\b/i, "Dropbox"],
    [/\bnotion\b/i, "Notion"],
    [/\bfigma\b/i, "Figma"],
    [/\bcloudvault\b/i, "CloudVault Pro"],
    [/\bdomainhost\b/i, "DomainHost Pro"],
    [/\bgympulse\b/i, "GymPulse Fitness"],
    [/\bstarbucks\b/i, "Starbucks"],
    [/\bbluetoken\b|\bblue\s+token\b/i, "BlueToken Coffee"],
    [/\bquickride\b|\bquick\s+ride\b/i, "QuickRide Cab"],
    [/\buber\s*eats\b/i, "Uber Eats"],
    [/\buber\b/i, "Uber"],
    [/\blyft\b/i, "Lyft"],
    [/\bairbnb\b/i, "Airbnb"],
    [/\bdoordash\b/i, "DoorDash"],
    [/\bflipkart\b/i, "Flipkart"],
    [/\bmyntra\b/i, "Myntra"],
    [/\bblinkit\b/i, "Blinkit"],
    [/\bzepto\b/i, "Zepto"],
    [/\bbigbasket\b/i, "BigBasket"],
    [/\bairtel\b/i, "Airtel"],
    [/\bjiofiber\b/i, "JioFiber"],
    [/\bsteamgames\b|\bsteam\s+purchase\b/i, "Steam"],
    [/\bapollo\s+pharmacy\b/i, "Apollo Pharmacy"],
    [/\bacme\s+tech\s+payroll\b/i, "Acme Tech Payroll"],
    [/\bindigo\b/i, "Indigo"],
  ];

  var ACRONYMS = { AWS: 1, ATM: 1, UPI: 1, EMI: 1, OTT: 1, ISP: 1, LLC: 1, INC: 1, PRO: 1, VPN: 1, TV: 1, AC: 1, EV: 1 };
  var UPI_NOISE = {
    upi: 1, dr: 1, cr: 1, p2m: 1, p2a: 1, p2p: 1, pay: 1, autopay: 1, mandate: 1,
    order: 1, payment: 1, bill: 1, txn: 1, ref: 1, na: 1, inr: 1, imps: 1, neft: 1,
    rtgs: 1, nach: 1, ecs: 1, ach: 1, pos: 1,
  };

  function smartTitle(text) {
    return text
      .split(/\s+/)
      .filter(Boolean)
      .map(function (tok) {
        var up = tok.toUpperCase();
        if (ACRONYMS[up]) return up;
        if (tok === up || tok === tok.toLowerCase()) {
          return tok.charAt(0).toUpperCase() + tok.slice(1).toLowerCase();
        }
        return tok;
      })
      .join(" ");
  }

  function extractUpiMerchant(raw) {
    if (!/^\s*upi\s*[/\-]/i.test(raw)) return null;
    var parts = raw.split(/[/\-|]/).map(function (p) {
      return p.trim();
    }).filter(Boolean);
    for (var i = 1; i < parts.length; i += 1) {
      var part = parts[i];
      if (UPI_NOISE[part.toLowerCase()]) continue;
      if (part.indexOf("@") !== -1) continue;
      if (/^[\d\s*#]+$/.test(part)) continue;
      if (/^[A-Z0-9]{10,}$/.test(part) && /\d/.test(part)) continue;
      if (/^[A-Z]{4}$/.test(part)) continue;
      if (part.length >= 2 && /[A-Za-z]/.test(part)) return part;
    }
    return null;
  }

  function normalizeMerchant(raw) {
    var cleaned = String(raw || "").trim().replace(/\s+/g, " ");
    if (!cleaned) return "Unknown";
    var isRefund = /\brefund\b/i.test(cleaned);

    for (var i = 0; i < CANONICAL_MERCHANTS.length; i += 1) {
      if (CANONICAL_MERCHANTS[i][0].test(cleaned)) {
        var canon = CANONICAL_MERCHANTS[i][1];
        if (isRefund && canon.toLowerCase().indexOf("refund") === -1) return canon + " Refund";
        return canon;
      }
    }

    var working = extractUpiMerchant(cleaned) || cleaned;
    for (var k = 0; k < 3; k += 1) {
      var updated = working
        .replace(
          /^(?:POS\s+\S+|PURCHASE\s+AT|CARD\s+(?:TXN|PURCHASE)|ACH\s+(?:DR|CR)|NACH\s*\/|ECS\s*\/|AUTOPAY\s*[-/:]?|SI\s*[-/:]|IMPS\s*[-/:]|NEFT\s*[-/:]|RTGS\s*[-/:])\s*/i,
          ""
        )
        .trim();
      if (updated === working) break;
      working = updated;
    }

    working = working
      .replace(/\b\S+@\S+\b/g, " ")
      .replace(/\*[A-Za-z0-9]{3,}\b/g, " ")
      .replace(/#\d+\b/g, " ")
      .replace(/\b\d{5,}\b/g, " ")
      .replace(/\b(?:IN|IND|USA|UK|SGP|MKT|MKTP)\b/g, " ")
      .replace(/[*_|/]+/g, " ")
      .replace(/\s+[-–]\s*$/, "")
      .replace(/^[-–:\s]+|[-–:\s]+$/g, "")
      .replace(/\s+/g, " ")
      .trim();

    if (!working || (working.length <= 2 && !/^[A-Za-z]+$/.test(working))) {
      working = cleaned.slice(0, 40).trim();
    }
    var words = working.split(" ");
    if (words.length > 4) working = words.slice(0, 4).join(" ");
    return smartTitle(working).slice(0, 80).trim() || "Unknown";
  }

  var CATEGORY_KEYWORDS = [
    ["Subscriptions", ["netflix", "spotify", "amazon prime", "prime video", "disney+", "disney plus", "hotstar", "hulu", "youtube premium", "yt premium", "icloud", "google one", "dropbox", "notion", "github", "openai", "chatgpt", "claude", "anthropic", "adobe", "figma", "microsoft 365", "office 365", "cloudvault", "domainhost", "substack", "patreon", "gympulse", "planet fitness", "audible", "kindle unlimited", "linkedin premium", "slack", "zoom.us", "apple.com/bill", "apple one", "crunchyroll", "nordvpn", "proton", "1password", "bitwarden", "medium membership", "canva pro", "cursor", "playstation plus", "xbox game pass", "subscription", "autopay", "membership"]],
    ["Transfers", ["self transfer", "transfer to", "transfer from", "sent to", "p2p transfer", "wallet topup", "wallet load", "atm withdrawal", "cash withdrawal", "venmo", "zelle", "cash app", "neft", "rtgs", "imps", "savings sweep", "mutual fund", "sip "]],
    ["Bills & Utilities", ["electricity", "electric bill", "bescom", "tata power", "adani power", "power grid", "water bill", "gas bill", "piped gas", "broadband", "act fibernet", "jiofiber", "airtel", "jio ", "vodafone", "verizon", "at&t", "t-mobile", "comcast", "xfinity", "fiber", "internet", "mobile recharge", "postpaid", "insurance", "rent ", "house rent", "landlord", "maintenance", "municipal", "property tax", "loan emi", "credit card bill", "utility", "utilities"]],
    ["Travel & Transport", ["uber", "lyft", "ola cabs", "ola ", "rapido", "quickride", "metro rail", "namma metro", "irctc", "railway", "amtrak", "indigo", "air india", "vistara", "delta air", "united air", "emirates", "flight", "airline", "booking.com", "airbnb", "hotel", "makemytrip", "expedia", "shell oil", "fuel", "petrol", "diesel", "gas station", "indian oil", "hpcl", "bpcl", "parking", "fastag", "toll plaza"]],
    ["Health", ["pharmacy", "apollo", "1mg", "pharmeasy", "medplus", "cvs", "walgreens", "clinic", "hospital", "doctor", "dental", "dentist", "diagnostic", "pathology", "optician", "medicine", "health", "wellness", "therapy", "gym ", "fitness", "cult.fit"]],
    ["Food & Dining", ["swiggy", "zomato", "ubereats", "uber eats", "doordash", "deliveroo", "grubhub", "starbucks", "bluetoken", "blue token", "coffee", "cafe", "bakery", "pizza", "burger", "domino", "kfc", "mcdonald", "subway", "chipotle", "restaurant", "dining", "bistro", "kitchen", "eatery", "chai", "blinkit", "instamart", "zepto", "bigbasket", "grocery", "groceries", "supermarket", "trader joe", "whole foods", "tesco", "sainsbury", "freshmart"]],
    ["Entertainment", ["cinema", "pvr", "inox", "movie", "bookmyshow", "ticketmaster", "steam ", "steamgames", "playstation", "nintendo", "concert", "eventbrite", "bowling", "arcade", "amc theatre", "odeon"]],
    ["Shopping", ["amazon", "amzn", "flipkart", "myntra", "ajio", "target", "walmart", "bestbuy", "best buy", "ikea", "zara", "h&m", "nike", "adidas", "uniqlo", "apple store", "ebay", "etsy", "shopify", "decathlon", "nykaa", "mall", "retail", "gadget"]],
  ];

  var CREDIT_TRANSFER_KW = ["self transfer", "transfer from", "wallet refund", "own account"];

  function matchesKeyword(haystack, keyword) {
    var kw = keyword.trim().toLowerCase();
    if (!kw) return false;
    if (/[ .+/&]/.test(kw)) return haystack.indexOf(kw) !== -1;
    if (kw.length <= 4) {
      var escaped = kw.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      return new RegExp("(?<![a-z0-9])" + escaped + "(?![a-z0-9])").test(haystack);
    }
    return haystack.indexOf(kw) !== -1;
  }

  function categorizeTransaction(merchant, description, direction, customRules) {
    var mLc = String(merchant || "").trim().toLowerCase();
    var dLc = String(description || "").trim().toLowerCase();
    var combined = (mLc + " " + dLc).trim();

    if (customRules && customRules.length) {
      for (var i = 0; i < customRules.length; i += 1) {
        var r = customRules[i];
        var pat = String(r.merchant_pattern || "").trim().toLowerCase();
        var mt = String(r.match_type || "exact").toLowerCase();
        if (pat && mt === "exact" && mLc === pat && DEFAULT_CATEGORIES.indexOf(r.category) !== -1) {
          return r.category;
        }
      }
      var containsRules = customRules
        .filter(function (r) {
          return String(r.match_type || "exact").toLowerCase() === "contains";
        })
        .sort(function (a, b) {
          return String(b.merchant_pattern || "").length - String(a.merchant_pattern || "").length;
        });
      for (var j = 0; j < containsRules.length; j += 1) {
        var cr = containsRules[j];
        var cpat = String(cr.merchant_pattern || "").trim().toLowerCase();
        if (cpat && combined.indexOf(cpat) !== -1 && DEFAULT_CATEGORIES.indexOf(cr.category) !== -1) {
          return cr.category;
        }
      }
    }

    if (direction === "credit") {
      for (var ct = 0; ct < CREDIT_TRANSFER_KW.length; ct += 1) {
        if (combined.indexOf(CREDIT_TRANSFER_KW[ct]) !== -1) return "Transfers";
      }
      return "Income";
    }

    for (var c = 0; c < CATEGORY_KEYWORDS.length; c += 1) {
      var catName = CATEGORY_KEYWORDS[c][0];
      var kws = CATEGORY_KEYWORDS[c][1];
      for (var k = 0; k < kws.length; k += 1) {
        if (matchesKeyword(combined, kws[k])) return catName;
      }
    }
    return "Other";
  }

  /* ------------------------------------------------------------------------
   * Smart CSV Bank / UPI Statement Parser
   * ------------------------------------------------------------------------ */

  var HEADER_ALIASES = {
    date: ["date", "txn date", "transaction date", "value date", "posting date", "trans date", "txndate", "booking date", "settlement date"],
    description: ["description", "narration", "particulars", "merchant", "details", "transaction details", "memo", "payee", "counterparty", "remarks", "title", "name"],
    debit: ["debit", "withdrawal", "withdrawal amt", "withdrawal amount", "debit amount", "debit amt", "dr", "dr amount", "outflow", "paid out", "spent", "charge"],
    credit: ["credit", "deposit", "deposit amt", "deposit amount", "credit amount", "credit amt", "cr", "cr amount", "inflow", "paid in", "received"],
    amount: ["amount", "amt", "transaction amount", "txn amount", "value", "net amount", "total", "bill amount"],
    direction: ["type", "dr/cr", "cr/dr", "direction", "txn type", "transaction type", "indicator", "debit/credit"],
    currency: ["currency", "ccy", "curr"],
    reference: ["ref", "reference", "utr", "chq/ref no", "ref no", "cheque no", "transaction id", "txn id", "order id"],
  };

  var SUMMARY_SKIP_RE = /^(?:opening balance|closing balance|total|grand total|subtotal|brought forward|carried forward|statement summary)\b/i;

  var MONTH_MAP = {
    jan: 1, feb: 2, mar: 3, apr: 4, may: 5, jun: 6,
    jul: 7, aug: 8, sep: 9, sept: 9, oct: 10, nov: 11, dec: 12,
  };

  function stripBom(text) {
    return text.charCodeAt(0) === 0xfeff ? text.slice(1) : text;
  }

  function detectDelimiter(text) {
    var lines = text.split(/\r?\n/).filter(function (l) {
      return l.trim().length > 0;
    }).slice(0, 25);
    if (lines.length === 0) return ",";
    var candidates = [",", ";", "\t", "|"];
    var bestDelim = ",";
    var bestScore = -1;
    for (var i = 0; i < candidates.length; i += 1) {
      var d = candidates[i];
      var counts = [];
      for (var j = 0; j < lines.length; j += 1) {
        var cnt = lines[j].split(d).length - 1;
        if (cnt > 0) counts.push(cnt);
      }
      if (counts.length === 0) continue;
      var freq = {};
      var modalCount = 0;
      var modalFreq = 0;
      for (var k = 0; k < counts.length; k += 1) {
        var c = counts[k];
        freq[c] = (freq[c] || 0) + 1;
        if (freq[c] > modalFreq) {
          modalFreq = freq[c];
          modalCount = c;
        }
      }
      var score = modalFreq * 10 + modalCount;
      if (score > bestScore) {
        bestScore = score;
        bestDelim = d;
      }
    }
    return bestDelim;
  }

  function parseCsvRows(text, delimiter) {
    var rows = [];
    var row = [];
    var cell = "";
    var inQuotes = false;
    var src = stripBom(text).replace(/\r\n/g, "\n").replace(/\r/g, "\n");
    for (var i = 0; i < src.length; i += 1) {
      var ch = src.charAt(i);
      if (inQuotes) {
        if (ch === "\"") {
          if (src.charAt(i + 1) === "\"") {
            cell += "\"";
            i += 1;
          } else {
            inQuotes = false;
          }
        } else {
          cell += ch;
        }
      } else if (ch === "\"") {
        inQuotes = true;
      } else if (ch === delimiter) {
        row.push(cell);
        cell = "";
      } else if (ch === "\n") {
        row.push(cell);
        if (row.some(function (x) { return x.trim().length > 0; })) rows.push(row);
        row = [];
        cell = "";
      } else {
        cell += ch;
      }
    }
    row.push(cell);
    if (row.some(function (x) { return x.trim().length > 0; })) rows.push(row);
    return rows;
  }

  function normalizeHeaderToken(header) {
    return String(header || "")
      .replace(/\ufeff/g, "")
      .trim()
      .toLowerCase()
      .replace(/\([^)]*\)/g, "")
      .replace(/[₹$€£]/g, "")
      .replace(/[_\-]+/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  function mapHeaders(row) {
    var mapping = {};
    var usedCols = {};
    var normalized = row.map(normalizeHeaderToken);
    var fields = Object.keys(HEADER_ALIASES);
    for (var f = 0; f < fields.length; f += 1) {
      var fn = fields[f];
      var aliases = HEADER_ALIASES[fn];
      for (var i = 0; i < normalized.length; i += 1) {
        if (usedCols[i]) continue;
        if (aliases.indexOf(normalized[i]) !== -1) {
          mapping[fn] = i;
          usedCols[i] = true;
          break;
        }
      }
    }
    var primary = ["date", "description", "debit", "credit", "amount", "direction"];
    for (var p = 0; p < primary.length; p += 1) {
      var pf = primary[p];
      if (mapping[pf] !== undefined) continue;
      var pals = HEADER_ALIASES[pf];
      for (var j = 0; j < normalized.length; j += 1) {
        if (!normalized[j] || usedCols[j]) continue;
        var matched = false;
        for (var a = 0; a < pals.length; a += 1) {
          var esc = pals[a].replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
          if (new RegExp("\\b" + esc + "\\b").test(normalized[j])) {
            matched = true;
            break;
          }
        }
        if (matched) {
          mapping[pf] = j;
          usedCols[j] = true;
          break;
        }
      }
    }
    return mapping;
  }

  function parseDate(raw, monthFirst) {
    var text = String(raw || "").trim();
    if (!text) return null;
    text = text.replace(/[T\s]+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?$/i, "").trim();

    var m = /^(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})$/.exec(text);
    if (m) {
      var y = Number(m[1]), mo = Number(m[2]), d = Number(m[3]);
      return isValidYmd(y, mo, d) ? formatIsoDate(y, mo, d) : null;
    }

    m = /^(\d{1,2})[\s/\-.]([A-Za-z]{3,4})[\s/\-.,]+(\d{2,4})$/.exec(text);
    if (m) {
      var day = Number(m[1]);
      var mon = MONTH_MAP[m[2].toLowerCase()];
      var yr = Number(m[3]);
      if (yr < 100) yr += yr <= 79 ? 2000 : 1900;
      if (mon && isValidYmd(yr, mon, day)) return formatIsoDate(yr, mon, day);
      return null;
    }

    m = /^([A-Za-z]{3,4})[\s\-]+(\d{1,2}),?\s+(\d{2,4})$/.exec(text);
    if (m) {
      var mon2 = MONTH_MAP[m[1].toLowerCase()];
      var day2 = Number(m[2]);
      var yr2 = Number(m[3]);
      if (yr2 < 100) yr2 += yr2 <= 79 ? 2000 : 1900;
      if (mon2 && isValidYmd(yr2, mon2, day2)) return formatIsoDate(yr2, mon2, day2);
      return null;
    }

    m = /^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})$/.exec(text);
    if (m) {
      var p1 = Number(m[1]), p2 = Number(m[2]), yr3 = Number(m[3]);
      if (yr3 < 100) yr3 += yr3 <= 79 ? 2000 : 1900;
      var mo3, d3;
      if (monthFirst) {
        mo3 = p1; d3 = p2;
        if (mo3 > 12 && d3 <= 12) { d3 = p1; mo3 = p2; }
      } else {
        d3 = p1; mo3 = p2;
        if (mo3 > 12 && d3 <= 12) { mo3 = p1; d3 = p2; }
      }
      return isValidYmd(yr3, mo3, d3) ? formatIsoDate(yr3, mo3, d3) : null;
    }
    return null;
  }

  function detectMonthFirst(dateStrings) {
    for (var i = 0; i < dateStrings.length; i += 1) {
      var t = String(dateStrings[i] || "").trim().replace(/[T\s]+\d{1,2}:\d{2}.*$/, "");
      var m = /^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})$/.exec(t);
      if (!m) continue;
      var p1 = Number(m[1]), p2 = Number(m[2]);
      if (p2 > 12 && p1 <= 12) return true;
      if (p1 > 12 && p2 <= 12) return false;
    }
    return false;
  }

  function parseDirectionToken(raw) {
    var tok = String(raw || "").trim().toLowerCase();
    if (!tok) return null;
    if (/^(?:dr\.?|debit|withdrawal|expense|out|outflow|d|paid|spend)$/.test(tok)) return "debit";
    if (/^(?:cr\.?|credit|deposit|income|in|inflow|c|refund|received)$/.test(tok)) return "credit";
    if (/(?:debit|withdraw|expense)/.test(tok)) return "debit";
    if (/(?:credit|deposit|income)/.test(tok)) return "credit";
    return null;
  }

  function cellAt(row, idx) {
    if (idx === undefined || idx === null || idx >= row.length) return "";
    return String(row[idx] || "").trim();
  }

  function parseCsvText(rawText, defaultCurrency, accountLabel) {
    var fallbackCurr = normalizeCurrencyCode(defaultCurrency);
    var acct = sanitizeAccountLabel(accountLabel);
    var result = {
      transactions: [],
      detected_currency: fallbackCurr,
      detected_delimiter: ",",
      skipped_rows: 0,
      warnings: [],
    };
    if (!rawText || !String(rawText).trim()) {
      result.warnings.push("Statement file is empty.");
      return result;
    }

    var text = stripBom(String(rawText));
    var delimiter = detectDelimiter(text);
    result.detected_delimiter = delimiter;
    var rows = parseCsvRows(text, delimiter);
    if (rows.length === 0) {
      result.warnings.push("No non-empty rows found in CSV.");
      return result;
    }

    var headerIdx = -1;
    var headerMap = {};
    for (var i = 0; i < Math.min(rows.length, 25); i += 1) {
      var cand = mapHeaders(rows[i]);
      if (
        cand.date !== undefined &&
        (cand.debit !== undefined || cand.credit !== undefined || cand.amount !== undefined)
      ) {
        headerIdx = i;
        headerMap = cand;
        break;
      }
    }

    if (headerIdx === -1) {
      result.warnings.push(
        "Could not auto-detect header columns (need Date plus Amount or Debit/Credit)."
      );
      return result;
    }

    var detectedCurr = detectCurrencyFromText(rows[headerIdx].join(" "), fallbackCurr);
    var currCounts = {};
    var dataRows = rows.slice(headerIdx + 1);
    var monthFirst = detectMonthFirst(
      dataRows.slice(0, 200).map(function (r) {
        return cellAt(r, headerMap.date);
      })
    );

    var hasSignedOrType = headerMap.direction !== undefined;
    if (!hasSignedOrType && headerMap.amount !== undefined) {
      for (var s = 0; s < Math.min(dataRows.length, 100); s += 1) {
        var probe = cellAt(dataRows[s], headerMap.amount);
        if (!probe) continue;
        try {
          var pp = parseAmountToMinor(probe);
          if (pp.isNegative || pp.drcrHint !== null) {
            hasSignedOrType = true;
            break;
          }
        } catch (_err) {
          /* skip unparseable row during type detection */
        }
      }
    }

    if (
      headerMap.amount !== undefined &&
      headerMap.debit === undefined &&
      headerMap.credit === undefined &&
      !hasSignedOrType
    ) {
      result.warnings.push("Single unsigned Amount column detected; rows treated as debits.");
    }

    for (var r = 0; r < dataRows.length; r += 1) {
      var row = dataRows[r];
      var rawDate = cellAt(row, headerMap.date);
      var rawDesc = cellAt(row, headerMap.description);
      if (!rawDate && !rawDesc) {
        result.skipped_rows += 1;
        continue;
      }
      if (SUMMARY_SKIP_RE.test(rawDate) || SUMMARY_SKIP_RE.test(rawDesc)) {
        result.skipped_rows += 1;
        continue;
      }
      var isoDate = parseDate(rawDate, monthFirst);
      if (!isoDate) {
        result.skipped_rows += 1;
        continue;
      }

      var rowCurr = detectedCurr;
      var rawCurr = cellAt(row, headerMap.currency);
      if (rawCurr) {
        rowCurr = normalizeCurrencyCode(rawCurr, detectedCurr);
      } else {
        var mProbe =
          cellAt(row, headerMap.debit) +
          " " +
          cellAt(row, headerMap.credit) +
          " " +
          cellAt(row, headerMap.amount);
        var symCurr = detectCurrencyFromText(mProbe, "");
        if (symCurr) rowCurr = symCurr;
      }

      var amountMinor = 0n;
      var direction = "debit";
      var parsedOk = false;

      if (headerMap.debit !== undefined || headerMap.credit !== undefined) {
        var rawDr = cellAt(row, headerMap.debit);
        var rawCr = cellAt(row, headerMap.credit);
        var drMinor = 0n;
        var crMinor = 0n;
        if (rawDr) {
          try { drMinor = parseAmountToMinor(rawDr).minor; } catch (_e) { drMinor = 0n; }
        }
        if (rawCr) {
          try { crMinor = parseAmountToMinor(rawCr).minor; } catch (_e) { crMinor = 0n; }
        }
        if (drMinor > 0n && crMinor === 0n) {
          amountMinor = drMinor; direction = "debit"; parsedOk = true;
        } else if (crMinor > 0n && drMinor === 0n) {
          amountMinor = crMinor; direction = "credit"; parsedOk = true;
        } else if (drMinor > 0n && crMinor > 0n) {
          if (drMinor >= crMinor) { amountMinor = drMinor; direction = "debit"; }
          else { amountMinor = crMinor; direction = "credit"; }
          parsedOk = true;
          result.warnings.push("Row " + String(headerIdx + r + 2) + " had both Debit and Credit.");
        }
      }

      if (!parsedOk && headerMap.amount !== undefined) {
        var rawAmt = cellAt(row, headerMap.amount);
        if (rawAmt) {
          try {
            var pa = parseAmountToMinor(rawAmt);
            if (pa.minor > 0n) {
              amountMinor = pa.minor;
              var dirTok = parseDirectionToken(cellAt(row, headerMap.direction));
              if (dirTok) direction = dirTok;
              else if (pa.drcrHint) direction = pa.drcrHint;
              else if (pa.isNegative) direction = "debit";
              else if (hasSignedOrType) direction = "credit";
              else direction = "debit";
              parsedOk = true;
            }
          } catch (_e) {
            parsedOk = false;
          }
        }
      }

      if (!parsedOk || amountMinor <= 0n) {
        result.skipped_rows += 1;
        continue;
      }

      var cleanDesc = rawDesc.replace(/\s+/g, " ").trim() || "Unnamed Transaction";
      var merchant = normalizeMerchant(cleanDesc);
      var ref = cellAt(row, headerMap.reference);
      currCounts[rowCurr] = (currCounts[rowCurr] || 0) + 1;

      result.transactions.push({
        txn_date: isoDate,
        description: cleanDesc,
        merchant: merchant,
        amount_minor: amountMinor,
        direction: direction,
        currency: rowCurr,
        reference: ref,
        account_label: acct,
        is_reimbursable: false,
      });
    }

    var currKeys = Object.keys(currCounts);
    if (currKeys.length > 0) {
      currKeys.sort(function (a, b) {
        return currCounts[b] - currCounts[a];
      });
      result.detected_currency = currKeys[0];
    } else {
      result.detected_currency = detectedCurr;
    }

    return result;
  }

  /* ------------------------------------------------------------------------
   * Analytics Engine (Transfers, Subscriptions, Renewals, Duplicates, Anomalies)
   * ------------------------------------------------------------------------ */

  var CADENCE_WINDOWS = [
    ["weekly", 5, 9],
    ["biweekly", 12, 17],
    ["monthly", 24, 37],
    ["quarterly", 80, 105],
    ["yearly", 350, 380],
  ];

  function hasTransferPairEvidence(debit, credit) {
    var drRef = String(debit.reference || "").trim().toLowerCase();
    var crRef = String(credit.reference || "").trim().toLowerCase();
    if (drRef && drRef === crRef) return true;
    var drMerchant = String(debit.merchant || "").trim().toLowerCase();
    var crMerchant = String(credit.merchant || "").trim().toLowerCase();
    return Boolean(drMerchant && crMerchant &&
      sanitizeAccountLabel(credit.account_label).toLowerCase().includes(drMerchant) &&
      sanitizeAccountLabel(debit.account_label).toLowerCase().includes(crMerchant) &&
      /\b(?:move|transfer|sweep)\b/i.test(debit.description || "") &&
      /\bfrom\b/i.test(credit.description || ""));
  }

  function detectInternalTransferIndices(transactions) {
    var flagged = new Set();
    var byAmount = new Map();

    for (var i = 0; i < transactions.length; i += 1) {
      var txn = transactions[i];
      if (txn.transfer_locked) {
        if (txn.is_transfer) flagged.add(i);
        continue;
      }
      if (isSelfTransferNarration(txn.merchant, txn.description)) {
        flagged.add(i);
      }
      var amtKey = normalizeCurrencyCode(txn.currency || "INR") + "|" + toBigInt(txn.amount_minor).toString();
      if (toBigInt(txn.amount_minor) > 0n) {
        if (!byAmount.has(amtKey)) byAmount.set(amtKey, []);
        byAmount.get(amtKey).push(i);
      }
    }

    byAmount.forEach(function (idxs) {
      if (idxs.length < 2) return;
      var debits = idxs.filter(function (k) { return transactions[k].direction === "debit"; });
      var credits = idxs.filter(function (k) { return transactions[k].direction === "credit"; });
      if (debits.length === 0 || credits.length === 0) return;

      var pairs = [];
      const byReferenceDay = new Map(), complementsByDay = new Map();
      const creditDays = new Map(), creditAccounts = new Map();
      const append = (map,key,value) => { if (!map.has(key)) map.set(key, []); map.get(key).push(value); };
      for (const ci of credits) {
        const credit = transactions[ci], day = isoToDayNum(credit.txn_date);
        if (day === null) continue;
        creditDays.set(ci, day);
        creditAccounts.set(ci, sanitizeAccountLabel(credit.account_label).toLowerCase());
        const reference = String(credit.reference || "").trim().toLowerCase();
        if (reference) append(byReferenceDay, reference+"|"+day, ci);
        if (/\bfrom\b/i.test(String(credit.description || ""))) append(complementsByDay, day, ci);
      }
      for (const di of debits) {
        const debit = transactions[di], drDay = isoToDayNum(debit.txn_date);
        if (drDay === null) continue;
        const drAcct = sanitizeAccountLabel(debit.account_label).toLowerCase();
        const reference = String(debit.reference || "").trim().toLowerCase();
        const complementary = /\b(?:move|transfer|sweep)\b/i.test(String(debit.description || ""));
        const candidates = new Set();
        for (let day=drDay-2; day<=drDay+2; day++) {
          if (reference) for (const ci of (byReferenceDay.get(reference+"|"+day) || [])) candidates.add(ci);
          if (complementary) for (const ci of (complementsByDay.get(day) || [])) candidates.add(ci);
        }
        for (const ci of candidates) {
          if (drAcct === creditAccounts.get(ci)) continue;
          if (hasTransferPairEvidence(debit, transactions[ci])) pairs.push({gap:Math.abs(creditDays.get(ci)-drDay),di,ci});
        }
      }
      pairs.sort(function (a, b) {
        if (a.gap !== b.gap) return a.gap - b.gap;
        if (a.di !== b.di) return a.di - b.di;
        return a.ci - b.ci;
      });
      var usedD = new Set();
      var usedC = new Set();
      for (var p = 0; p < pairs.length; p += 1) {
        var pair = pairs[p];
        if (usedD.has(pair.di) || usedC.has(pair.ci)) continue;
        usedD.add(pair.di);
        usedC.add(pair.ci);
        flagged.add(pair.di);
        flagged.add(pair.ci);
      }
    });

    return flagged;
  }

  function partitionTransactions(transactions, includeReimbursable) {
    var transferIdxs = detectInternalTransferIndices(transactions);
    var personal = [];
    var transfers = [];
    var reimbursables = [];

    for (var i = 0; i < transactions.length; i += 1) {
      var t = transactions[i];
      var isTrf = transferIdxs.has(i);
      var isRmb = Boolean(t.is_reimbursable);
      var row = Object.assign({}, t, {
        amount_minor: toBigInt(t.amount_minor),
        is_transfer: isTrf,
        is_reimbursable: isRmb,
        account_label: sanitizeAccountLabel(t.account_label),
      });
      if (isTrf) {
        transfers.push(row);
        continue;
      }
      if (isRmb) {
        reimbursables.push(row);
        if (!includeReimbursable) continue;
      }
      personal.push(row);
    }

    return { personal: personal, transfers: transfers, reimbursables: reimbursables, transferIdxs: transferIdxs };
  }

  function collapseNearDuplicates(rows) {
    var collapsed = [];
    for (var i = 0; i < rows.length; i += 1) {
      var cur = rows[i];
      if (collapsed.length > 0) {
        var prev = collapsed[collapsed.length - 1];
        if (
          diffDays(prev.txn_date, cur.txn_date) <= 2 &&
          toBigInt(prev.amount_minor) === toBigInt(cur.amount_minor)
        ) {
          continue;
        }
      }
      collapsed.push(cur);
    }
    return collapsed;
  }

  function matchCadence(gaps) {
    if (!gaps.length) return null;
    var med2 = medianDoubledBigInt(gaps.map(BigInt));
    for (var i = 0; i < CADENCE_WINDOWS.length; i += 1) {
      var name = CADENCE_WINDOWS[i][0];
      var minD = CADENCE_WINDOWS[i][1];
      var maxD = CADENCE_WINDOWS[i][2];
      if (med2 < BigInt(minD * 2) || med2 > BigInt(maxD * 2)) continue;
      var inWin = 0;
      for (var g = 0; g < gaps.length; g += 1) {
        if (gaps[g] >= minD && gaps[g] <= maxD) inWin += 1;
      }
      if (BigInt(inWin) * 100n >= BigInt(gaps.length) * 60n) return name;
    }
    return null;
  }

  function isAmountRecurringLike(amounts, category) {
    if (!amounts.length) return false;
    if (category === "Subscriptions") return true;
    var minA = amounts[0];
    var maxA = amounts[0];
    var counts = new Map();
    for (var i = 0; i < amounts.length; i += 1) {
      var a = amounts[i];
      if (a < minA) minA = a;
      if (a > maxA) maxA = a;
      var k = a.toString();
      counts.set(k, (counts.get(k) || 0) + 1);
    }
    if (minA <= 0n) return false;
    var maxFreq = 0;
    counts.forEach(function (v) { if (v > maxFreq) maxFreq = v; });
    if (maxFreq >= 2 && maxA <= minA * 2n) return true;
    if (maxA * 100n > minA * 165n) return false;
    var med2 = medianDoubledBigInt(amounts);
    if (med2 <= 0n) return false;
    var close = 0;
    for (var j = 0; j < amounts.length; j += 1) {
      var diff2 = absBigInt(amounts[j] * 2n - med2);
      if (diff2 * 100n <= med2 * 28n) close += 1;
    }
    return BigInt(close) * 100n >= BigInt(amounts.length) * 60n;
  }

  function detectSubscriptions(transactions, statesMap, currency) {
    var code = normalizeCurrencyCode(currency);
    transactions = transactions.filter(function(t) { return normalizeCurrencyCode(t.currency || code) === code; });
    var states = statesMap || {};
    var transferIdxs = detectInternalTransferIndices(transactions);
    var grouped = new Map();

    for (var i = 0; i < transactions.length; i += 1) {
      if (transferIdxs.has(i)) continue;
      var txn = transactions[i];
      if (txn.direction !== "debit") continue;
      var amt = toBigInt(txn.amount_minor);
      if (amt <= 0n) continue;
      var mKey = String(txn.merchant || "").trim().toLowerCase();
      if (!mKey) continue;
      if (!grouped.has(mKey)) grouped.set(mKey, []);
      grouped.get(mKey).push(txn);
    }

    var items = [];
    grouped.forEach(function (rows, mKey) {
      if (rows.length < 2) return;
      var ordered = rows.slice().sort(function (a, b) {
        if (a.txn_date !== b.txn_date) return a.txn_date < b.txn_date ? -1 : 1;
        return (a.id || 0) - (b.id || 0);
      });
      var cycles = collapseNearDuplicates(ordered);
      if (cycles.length < 2) return;

      var gaps = [];
      for (var g = 1; g < cycles.length; g += 1) {
        var gap = diffDays(cycles[g - 1].txn_date, cycles[g].txn_date);
        if (gap >= 5) gaps.push(gap);
      }
      if (!gaps.length) return;
      var cadence = matchCadence(gaps);
      if (!cadence) return;

      var amounts = cycles.map(function (c) { return toBigInt(c.amount_minor); });
      var latestCat = cycles[cycles.length - 1].category || "Other";
      if (!isAmountRecurringLike(amounts, latestCat)) return;

      var latestAmt = amounts[amounts.length - 1];
      var prevAmounts = amounts.slice(0, -1);
      var prevSum = 0n;
      for (var p = 0; p < prevAmounts.length; p += 1) prevSum += prevAmounts[p];
      var prevCount = BigInt(prevAmounts.length);
      var prevAvgMinor = roundDivBigInt(prevSum, prevCount);

      /* Exact unrounded BigInt check: latest > previous_avg * 1.02 */
      var priceHike = latestAmt * 100n * prevCount > prevSum * 102n;
      var priceHikeDelta = priceHike ? latestAmt - prevAvgMinor : 0n;
      var priceHikePct = priceHike && prevSum > 0n
        ? formatTenths(roundDivBigInt((latestAmt * prevCount - prevSum) * 1000n, prevSum))
        : "0.0";

      var monthlyMinor = monthlyEquivalentMinor(latestAmt, cadence);
      var annualMinor = annualEquivalentMinor(latestAmt, cadence);
      var lastDate = cycles[cycles.length - 1].txn_date;
      var nextDate = advanceRenewalDate(lastDate, cadence, 1);
      var st = states[code.toLowerCase() + "|" + mKey] || {};
      var status = st.status === "ignored" || st.status === "cancelled" ? st.status : "active";

      items.push({
        merchant: cycles[cycles.length - 1].merchant || mKey,
        merchant_key: mKey,
        category: latestCat,
        cadence: cadence,
        cadence_label: cadence.charAt(0).toUpperCase() + cadence.slice(1),
        occurrences: cycles.length,
        latest_amount_minor: latestAmt,
        latest_amount: decimalStr(latestAmt),
        latest_amount_fmt: formatMinor(latestAmt, code),
        previous_avg_minor: prevAvgMinor,
        previous_avg_fmt: formatMinor(prevAvgMinor, code),
        price_hike: priceHike,
        price_hike_delta_minor: priceHikeDelta,
        price_hike_delta_fmt: formatMinor(priceHikeDelta, code, true),
        price_hike_pct: priceHikePct,
        monthly_minor: monthlyMinor,
        monthly_fmt: formatMinor(monthlyMinor, code),
        annual_minor: annualMinor,
        annual_fmt: formatMinor(annualMinor, code),
        first_date: cycles[0].txn_date,
        last_date: lastDate,
        next_expected_date: nextDate,
        status: status,
        note: st.note || "",
      });
    });

    var rank = { active: 0, ignored: 1, cancelled: 2 };
    items.sort(function (a, b) {
      var ra = rank[a.status] || 0;
      var rb = rank[b.status] || 0;
      if (ra !== rb) return ra - rb;
      if (a.price_hike !== b.price_hike) return a.price_hike ? -1 : 1;
      if (b.monthly_minor !== a.monthly_minor) return b.monthly_minor > a.monthly_minor ? 1 : -1;
      return a.merchant.toLowerCase().localeCompare(b.merchant.toLowerCase());
    });

    var activeItems = items.filter(function (s) { return s.status === "active"; });
    var totalMonthly = 0n;
    var totalAnnual = 0n;
    var hikeCount = 0;
    for (var k = 0; k < activeItems.length; k += 1) {
      totalMonthly += activeItems[k].monthly_minor;
      totalAnnual += activeItems[k].annual_minor;
      if (activeItems[k].price_hike) hikeCount += 1;
    }

    return {
      subscriptions: items,
      count: items.length,
      active_count: activeItems.length,
      ignored_count: items.filter(function (s) { return s.status === "ignored"; }).length,
      cancelled_count: items.filter(function (s) { return s.status === "cancelled"; }).length,
      price_hike_count: hikeCount,
      total_monthly_minor: totalMonthly,
      total_monthly_fmt: formatMinor(totalMonthly, code),
      total_annual_minor: totalAnnual,
      total_annual_fmt: formatMinor(totalAnnual, code),
    };
  }

  function buildUpcomingRenewals(subsResult, currency, asOfIso, paydayDays) {
    var code = normalizeCurrencyCode(currency);
    var refDate = asOfIso && isoToDayNum(asOfIso) !== null ? asOfIso : todayIsoLocal();
    var pDays = typeof paydayDays === "number" ? paydayDays : 14;
    var end90 = addDays(refDate, 90);
    var maxStale = { weekly: 180, biweekly: 240, monthly: 400, quarterly: 480, yearly: 800 };

    var events = [];
    var annualHints = [];
    var subsList = (subsResult && subsResult.subscriptions) || [];

    for (var i = 0; i < subsList.length; i += 1) {
      var sub = subsList[i];
      if (sub.status !== "active") continue;
      if (diffDays(sub.last_date, refDate) > (maxStale[sub.cadence] || 400)) continue;

      var stepIdx = 1;
      var due = advanceRenewalDate(sub.last_date, sub.cadence, stepIdx);
      while (due < refDate && stepIdx < 80) {
        stepIdx += 1;
        due = advanceRenewalDate(sub.last_date, sub.cadence, stepIdx);
      }

      var occ = 0;
      while (due <= end90 && occ < 20) {
        var daysUntil = diffDays(refDate, due);
        var bucket = daysUntil <= 30 ? "30" : daysUntil <= 60 ? "60" : "90";
        events.push({
          merchant: sub.merchant,
          category: sub.category,
          cadence: sub.cadence,
          cadence_label: sub.cadence_label,
          due_date: due,
          days_until: daysUntil,
          due_label: daysUntil === 0 ? "Today" : "In " + String(daysUntil) + "d",
          due_soon: daysUntil <= pDays,
          window_bucket: bucket,
          amount_minor: toBigInt(sub.latest_amount_minor),
          amount_fmt: formatMinor(sub.latest_amount_minor, code),
          price_hike: Boolean(sub.price_hike),
        });
        stepIdx += 1;
        occ += 1;
        due = advanceRenewalDate(sub.last_date, sub.cadence, stepIdx);
      }

      if (
        (sub.cadence === "monthly" || sub.cadence === "weekly" || sub.cadence === "biweekly") &&
        sub.category === "Subscriptions"
      ) {
        var annualMinor = toBigInt(sub.annual_minor);
        var estSavings = roundDivBigInt(annualMinor * 16n, 100n);
        if (estSavings > 0n) {
          annualHints.push({
            merchant: sub.merchant,
            cadence_label: sub.cadence_label,
            current_annual_fmt: formatMinor(annualMinor, code),
            est_annual_plan_fmt: formatMinor(annualMinor - estSavings, code),
            est_savings_minor: estSavings,
            est_savings_fmt: formatMinor(estSavings, code),
            hint: "~16% annual-plan discount (≈2 months free)",
          });
        }
      }
    }

    events.sort(function (a, b) {
      if (a.due_date !== b.due_date) return a.due_date < b.due_date ? -1 : 1;
      return a.merchant.toLowerCase().localeCompare(b.merchant.toLowerCase());
    });
    annualHints.sort(function (a, b) {
      if (b.est_savings_minor !== a.est_savings_minor) {
        return b.est_savings_minor > a.est_savings_minor ? 1 : -1;
      }
      return a.merchant.toLowerCase().localeCompare(b.merchant.toLowerCase());
    });
    annualHints = annualHints.slice(0, 6);

    function sumEvents(list) {
      var s = 0n;
      for (var k = 0; k < list.length; k += 1) s += list[k].amount_minor;
      return s;
    }

    var ev14 = events.filter(function (e) { return e.days_until <= pDays; });
    var ev30 = events.filter(function (e) { return e.days_until <= 30; });
    var ev60 = events.filter(function (e) { return e.days_until <= 60; });
    var total14 = sumEvents(ev14);
    var total30 = sumEvents(ev30);
    var total60 = sumEvents(ev60);
    var total90 = sumEvents(events);
    var totalHint = 0n;
    for (var h = 0; h < annualHints.length; h += 1) totalHint += annualHints[h].est_savings_minor;

    return {
      as_of: refDate,
      payday_days: pDays,
      events: events,
      window_30: events.filter(function (e) { return e.window_bucket === "30"; }),
      window_60: events.filter(function (e) { return e.window_bucket === "60"; }),
      window_90: events.filter(function (e) { return e.window_bucket === "90"; }),
      count_14d: ev14.length,
      count_30d: ev30.length,
      count_60d: ev60.length,
      count_90d: events.length,
      total_14d_minor: total14,
      total_14d_fmt: formatMinor(total14, code),
      total_30d_minor: total30,
      total_30d_fmt: formatMinor(total30, code),
      total_60d_minor: total60,
      total_60d_fmt: formatMinor(total60, code),
      total_90d_minor: total90,
      total_90d_fmt: formatMinor(total90, code),
      annual_hints: annualHints,
      total_est_annual_savings_minor: totalHint,
      total_est_annual_savings_fmt: formatMinor(totalHint, code),
    };
  }

  function detectDuplicates(transactions, currency) {
    var code = normalizeCurrencyCode(currency);
    transactions = transactions.filter(function(t) { return normalizeCurrencyCode(t.currency || code) === code; });
    var transferIdxs = detectInternalTransferIndices(transactions);
    var grouped = new Map();

    for (var i = 0; i < transactions.length; i += 1) {
      if (transferIdxs.has(i)) continue;
      var t = transactions[i];
      if (t.direction !== "debit") continue;
      var amt = toBigInt(t.amount_minor);
      if (amt <= 0n) continue;
      var mKey = String(t.merchant || "").trim().toLowerCase();
      if (!mKey) continue;
      var gKey = mKey + "|" + amt.toString();
      if (!grouped.has(gKey)) grouped.set(gKey, []);
      grouped.get(gKey).push(t);
    }

    var alerts = [];
    grouped.forEach(function (rows) {
      if (rows.length < 2) return;
      var ordered = rows.slice().sort(function (a, b) {
        if (a.txn_date !== b.txn_date) return a.txn_date < b.txn_date ? -1 : 1;
        return (a.id || 0) - (b.id || 0);
      });
      for (var k = 1; k < ordered.length; k += 1) {
        var prev = ordered[k - 1];
        var curr = ordered[k];
        var gap = diffDays(prev.txn_date, curr.txn_date);
        if (gap < 0 || gap > 2) continue;
        var amt = toBigInt(curr.amount_minor);
        alerts.push({
          merchant: curr.merchant || "Unknown",
          amount_minor: amt,
          amount_fmt: formatMinor(amt, code),
          date_first: prev.txn_date,
          date_second: curr.txn_date,
          days_apart: gap,
          risk_level: gap === 0 ? "high" : "medium",
          risk_label: gap === 0 ? "Same Day" : String(gap) + "d Apart",
          description: curr.description || "",
          account_label: sanitizeAccountLabel(curr.account_label),
        });
      }
    });

    alerts.sort(function (a, b) {
      if (b.date_second !== a.date_second) return b.date_second < a.date_second ? -1 : 1;
      if (a.risk_level !== b.risk_level) return a.risk_level === "high" ? -1 : 1;
      return b.amount_minor > a.amount_minor ? 1 : b.amount_minor < a.amount_minor ? -1 : 0;
    });

    var recovery = 0n;
    for (var r = 0; r < alerts.length; r += 1) recovery += alerts[r].amount_minor;
    return {
      alerts: alerts,
      count: alerts.length,
      potential_recovery_minor: recovery,
      potential_recovery_fmt: formatMinor(recovery, code),
    };
  }

  function detectAnomalies(transactions, currency, monthFilter) {
    var code = normalizeCurrencyCode(currency);
    transactions = transactions.filter(function(t) { return normalizeCurrencyCode(t.currency || code) === code; });
    var transferIdxs = detectInternalTransferIndices(transactions);
    var byCat = new Map();
    var pairDays = new Map();

    for (var i = 0; i < transactions.length; i += 1) {
      if (transferIdxs.has(i)) continue;
      var t = transactions[i];
      if (t.direction !== "debit") continue;
      var amt = toBigInt(t.amount_minor);
      if (amt <= 0n) continue;
      var cat = t.category || "Other";
      if (!byCat.has(cat)) byCat.set(cat, []);
      byCat.get(cat).push(t);
      var mKey = String(t.merchant || "").trim().toLowerCase();
      var dn = isoToDayNum(t.txn_date);
      if (mKey && dn !== null) {
        var pk = mKey + "|" + amt.toString();
        if (!pairDays.has(pk)) pairDays.set(pk, []);
        pairDays.get(pk).push(dn);
      }
    }

    /* Suppress fixed recurring charges (same merchant + exact amount >=2 times >=10 days apart). */
    var recurringPairs = new Set();
    pairDays.forEach(function (days, pk) {
      if (days.length < 2) return;
      var minD = Math.min.apply(null, days);
      var maxD = Math.max.apply(null, days);
      if (maxD - minD >= 10) recurringPairs.add(pk);
    });

    var alerts = [];
    byCat.forEach(function (rows, cat) {
      if (rows.length < 4) return;
      var amounts = rows.map(function (r) { return toBigInt(r.amount_minor); });
      var med2 = medianDoubledBigInt(amounts);
      if (med2 <= 0n) return;
      var medRounded = roundDivBigInt(med2, 2n);

      for (var j = 0; j < rows.length; j += 1) {
        var row = rows[j];
        if (monthFilter && !String(row.txn_date).startsWith(monthFilter)) continue;
        var a = toBigInt(row.amount_minor);
        var mk = String(row.merchant || "").trim().toLowerCase();
        if (recurringPairs.has(mk + "|" + a.toString())) continue;
        /* Exact BigInt > 2.5x check: amt * 4 > med2 * 5 */
        if (a * 4n <= med2 * 5n) continue;
        var multTenths = roundDivBigInt(a * 20n, med2);
        var multStr = formatTenths(multTenths);
        var excess = a > medRounded ? a - medRounded : 0n;
        alerts.push({
          txn_date: row.txn_date,
          merchant: row.merchant || "Unknown",
          description: row.description || "",
          category: cat,
          account_label: sanitizeAccountLabel(row.account_label),
          amount_minor: a,
          amount_fmt: formatMinor(a, code),
          category_median_fmt: formatMinor(medRounded, code),
          multiplier_tenths: multTenths,
          multiplier: multStr,
          sample_size: rows.length,
          excess_minor: excess,
          excess_fmt: formatMinor(excess, code),
          explanation:
            multStr +
            "× your " +
            cat +
            " median (" +
            formatMinor(medRounded, code) +
            " across " +
            String(rows.length) +
            " debits)",
        });
      }
    });

    alerts.sort(function (a, b) {
      if (b.multiplier_tenths !== a.multiplier_tenths) {
        return b.multiplier_tenths > a.multiplier_tenths ? 1 : -1;
      }
      if (b.amount_minor !== a.amount_minor) return b.amount_minor > a.amount_minor ? 1 : -1;
      return b.txn_date < a.txn_date ? -1 : b.txn_date > a.txn_date ? 1 : 0;
    });

    var totalExcess = 0n;
    for (var x = 0; x < alerts.length; x += 1) totalExcess += alerts[x].excess_minor;
    return {
      alerts: alerts,
      count: alerts.length,
      total_excess_minor: totalExcess,
      total_excess_fmt: formatMinor(totalExcess, code),
    };
  }

  function buildMomComparison(personalTxns, currency, activeMonth) {
    var code = normalizeCurrencyCode(currency);
    personalTxns = personalTxns.filter(function(t) { return normalizeCurrencyCode(t.currency || code) === code; });
    var monthSet = new Set();
    for (var i = 0; i < personalTxns.length; i += 1) {
      if (personalTxns[i].txn_date && personalTxns[i].txn_date.length >= 7) {
        monthSet.add(personalTxns[i].txn_date.slice(0, 7));
      }
    }
    var months = Array.from(monthSet).sort().reverse();
    var targetMonth = activeMonth && monthSet.has(activeMonth) ? activeMonth : months[0] || "";
    if (!targetMonth) {
      return { has_comparison: false, current_month: "", previous_month: "", total_delta_fmt: formatMinor(0n, code, true), total_delta_pct: null, total_status: "flat", categories: [] };
    }
    var prevMonth = prevMonthKey(targetMonth);
    var currMap = new Map();
    var prevMap = new Map();
    var hasPrev = false;

    for (var j = 0; j < personalTxns.length; j += 1) {
      var t = personalTxns[j];
      var m = String(t.txn_date || "").slice(0, 7);
      if (m === prevMonth) hasPrev = true;
      if (t.direction !== "debit") continue;
      var cat = t.category || "Other";
      var amt = toBigInt(t.amount_minor);
      if (m === targetMonth) currMap.set(cat, (currMap.get(cat) || 0n) + amt);
      else if (m === prevMonth) prevMap.set(cat, (prevMap.get(cat) || 0n) + amt);
    }

    var allCats = new Set();
    currMap.forEach(function (_v, k) { allCats.add(k); });
    prevMap.forEach(function (_v, k) { allCats.add(k); });

    var rows = [];
    var totalCurr = 0n;
    var totalPrev = 0n;
    allCats.forEach(function (cat) {
      var cVal = currMap.get(cat) || 0n;
      var pVal = prevMap.get(cat) || 0n;
      totalCurr += cVal;
      totalPrev += pVal;
      var delta = cVal - pVal;
      var status = "flat";
      var arrow = "→";
      var deltaPct = "0.0";
      if (cVal > 0n && pVal === 0n) { status = "new"; arrow = "NEW"; deltaPct = null; }
      else if (cVal === 0n && pVal > 0n) { status = "stopped"; arrow = "STOP"; deltaPct = "-100.0"; }
      else if (delta > 0n) { status = "up"; arrow = "↑"; deltaPct = pctTenthsStr(delta, pVal); }
      else if (delta < 0n) { status = "down"; arrow = "↓"; deltaPct = pctTenthsStr(delta, pVal); }
      rows.push({
        category: cat,
        current_minor: cVal,
        current_fmt: formatMinor(cVal, code),
        prev_minor: pVal,
        prev_fmt: formatMinor(pVal, code),
        delta_minor: delta,
        delta_abs: absBigInt(delta),
        delta_fmt: formatMinor(delta, code, true),
        delta_pct: deltaPct,
        status: status,
        arrow: arrow,
      });
    });

    rows.sort(function (a, b) {
      if (b.delta_abs !== a.delta_abs) return b.delta_abs > a.delta_abs ? 1 : -1;
      return a.category.localeCompare(b.category);
    });
    var totalDelta = totalCurr - totalPrev;
    return {
      has_comparison: hasPrev,
      current_month: targetMonth,
      previous_month: prevMonth,
      total_current_minor: totalCurr,
      total_current_fmt: formatMinor(totalCurr, code),
      total_prev_minor: totalPrev,
      total_prev_fmt: formatMinor(totalPrev, code),
      total_delta_minor: totalDelta,
      total_delta_fmt: formatMinor(totalDelta, code, true),
      total_delta_pct: totalPrev > 0n ? pctTenthsStr(totalDelta, totalPrev) : null,
      total_status: totalDelta > 0n ? "up" : totalDelta < 0n ? "down" : "flat",
      categories: rows,
    };
  }

  function buildFullReport(allTransactions, options) {
    var opts = options || {};
    var code = normalizeCurrencyCode(opts.currency);
    allTransactions = allTransactions.filter(function(t) { return normalizeCurrencyCode(t.currency || code) === code; });
    var monthFilter = String(opts.month || "").trim();
    var accountFilter = String(opts.account || "").trim();
    var acctLc = accountFilter.toLowerCase();
    var includeReimb = Boolean(opts.includeReimbursable);
    var statesMap = opts.subscriptionStates || {};

    var part = partitionTransactions(allTransactions, includeReimb);
    var annotated = allTransactions.map(function (t, idx) {
      return Object.assign({}, t, {
        amount_minor: toBigInt(t.amount_minor),
        is_transfer: part.transferIdxs.has(idx),
        is_reimbursable: Boolean(t.is_reimbursable),
        account_label: sanitizeAccountLabel(t.account_label),
      });
    });

    var accountSet = new Set();
    annotated.forEach(function (t) { accountSet.add(t.account_label); });
    var accounts = Array.from(accountSet).sort(function (a, b) {
      return a.toLowerCase().localeCompare(b.toLowerCase());
    });

    var scopedPersonalAllMonths = acctLc
      ? part.personal.filter(function (t) { return t.account_label.toLowerCase() === acctLc; })
      : part.personal;
    var scopedTransfersAllMonths = acctLc
      ? part.transfers.filter(function (t) { return t.account_label.toLowerCase() === acctLc; })
      : part.transfers;
    var scopedReimbAllMonths = acctLc
      ? part.reimbursables.filter(function (t) { return t.account_label.toLowerCase() === acctLc; })
      : part.reimbursables;

    var monthSet = new Set();
    scopedPersonalAllMonths.forEach(function (t) {
      if (t.txn_date && t.txn_date.length >= 7) monthSet.add(t.txn_date.slice(0, 7));
    });
    var availableMonths = Array.from(monthSet).sort().reverse();
    var activeMonth = monthFilter && monthSet.has(monthFilter) ? monthFilter : "";

    var monthlyMap = new Map();
    scopedPersonalAllMonths.forEach(function (t) {
      var mk = String(t.txn_date || "").slice(0, 7);
      if (!mk) return;
      if (!monthlyMap.has(mk)) monthlyMap.set(mk, { income: 0n, spend: 0n });
      var entry = monthlyMap.get(mk);
      if (t.direction === "credit") entry.income += t.amount_minor;
      else entry.spend += t.amount_minor;
    });
    var monthlySeries = Array.from(monthlyMap.keys()).sort().map(function (mk) {
      var e = monthlyMap.get(mk);
      return {
        month: mk,
        income_minor: e.income,
        income_fmt: formatMinor(e.income, code),
        spend_minor: e.spend,
        spend_fmt: formatMinor(e.spend, code),
        net_minor: e.income - e.spend,
        net_fmt: formatMinor(e.income - e.spend, code, true),
      };
    });

    function inMonth(rows) {
      if (!activeMonth) return rows;
      return rows.filter(function (r) { return String(r.txn_date).startsWith(activeMonth); });
    }

    var scopedTxns = inMonth(scopedPersonalAllMonths);
    var scopedTrf = inMonth(scopedTransfersAllMonths);
    var scopedRmb = inMonth(scopedReimbAllMonths);

    var totalIncome = 0n;
    var totalSpend = 0n;
    var debitCount = 0;
    var creditCount = 0;
    var catTotals = new Map();
    var merchantTotals = new Map();

    scopedTxns.forEach(function (t) {
      if (t.direction === "credit") {
        totalIncome += t.amount_minor;
        creditCount += 1;
      } else {
        totalSpend += t.amount_minor;
        debitCount += 1;
        var cat = t.category || "Other";
        if (!catTotals.has(cat)) catTotals.set(cat, { minor: 0n, count: 0 });
        var cs = catTotals.get(cat);
        cs.minor += t.amount_minor;
        cs.count += 1;

        var mName = t.merchant || "Unknown";
        var mk = mName.toLowerCase();
        if (!merchantTotals.has(mk)) {
          merchantTotals.set(mk, { merchant: mName, category: cat, minor: 0n, count: 0 });
        }
        var ms = merchantTotals.get(mk);
        ms.minor += t.amount_minor;
        ms.count += 1;
      }
    });

    var netSavings = totalIncome - totalSpend;
    var savingsRate = totalIncome > 0n ? pctTenthsStr(netSavings, totalIncome) : null;

    var exclTrfMinor = 0n;
    scopedTrf.forEach(function (t) { exclTrfMinor += t.amount_minor; });
    var exclRmbMinor = 0n;
    scopedRmb.forEach(function (t) {
      if (t.direction === "debit") exclRmbMinor += t.amount_minor;
    });

    var orderedCats = Array.from(catTotals.entries()).sort(function (a, b) {
      if (b[1].minor !== a[1].minor) return b[1].minor > a[1].minor ? 1 : -1;
      return a[0].localeCompare(b[0]);
    });
    var shares = allocatePercentagesTenths(orderedCats.map(function (kv) { return kv[1].minor; }));
    var categories = orderedCats.map(function (kv, idx) {
      return {
        category: kv[0],
        slug: CATEGORY_SLUGS[kv[0]] || "other",
        amount_minor: kv[1].minor,
        amount: decimalStr(kv[1].minor),
        amount_fmt: formatMinor(kv[1].minor, code),
        count: kv[1].count,
        share_pct: shares[idx],
      };
    });

    var topMerchants = Array.from(merchantTotals.values())
      .sort(function (a, b) {
        if (b.minor !== a.minor) return b.minor > a.minor ? 1 : -1;
        return a.merchant.toLowerCase().localeCompare(b.merchant.toLowerCase());
      })
      .slice(0, 10)
      .map(function (m) {
        return {
          merchant: m.merchant,
          category: m.category,
          slug: CATEGORY_SLUGS[m.category] || "other",
          count: m.count,
          amount_minor: m.minor,
          amount_fmt: formatMinor(m.minor, code),
          share_pct: pctTenthsStr(m.minor, totalSpend),
        };
      });

    var mom = buildMomComparison(scopedPersonalAllMonths, code, activeMonth);
    var subscriptions = detectSubscriptions(scopedPersonalAllMonths, statesMap, code);
    var renewals = buildUpcomingRenewals(subscriptions, code, opts.asOf);
    var duplicates = detectDuplicates(scopedPersonalAllMonths, code);
    var anomalies = detectAnomalies(scopedPersonalAllMonths, code, activeMonth);
    var priceHikes = subscriptions.subscriptions.filter(function (s) {
      return s.price_hike && s.status === "active";
    });

    return {
      currency: code,
      currency_symbol: SUPPORTED_CURRENCIES[code],
      accounts: accounts,
      available_months: availableMonths,
      active_month: activeMonth,
      active_account: accountFilter,
      include_reimbursable: includeReimb,
      annotated_transactions: annotated,
      summary: {
        transaction_count: scopedTxns.length,
        debit_count: debitCount,
        credit_count: creditCount,
        excluded_transfers_count: scopedTrf.length,
        excluded_transfers_minor: exclTrfMinor,
        excluded_transfers_fmt: formatMinor(exclTrfMinor, code),
        excluded_reimbursable_count: scopedRmb.length,
        excluded_reimbursable_minor: exclRmbMinor,
        excluded_reimbursable_fmt: formatMinor(exclRmbMinor, code),
        total_income_minor: totalIncome,
        total_income: decimalStr(totalIncome),
        total_income_fmt: formatMinor(totalIncome, code),
        total_spend_minor: totalSpend,
        total_spend: decimalStr(totalSpend),
        total_spend_fmt: formatMinor(totalSpend, code),
        net_savings_minor: netSavings,
        net_savings: decimalStr(netSavings),
        net_savings_fmt: formatMinor(netSavings, code, true),
        savings_rate_pct: savingsRate,
        categories: categories,
        monthly_series: monthlySeries,
        top_merchants: topMerchants,
        mom: mom,
      },
      subscriptions: subscriptions,
      renewals: renewals,
      duplicates: duplicates,
      anomalies: anomalies,
      price_hikes: priceHikes,
      alert_count: duplicates.count + anomalies.count + priceHikes.length,
    };
  }

  /* ------------------------------------------------------------------------
   * Formula-Safe CSV & Exact-Decimal JSON Exports
   * ------------------------------------------------------------------------ */

  function sanitizeCsvCell(value) {
    if (value === null || value === undefined) return "";
    var text = String(value).replace(/\x00/g, "");
    if (!text) return "";
    var stripped = text.replace(/^ +/, "");
    if (
      DANGEROUS_CSV_PREFIXES.indexOf(text.charAt(0)) !== -1 ||
      (stripped && DANGEROUS_CSV_PREFIXES.indexOf(stripped.charAt(0)) !== -1)
    ) {
      return "'" + text;
    }
    return text;
  }

  function escapeCsvField(value) {
    var safe = sanitizeCsvCell(value);
    if (/[",\r\n]/.test(safe)) {
      return "\"" + safe.replace(/"/g, "\"\"") + "\"";
    }
    return safe;
  }

  function exportTransactionsCsv(transactions) {
    var header = ["Date", "Merchant", "Description", "Direction", "Amount", "Currency", "Category", "Account", "Reimbursable", "Transfer", "Reference"];
    var lines = [header.map(escapeCsvField).join(",")];
    for (var i = 0; i < transactions.length; i += 1) {
      var t = transactions[i];
      var row = [
        t.txn_date || "",
        t.merchant || "",
        t.description || "",
        t.direction || "",
        decimalStr(t.amount_minor || 0n),
        t.currency || "",
        t.category || "",
        t.account_label || DEFAULT_ACCOUNT_LABEL,
        t.is_reimbursable ? "yes" : "no",
        t.is_transfer ? "yes" : "no",
        t.reference || "",
      ];
      lines.push(row.map(escapeCsvField).join(","));
    }
    return lines.join("\n") + "\n";
  }

  function exportReportJson(report) {
    return JSON.stringify(
      report,
      function (_key, value) {
        return typeof value === "bigint" ? value.toString() : value;
      },
      2
    );
  }

  /* ------------------------------------------------------------------------
   * Fictional Multi-Account Demo Bundle for Alex (INR / USD / EUR / GBP)
   * ------------------------------------------------------------------------ */

  function generateDemoBundle(currency) {
    var code = normalizeCurrencyCode(currency);
    var presets = {
      INR: { salary: "78500.00", netflix_old: "649.00", netflix_new: "799.00", spotify: "119.00", cloud_old: "249.00", cloud_new: "299.00", chatgpt: "1999.00", gym: "1499.00", icloud: "75.00", domain: "1200.00", coffee_dup: "340.00", cab_dup: "485.00", swiggy_1: "520.00", swiggy_2: "780.50", swiggy_3: "415.00", zomato: "690.00", grocery: "2340.75", rent: "22000.00", electric: "1840.25", fiber: "999.00", amazon_1: "2499.00", amazon_2: "1649.50", amazon_ref: "899.00", pharmacy: "640.00", metro: "450.00", cinema: "720.00", sweep: 1500000n, shop1: 69900n, shop2: 84900n, spike: 649900n, flight: 845000n },
      USD: { salary: "4850.00", netflix_old: "15.49", netflix_new: "19.99", spotify: "11.99", cloud_old: "9.99", cloud_new: "12.99", chatgpt: "20.00", gym: "45.00", icloud: "2.99", domain: "36.00", coffee_dup: "6.75", cab_dup: "18.50", swiggy_1: "24.20", swiggy_2: "31.80", swiggy_3: "19.40", zomato: "28.90", grocery: "112.45", rent: "1450.00", electric: "84.30", fiber: "65.00", amazon_1: "79.99", amazon_2: "42.50", amazon_ref: "25.00", pharmacy: "31.20", metro: "33.00", cinema: "29.50", sweep: 65000n, shop1: 2499n, shop2: 2999n, spike: 24999n, flight: 38500n },
      EUR: { salary: "4200.00", netflix_old: "13.99", netflix_new: "17.99", spotify: "10.99", cloud_old: "8.99", cloud_new: "11.99", chatgpt: "22.00", gym: "39.00", icloud: "2.99", domain: "32.00", coffee_dup: "5.60", cab_dup: "16.40", swiggy_1: "21.50", swiggy_2: "29.10", swiggy_3: "17.80", zomato: "24.30", grocery: "98.60", rent: "1280.00", electric: "76.40", fiber: "49.00", amazon_1: "68.90", amazon_2: "37.50", amazon_ref: "21.00", pharmacy: "26.80", metro: "49.00", cinema: "24.00", sweep: 55000n, shop1: 2250n, shop2: 2790n, spike: 21900n, flight: 32000n },
      GBP: { salary: "3650.00", netflix_old: "10.99", netflix_new: "15.99", spotify: "11.99", cloud_old: "7.99", cloud_new: "10.99", chatgpt: "20.00", gym: "34.99", icloud: "2.99", domain: "28.00", coffee_dup: "4.85", cab_dup: "14.20", swiggy_1: "18.40", swiggy_2: "26.30", swiggy_3: "15.90", zomato: "22.10", grocery: "86.50", rent: "1150.00", electric: "69.25", fiber: "38.00", amazon_1: "59.99", amazon_2: "31.75", amazon_ref: "19.99", pharmacy: "21.40", metro: "42.00", cinema: "21.00", sweep: 45000n, shop1: 1899n, shop2: 2350n, spike: 18999n, flight: 27500n },
    };
    var p = presets[code];
    var sym = SUPPORTED_CURRENCIES[code];
    var csvRows = [
      ["Date", "Narration", "Debit", "Credit", "Reference"],
      ["01/09/2026", "NEFT/ACME TECH PAYROLL/ALEX SALARY", "", sym + p.salary, "SAL2609"],
      ["02/09/2026", "ACH DR/RIVERWOOD APARTMENTS RENT", sym + p.rent, "", "RNT2609"],
      ["03/09/2026", "UPI/6091002211/NETFLIX/netflix@axis/AutoPay", sym + p.netflix_old, "", "NF2609"],
      ["05/09/2026", "UPI/6091002219/SPOTIFY/spotify@hdfc/AutoPay", sym + p.spotify, "", "SP2609"],
      ["06/09/2026", "CARD TXN CLOUDVAULT PRO HOSTING", sym + p.cloud_old, "", "CV2609"],
      ["07/09/2026", "UPI/6091002240/DOMAINHOST PRO/pay@icici", sym + p.domain, "", "DH2609"],
      ["09/09/2026", "POS 4412XX GYMPULSE FITNESS", sym + p.gym, "", "GM2609"],
      ["10/09/2026", "APPLE.COM/BILL ICLOUD STORAGE", sym + p.icloud, "", "IC2609"],
      ["11/09/2026", "OPENAI *CHATGPT PLUS", sym + p.chatgpt, "", "CG2609"],
      ["14/09/2026", "UPI/6091003001/SWIGGY/swiggy@ybl/Order", sym + p.swiggy_1, "", "SW2609A"],
      ["16/09/2026", "ACT FIBERNET BROADBAND BILL", sym + p.fiber, "", "FB2609"],
      ["18/09/2026", "FRESHMART SUPERMARKET GROCERY", sym + p.grocery, "", "GR2609"],
      ["20/09/2026", "CITY ELECTRICITY UTILITY BILL", sym + p.electric, "", "EL2609"],
      ["24/09/2026", "AMZN MKTP IN*9X2K1 ELECTRONICS", sym + p.amazon_1, "", "AM2609"],
      ["01/10/2026", "NEFT/ACME TECH PAYROLL/ALEX SALARY", "", sym + p.salary, "SAL2610"],
      ["02/10/2026", "ACH DR/RIVERWOOD APARTMENTS RENT", sym + p.rent, "", "RNT2610"],
      ["03/10/2026", "UPI/6101004411/NETFLIX/netflix@axis/AutoPay", sym + p.netflix_old, "", "NF2610"],
      ["05/10/2026", "UPI/6101004419/SPOTIFY/spotify@hdfc/AutoPay", sym + p.spotify, "", "SP2610"],
      ["06/10/2026", "CARD TXN CLOUDVAULT PRO HOSTING", sym + p.cloud_old, "", "CV2610"],
      ["09/10/2026", "POS 4412XX GYMPULSE FITNESS", sym + p.gym, "", "GM2610"],
      ["10/10/2026", "APPLE.COM/BILL ICLOUD STORAGE", sym + p.icloud, "", "IC2610"],
      ["11/10/2026", "OPENAI *CHATGPT PLUS", sym + p.chatgpt, "", "CG2610"],
      ["13/10/2026", "UPI/6101005112/ZOMATO/zomato@okaxis/Dinner", sym + p.zomato, "", "ZM2610"],
      ["16/10/2026", "ACT FIBERNET BROADBAND BILL", sym + p.fiber, "", "FB2610"],
      ["19/10/2026", "FRESHMART SUPERMARKET GROCERY", sym + p.grocery, "", "GR2610"],
      ["21/10/2026", "CITY ELECTRICITY UTILITY BILL", sym + p.electric, "", "EL2610"],
      ["23/10/2026", "APOLLO PHARMACY HEALTHCARE", sym + p.pharmacy, "", "PH2610"],
      ["26/10/2026", "PVR CINEMA MOVIE TICKETS", sym + p.cinema, "", "CN2610"],
      ["01/11/2026", "NEFT/ACME TECH PAYROLL/ALEX SALARY", "", sym + p.salary, "SAL2611"],
      ["02/11/2026", "ACH DR/RIVERWOOD APARTMENTS RENT", sym + p.rent, "", "RNT2611"],
      ["03/11/2026", "UPI/6111007711/NETFLIX/netflix@axis/AutoPay", sym + p.netflix_new, "", "NF2611"],
      ["05/11/2026", "UPI/6111007719/SPOTIFY/spotify@hdfc/AutoPay", sym + p.spotify, "", "SP2611"],
      ["06/11/2026", "CARD TXN CLOUDVAULT PRO HOSTING", sym + p.cloud_old, "", "CV2611"],
      ["09/11/2026", "POS 4412XX GYMPULSE FITNESS", sym + p.gym, "", "GM2611"],
      ["10/11/2026", "APPLE.COM/BILL ICLOUD STORAGE", sym + p.icloud, "", "IC2611"],
      ["11/11/2026", "OPENAI *CHATGPT PLUS", sym + p.chatgpt, "", "CG2611"],
      ["14/11/2026", "UPI/6111008021/QUICKRIDE CAB/qr@ybl/Ride", sym + p.cab_dup, "", "QR2611A"],
      ["15/11/2026", "UPI/6111008098/QUICKRIDE CAB/qr@ybl/Ride", sym + p.cab_dup, "", "QR2611B"],
      ["16/11/2026", "ACT FIBERNET BROADBAND BILL", sym + p.fiber, "", "FB2611"],
      ["18/11/2026", "METRO RAIL COMMUTE PASS", sym + p.metro, "", "MT2611"],
      ["20/11/2026", "CITY ELECTRICITY UTILITY BILL", sym + p.electric, "", "EL2611"],
      ["22/11/2026", "AMZN MKTP IN*4P8Q9 HOME GOODS", sym + p.amazon_2, "", "AM2611"],
      ["25/11/2026", "AMAZON REFUND ORDER #4P8Q9", "", sym + p.amazon_ref, "RF2611"],
      ["27/11/2026", "UPI/6111009911/SWIGGY/swiggy@ybl/Lunch", sym + p.swiggy_2, "", "SW2611"],
      ["01/12/2026", "NEFT/ACME TECH PAYROLL/ALEX SALARY", "", sym + p.salary, "SAL2612"],
      ["02/12/2026", "ACH DR/RIVERWOOD APARTMENTS RENT", sym + p.rent, "", "RNT2612"],
      ["03/12/2026", "UPI/6121001111/NETFLIX/netflix@axis/AutoPay", sym + p.netflix_new, "", "NF2612"],
      ["05/12/2026", "UPI/6121001119/SPOTIFY/spotify@hdfc/AutoPay", sym + p.spotify, "", "SP2612"],
      ["06/12/2026", "CARD TXN CLOUDVAULT PRO HOSTING", sym + p.cloud_new, "", "CV2612"],
      ["07/12/2026", "UPI/6121001140/DOMAINHOST PRO/pay@icici", sym + p.domain, "", "DH2612"],
      ["09/12/2026", "POS 4412XX GYMPULSE FITNESS", sym + p.gym, "", "GM2612"],
      ["10/12/2026", "APPLE.COM/BILL ICLOUD STORAGE", sym + p.icloud, "", "IC2612"],
      ["11/12/2026", "OPENAI *CHATGPT PLUS", sym + p.chatgpt, "", "CG2612"],
      ["12/12/2026", "POS 4412XX BLUETOKEN COFFEE", sym + p.coffee_dup, "", "BT2612A"],
      ["12/12/2026", "POS 4412XX BLUETOKEN COFFEE", sym + p.coffee_dup, "", "BT2612B"],
      ["15/12/2026", "UPI/6121002310/SWIGGY/swiggy@ybl/Order", sym + p.swiggy_3, "", "SW2612"],
      ["16/12/2026", "ACT FIBERNET BROADBAND BILL", sym + p.fiber, "", "FB2612"],
      ["18/12/2026", "FRESHMART SUPERMARKET GROCERY", sym + p.grocery, "", "GR2612"],
      ["20/12/2026", "CITY ELECTRICITY UTILITY BILL", sym + p.electric, "", "EL2612"],
      ["21/12/2026", "AMZN MKTP IN*7K3M2 WINTER JACKET", sym + p.amazon_1, "", "AM2612"],
    ];

    var csvText = csvRows.map(function (r) { return r.join(","); }).join("\n");
    var parsed = parseCsvText(csvText, code, "Main Checking");
    var cardMerchants = new Set(["Amazon", "Amazon Refund", "BlueToken Coffee", "QuickRide Cab", "Swiggy", "Zomato"]);
    var checking = [];
    var card = [];
    parsed.transactions.forEach(function (d) {
      if (cardMerchants.has(d.merchant)) {
        card.push(Object.assign({}, d, { account_label: "Rewards Credit Card" }));
      } else {
        checking.push(Object.assign({}, d, { account_label: "Main Checking" }));
      }
    });

    var savings = [];
    [["2026-10", "2610"], ["2026-11", "2611"], ["2026-12", "2612"]].forEach(function (pair) {
      checking.push({
        txn_date: pair[0] + "-04",
        description: "IMPS/INTERNAL TRANSFER TO SAVINGS VAULT",
        merchant: "Savings Vault",
        amount_minor: p.sweep,
        direction: "debit",
        currency: code,
        reference: "TRF" + pair[1] + "A",
        account_label: "Main Checking",
        is_reimbursable: false,
      });
      savings.push({
        txn_date: pair[0] + "-04",
        description: "IMPS/FROM MAIN CHECKING ACCOUNT",
        merchant: "Main Checking",
        amount_minor: p.sweep,
        direction: "credit",
        currency: code,
        reference: "TRF" + pair[1] + "B",
        account_label: "Savings Vault",
        is_reimbursable: false,
      });
    });

    card.push(
      { txn_date: "2026-09-29", description: "FLIPKART RETAIL DESK LAMP", merchant: "Flipkart", amount_minor: p.shop1, direction: "debit", currency: code, reference: "FK2609", account_label: "Rewards Credit Card", is_reimbursable: false },
      { txn_date: "2026-10-17", description: "MYNTRA APPAREL BASICS", merchant: "Myntra", amount_minor: p.shop2, direction: "debit", currency: code, reference: "MY2610", account_label: "Rewards Credit Card", is_reimbursable: false },
      { txn_date: "2026-12-19", description: "AMZN MKTP IN*8R5T2 STUDIO HEADPHONES", merchant: "Amazon", amount_minor: p.spike, direction: "debit", currency: code, reference: "AM2612H", account_label: "Rewards Credit Card", is_reimbursable: false },
      { txn_date: "2026-12-14", description: "INDIGO AIRLINE CLIENT SUMMIT FLIGHT (REIMBURSABLE)", merchant: "Indigo", amount_minor: p.flight, direction: "debit", currency: code, reference: "RMB2612", account_label: "Rewards Credit Card", is_reimbursable: true }
    );

    return [
      { filename: "alex-main-checking-" + code.toLowerCase() + ".csv", account: "Main Checking", drafts: checking },
      { filename: "alex-rewards-card-" + code.toLowerCase() + ".csv", account: "Rewards Credit Card", drafts: card },
      { filename: "alex-savings-vault-" + code.toLowerCase() + ".csv", account: "Savings Vault", drafts: savings },
    ];
  }

  window.SubGuardFinance = {
    SUPPORTED_CURRENCIES: SUPPORTED_CURRENCIES,
    CURRENCY_LABELS: CURRENCY_LABELS,
    DEFAULT_ACCOUNT_LABEL: DEFAULT_ACCOUNT_LABEL,
    DEFAULT_CATEGORIES: DEFAULT_CATEGORIES,
    CATEGORY_SLUGS: CATEGORY_SLUGS,
    toBigInt: toBigInt,
    roundDivBigInt: roundDivBigInt,
    normalizeCurrencyCode: normalizeCurrencyCode,
    parseAmountToMinor: parseAmountToMinor,
    decimalStr: decimalStr,
    formatMinor: formatMinor,
    formatCompactMinor: formatCompactMinor,
    allocatePercentagesTenths: allocatePercentagesTenths,
    pctTenthsStr: pctTenthsStr,
    monthlyEquivalentMinor: monthlyEquivalentMinor,
    annualEquivalentMinor: annualEquivalentMinor,
    todayIsoLocal: todayIsoLocal,
    addMonths: addMonths,
    advanceRenewalDate: advanceRenewalDate,
    sanitizeAccountLabel: sanitizeAccountLabel,
    isSelfTransferNarration: isSelfTransferNarration,
    normalizeMerchant: normalizeMerchant,
    categorizeTransaction: categorizeTransaction,
    computeFingerprint: computeFingerprint,
    sha256Hex: sha256Hex,
    parseCsvText: parseCsvText,
    detectInternalTransferIndices: detectInternalTransferIndices,
    buildFullReport: buildFullReport,
    sanitizeCsvCell: sanitizeCsvCell,
    exportTransactionsCsv: exportTransactionsCsv,
    exportReportJson: exportReportJson,
    generateDemoBundle: generateDemoBundle,
  };
})();
