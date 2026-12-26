// Use the host SDK's Vite plugins and common components in an isolated tree.
import { cpSync, copyFileSync, mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const app = fileURLToPath(new URL("../", import.meta.url));
if (!process.argv[2]) throw new Error("Usage: node console/build-app.mjs <Elysium-OS SDK>");
const sdk = resolve(process.argv[2]);
const base = join(sdk, "apps/console");
mkdirSync(join(sdk, ".tmp"), { recursive: true });
const work = mkdtempSync(join(sdk, ".tmp/chat-"));
try {
  copyFileSync(join(base, "build-apps.mjs"), join(work, "build-apps.mjs"));
  cpSync(join(base, "src"), join(work, "src"), { recursive: true });
  cpSync(join(app, "console/src"), join(work, "src"), { recursive: true });
  execFileSync(process.execPath, [join(work, "build-apps.mjs"), "chat", join(app, "assets")],
    { cwd: sdk, stdio: "inherit" });
  const file = "elysium-chat.js";
  mkdirSync(join(app, ".tmp"), { recursive: true });
  copyFileSync(join(work, "dist/assets", file), join(app, ".tmp", file));
} finally {
  rmSync(work, { recursive: true, force: true });
}
