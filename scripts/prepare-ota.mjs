import fs from "node:fs";
import path from "node:path";

const root = process.cwd();
const srcDir = path.join(root, "static");
const outDir = path.join(root, "dist");

fs.rmSync(outDir, { recursive: true, force: true });
fs.mkdirSync(outDir, { recursive: true });
fs.cpSync(srcDir, outDir, { recursive: true });

const pkg = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8"));
const bundleId = process.env.GITHUB_SHA
  ? `${pkg.version}-${process.env.GITHUB_SHA.slice(0, 7)}`
  : `${pkg.version}-local`;

const manifest = {
  bundleId,
  version: pkg.version,
  builtAt: new Date().toISOString(),
  minNativeVersion: "0.6.0",
};

fs.writeFileSync(path.join(outDir, "version.json"), JSON.stringify(manifest, null, 2));
console.log(`Staged cue (all) OTA bundle ${bundleId} -> dist/`);
