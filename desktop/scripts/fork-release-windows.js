// Fork-only helper for Windows x64 cloud releases (version resolution, artifact/manifest verification).
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const yaml = require("js-yaml");
const semver = require("semver");

function resolveVersion({ baseVersion, runNumber, override = "", existingTags = [] }) {
  const cleanOverride = String(override || "").trim().replace(/^v/, "");
  if (cleanOverride) {
    if (semver.valid(cleanOverride) !== cleanOverride) {
      throw new Error(`Invalid SemVer override: ${cleanOverride}`);
    }
    return cleanOverride;
  }
  const parsed = semver.parse(baseVersion);
  if (!parsed) throw new Error(`Invalid base version: ${baseVersion}`);
  const run = Number.parseInt(String(runNumber || "1"), 10);
  if (!Number.isInteger(run) || run < 1) throw new Error(`Invalid runNumber: ${runNumber}`);

  const baseCore = `${parsed.major}.${parsed.minor}.${parsed.patch}`;
  const prefix = parsed.prerelease.length
    ? `${baseCore}-${parsed.prerelease.join(".")}.custom`
    : `${baseCore}-custom`;

  const existing = existingTags
    .map((tag) => (typeof tag === "string" && tag.startsWith("v") ? tag.slice(1) : ""))
    .filter((v) => semver.valid(v) === v);
  const highest = existing.sort(semver.rcompare)[0] || null;

  let counter = run;
  let candidate = `${prefix}.${counter}`;
  while (existing.includes(candidate) || (highest && !semver.gt(candidate, highest))) {
    counter += 1;
    candidate = `${prefix}.${counter}`;
    if (counter > run + 1000) throw new Error("Unable to compute strictly newer version");
  }
  return candidate;
}

async function hashFile(file, algorithm, encoding) {
  const hash = crypto.createHash(algorithm);
  for await (const chunk of fs.createReadStream(file)) hash.update(chunk);
  return hash.digest(encoding);
}

async function verifyDist(distDir, version) {
  const exeName = `Freehand-Setup-${version}.exe`;
  const blockmapName = `${exeName}.blockmap`;
  const manifestName = "latest.yml";
  const exePath = path.join(distDir, exeName);
  const blockmapPath = path.join(distDir, blockmapName);
  const manifestPath = path.join(distDir, manifestName);

  for (const [name, p] of [[exeName, exePath], [blockmapName, blockmapPath], [manifestName, manifestPath]]) {
    if (!fs.existsSync(p) || !fs.statSync(p).isFile() || fs.statSync(p).size === 0) {
      throw new Error(`Missing or empty Windows build artifact: ${name}`);
    }
  }

  const info = yaml.load(fs.readFileSync(manifestPath, "utf8"));
  if (!info || info.version !== version || !Array.isArray(info.files)) {
    throw new Error(`Invalid latest.yml version (expected ${version}, got ${info && info.version})`);
  }
  const actualSha512 = await hashFile(exePath, "sha512", "base64");
  const actualSize = fs.statSync(exePath).size;
  const entry = info.files.find((f) => f && f.url === exeName);
  if (!entry || entry.sha512 !== actualSha512 || (entry.size !== undefined && entry.size !== actualSize)) {
    throw new Error(`latest.yml does not match built ${exeName} hash/size`);
  }

  info.freehandUpdateChannel = "preview";
  fs.writeFileSync(manifestPath, yaml.dump(info, { lineWidth: 110 }), "utf8");

  const files = [exeName, blockmapName, manifestName].sort();
  const lines = [];
  for (const name of files) {
    lines.push(`${await hashFile(path.join(distDir, name), "sha256", "hex")}  ${name}`);
  }
  fs.writeFileSync(path.join(distDir, "SHA256SUMS-windows.txt"), lines.join("\n") + "\n", "utf8");
  return { exeName, blockmapName, manifestName, size: actualSize, sha512: actualSha512 };
}

function fetchExistingTags(repo) {
  if (!repo || !process.env.GH_TOKEN) return [];
  const raw = execFileSync("gh", ["api", "--paginate", "--slurp", `repos/${repo}/releases?per_page=100`], {
    encoding: "utf8",
    stdio: ["ignore", "pipe", "pipe"],
  });
  return JSON.parse(raw).flat().filter((r) => !r.draft).map((r) => r.tag_name);
}

if (require.main === module) {
  const [cmd, ...args] = process.argv.slice(2);
  Promise.resolve().then(async () => {
    if (cmd === "resolve-version") {
      const pkg = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "package.json"), "utf8"));
      const version = resolveVersion({
        baseVersion: pkg.version,
        runNumber: args[0] || process.env.GITHUB_RUN_NUMBER || "1",
        override: args[1] || "",
        existingTags: fetchExistingTags(process.env.GITHUB_REPOSITORY),
      });
      process.stdout.write(version + "\n");
      return;
    }
    if (cmd === "verify") {
      const [distDir, version] = args;
      const summary = await verifyDist(distDir, version);
      process.stdout.write(JSON.stringify(summary) + "\n");
      return;
    }
    throw new Error("Usage: fork-release-windows.js <resolve-version|verify> ...");
  }).catch((err) => {
    console.error(err.message);
    process.exitCode = 1;
  });
}

module.exports = { resolveVersion, verifyDist };
