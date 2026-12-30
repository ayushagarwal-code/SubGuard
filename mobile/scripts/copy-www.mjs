import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, "..");
const outDir = path.join(rootDir, "www");

const RUNTIME_ENTRIES = [
  "index.html",
  "styles.css",
  "guide.css",
  "guide.js",
  "theme.js",
  "finance.js",
  "store.js",
  "app.js",
  "release-update.js",
  "manifest.webmanifest",
  "sw.js",
  "icons",
];

fs.rmSync(outDir, { recursive: true, force: true });
fs.mkdirSync(outDir, { recursive: true });

for (const entry of RUNTIME_ENTRIES) {
  const src = path.join(rootDir, entry);
  const dst = path.join(outDir, entry);
  if (!fs.existsSync(src)) {
    throw new Error(`Missing runtime asset: ${entry}`);
  }
  fs.cpSync(src, dst, { recursive: true });
}

console.log(`Synced ${RUNTIME_ENTRIES.length} entries to ${outDir}`);
