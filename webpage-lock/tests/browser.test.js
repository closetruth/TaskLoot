// 运行：node tests/browser.test.js
"use strict";
const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

function findBrowser() {
  const candidates =
    process.platform === "win32"
      ? [
          process.env.CHROME_PATH,
          "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
          "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
          "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
        ]
      : [
          process.env.CHROME_PATH,
          "/usr/bin/google-chrome",
          "/usr/bin/chromium",
          "/usr/bin/chromium-browser",
        ];

  return candidates.find((candidate) => candidate && fs.existsSync(candidate));
}

const browser = findBrowser();
if (!browser) {
  console.error("browser.test.js: Chrome/Edge not found");
  process.exit(1);
}

const pageUrl = pathToFileURL(
  path.join(__dirname, "browser", "lock_hide.html")
).href;
const profileDir = fs.mkdtempSync(path.join(__dirname, ".browser-profile-"));

let run;
try {
  run = spawnSync(
    browser,
    [
      "--headless=new",
      "--disable-gpu",
      "--disable-extensions",
      "--no-first-run",
      "--no-default-browser-check",
      "--allow-file-access-from-files",
      "--user-data-dir=" + profileDir,
      "--virtual-time-budget=5000",
      "--dump-dom",
      pageUrl,
    ],
    { encoding: "utf8", timeout: 30000 }
  );
} finally {
  fs.rmSync(profileDir, { recursive: true, force: true });
}

const output = run.stdout || "";
const match = output.match(
  /<pre id="browser-test-result">([\s\S]*?)<\/pre>/
);
const result = match ? match[1].replace(/&lt;/g, "<").replace(/&gt;/g, ">") : "";

if (run.status !== 0 || !result) {
  console.error("browser.test.js: browser run failed");
  if (run.error) console.error(run.error.message);
  if (run.stderr) console.error(run.stderr.trim());
  process.exit(1);
}

if (result !== "PASS") {
  console.error(result);
  process.exit(1);
}

console.log("browser.test.js: all passed");
