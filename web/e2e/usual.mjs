// "Your usual" in a real browser (Phase 10): sign up, give the account a past order delivered
// twice (core.seed.history, through the real order path), then order the usual from the chat's
// suggestion and confirm it. Saves screenshots to docs/screens/usual-*.png.
//
//   TWIGGY_URL=http://localhost:8010 node e2e/usual.mjs
//
// The server must be running against the same database as DATABASE_URL, with a model configured.
import { execFileSync } from "node:child_process";
import { mkdirSync } from "node:fs";
import { chromium } from "playwright";

const BASE = process.env.TWIGGY_URL ?? "http://localhost:8000";
const OUT = new URL("../../docs/screens/", import.meta.url).pathname;
const ROOT = new URL("../../", import.meta.url).pathname;
mkdirSync(OUT, { recursive: true });
const step = (s) => console.log(`· ${s}`);

const browser = await chromium.launch();
const page = await (
  await browser.newContext({ viewport: { width: 1280, height: 800 } })
).newPage();
const shot = (name) => page.screenshot({ path: `${OUT}usual-${name}.png` });

// 1. a veg user with a peanut allergy, in Bengaluru
const email = `usual-${Date.now()}@example.com`;
await page.goto(`${BASE}/signup`);
await page.getByLabel("Email").fill(email);
await page.getByLabel("Password").fill("password123");
await page.getByLabel("Diet").selectOption("veg");
await page.getByRole("button", { name: "Peanut" }).click();
await page.getByRole("button", { name: "Create account" }).click();
await page.getByRole("heading", { name: "Profile" }).waitFor();
await page.getByLabel("City", { exact: true }).selectOption("Bengaluru");
await page.getByLabel("Address line").fill("12 MG Road");
await page.getByRole("button", { name: "Save" }).click();
await page.getByText("Saved.").waitFor();
step(`signed up ${email}`);

// 2. history: dosa + upma from Sweet Corner 85, delivered twice
execFileSync(
  "uv",
  [
    "run",
    "--inexact",
    "python",
    "-m",
    "core.seed.history",
    "--email",
    email,
    "--basket",
    "D2114:2,D2115",
  ],
  {
    cwd: ROOT,
    stdio: "inherit",
  },
);

// 3. the chat offers the usual
await page.getByRole("link", { name: "Chat" }).click();
const usual = page.locator("button.usual").first();
await usual.waitFor();
step(`suggested: ${await usual.innerText()}`);
await shot("1-suggested");

// 4. one click: Genie fills the cart from the usual and shows the summary
await usual.click();
const card = page.locator(".preview");
await card.waitFor({ timeout: 120_000 });
const bubble = await page.locator(".msg.genie .bubble").last().innerText();
if (!bubble.includes("Your usual from Sweet Corner 85?"))
  throw new Error(`unexpected reply: ${bubble}`);
step(`summary: ${await card.locator("dd.total").innerText()}`);
await shot("2-summary");

// 5. confirm through the same gate as any order
await card.getByRole("button", { name: /Confirm/ }).click();
await page
  .locator(".bubble", { hasText: "Order placed" })
  .waitFor({ timeout: 120_000 });
await page.locator(".tracker .stepper").waitFor();
step("order placed");
await shot("3-placed");
await browser.close();
