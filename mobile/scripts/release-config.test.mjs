// Release-build guards for the shell: `pnpm test` (macOS only: PlistBuddy, plutil).
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { pathToFileURL } from "node:url";

const here = new URL(".", import.meta.url).pathname;
const mobile = join(here, "..");
const sourcePlist = join(mobile, "ios/App/App/Info.plist");

const boundDomains = (plist) =>
  JSON.parse(execFileSync("plutil", ["-extract", "WKAppBoundDomains", "json", "-o", "-", plist]));

test("strip-dev-bound-domains drops localhost and keeps every real host", () => {
  const plist = join(mkdtempSync(join(tmpdir(), "bound-")), "Info.plist");
  copyFileSync(sourcePlist, plist);
  // Built products are binary plists; the script must handle that form.
  execFileSync("plutil", ["-convert", "binary1", plist]);
  const before = boundDomains(plist);
  assert.ok(before.includes("localhost"), "dev Info.plist should still list localhost");

  execFileSync("sh", [join(here, "strip-dev-bound-domains.sh"), plist]);

  assert.deepEqual(
    boundDomains(plist),
    before.filter((host) => host !== "localhost"),
  );
});

test("the Xcode project runs the strip script for Release only", () => {
  const pbxproj = readFileSync(join(mobile, "ios/App/App.xcodeproj/project.pbxproj"), "utf8");
  assert.match(pbxproj, /\/\* Strip dev App-Bound Domains \*\/,\n\t\t\t\);/, "phase must be last");
  assert.match(pbxproj, /\[ \\"\$CONFIGURATION\\" = Release \].*strip-dev-bound-domains\.sh/);
});

test("sync:release forces the release guard and an https server", () => {
  const { scripts } = JSON.parse(readFileSync(join(mobile, "package.json"), "utf8"));
  assert.match(scripts["sync:release"], /MOBILE_RELEASE=1/);
  assert.match(scripts["sync:release"], /MOBILE_SERVER_URL=\$\{MOBILE_SERVER_URL:-https:\/\//);
});

function loadNativeConfig(cwd, origin) {
  const url = pathToFileURL(join(mobile, "capacitor.config.ts")).href;
  return JSON.parse(execFileSync(process.execPath, [
    "--input-type=module",
    "--eval",
    'const { default: config } = await import(process.argv[1]); console.log(JSON.stringify(config));',
    url,
  ], { cwd, env: { ...process.env, MOBILE_SERVER_URL: origin, MOBILE_RELEASE: "0" } }));
}

test("production shells can switch between BLNO, Demo and the picker", () => {
  const cwd = mkdtempSync(join(tmpdir(), "academy-native-config-"));
  const blno = "https://blno-academy.courtmastr.com";
  const config = loadNativeConfig(cwd, blno);
  const expectedHosts = [
    "checkout.stripe.com",
    "academy.courtmastr.com",
    "blno-academy.courtmastr.com",
    "demo-academy.courtmastr.com",
  ];

  assert.equal(config.server.url, blno);
  assert.equal(config.server.appStartPath, "/post-login");
  assert.deepEqual(config.server.allowNavigation, expectedHosts);
  assert.equal(config.ios.limitsNavigationsToAppBoundDomains, true);
  const domains = boundDomains(sourcePlist);
  for (const host of expectedHosts) assert.ok(domains.includes(host));
  for (const platform of ["ios", "android"]) {
    assert.equal(config[platform].appendUserAgent, "CourtMastrHub/1");
  }
});

test("local builds keep local sign-in and the two native capabilities are independent", () => {
  const cwd = mkdtempSync(join(tmpdir(), "academy-native-auth-"));
  for (const file of ["ios/App/App/GoogleService-Info.plist", "android/app/google-services.json"]) {
    const full = join(cwd, file);
    mkdirSync(dirname(full), { recursive: true });
    writeFileSync(full, "");
  }

  const local = loadNativeConfig(cwd, "http://localhost:3001");
  assert.deepEqual(local.server.allowNavigation, ["checkout.stripe.com", "demo-academy.courtmastr.com"]);
  const production = loadNativeConfig(cwd, "https://blno-academy.courtmastr.com");
  for (const platform of ["ios", "android"]) {
    assert.equal(local[platform].appendUserAgent, "CourtMastrNativeAuth/1");
    assert.equal(production[platform].appendUserAgent, "CourtMastrHub/1 CourtMastrNativeAuth/1");
  }
});
