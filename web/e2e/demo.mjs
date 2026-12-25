// End-to-end run of the web app in a real browser, with real models: sign up, set an address,
// ask Genie for the reference request, refresh (the thread comes back), confirm, and watch the
// order move. It asserts as it goes, and saves screenshots (and frames for a GIF) to docs/.
//
//   TWIGGY_URL=http://localhost:8010 node e2e/demo.mjs
//
// The server must be running with a model configured (and, to see the tracker move within a
// minute, SIM_SPEED=20).
import { mkdirSync } from "node:fs";
import { chromium } from "playwright";

const BASE = process.env.TWIGGY_URL ?? "http://localhost:8000";
const OUT = new URL("../../docs/screens/", import.meta.url).pathname;
const FRAMES = `${OUT}frames/`;
mkdirSync(FRAMES, { recursive: true });

const browser = await chromium.launch();
const context = await browser.newContext({
  viewport: { width: 1280, height: 800 },
  deviceScaleFactor: 1,
});
const page = await context.newPage();
let frame = 0;
const snap = async (name) => {
  await page.screenshot({ path: `${FRAMES}${String(++frame).padStart(3, "0")}.png` });
  if (name) await page.screenshot({ path: `${OUT}${name}.png` });
};
const step = (s) => console.log(`· ${s}`);

// 1. sign up: veg, peanut allergy
await page.goto(`${BASE}/signup`);
await page.getByLabel("Email").fill(`demo-${Date.now()}@example.com`);
await page.getByLabel("Password").fill("password123");
await page.getByLabel("Diet").selectOption("veg");
await page.getByRole("button", { name: "Peanut" }).click();
await snap("1-signup");
await page.getByRole("button", { name: "Create account" }).click();

// 2. profile: where to deliver
await page.getByRole("heading", { name: "Profile" }).waitFor();
await page.getByLabel("City", { exact: true }).selectOption("Bengaluru");
await page.getByLabel("Address line").fill("12 MG Road");
await snap();
await page.getByRole("button", { name: "Save" }).click();
await page.getByText("Saved.").waitFor();
step("signed up and saved the profile");

// 3. the reference request
await page.getByRole("link", { name: "Chat" }).click();
// the opener: a weather-aware headline when suggestions load, else the plain question
await page.locator(".empty .opener, .empty p").first().waitFor();
await snap("2-empty-chat");
await page.getByRole("button", { name: /Order something spicy/ }).click();
await page.locator(".trace li").first().waitFor({ timeout: 180_000 });
await snap();
const card = page.locator(".preview");
const deadline = Date.now() + 180_000;
while (!(await card.isVisible())) {
  if (Date.now() > deadline) throw new Error("no order summary within 3 minutes");
  if (await page.locator(".msg.err").isVisible()) throw new Error(await page.locator(".msg.err").innerText());
  await page.waitForTimeout(700);
  await snap();
}
const total = await card.locator("dd.total").innerText();
step(`summary shown: ${total}`);
await page.locator(".messages").evaluate((el) => (el.scrollTop = el.scrollHeight));
await snap("3-summary");

// 4. refresh: the conversation and the pending summary come back from the checkpointer
await page.reload();
await card.waitFor();
const restored = await page.locator(".msg").count();
if (restored < 2) throw new Error(`only ${restored} messages after refresh`);
if ((await card.locator("dd.total").innerText()) !== total) throw new Error("summary changed on refresh");
step(`refresh restored ${restored} messages and the summary`);
await snap("4-after-refresh");

// 5. confirm through the gate, then watch the order
await card.getByRole("button", { name: /Confirm/ }).click();
await page.locator(".bubble", { hasText: "Order placed" }).waitFor({ timeout: 120_000 });
await page.locator(".tracker .stepper").waitFor();
await snap("5-placed");
// locally SIM_SPEED=20 moves it within seconds; at real speed (the deployed site) the first
// step, accepted, comes a minute after placing
for (let i = 0; i < 40; i++) {
  await page.waitForTimeout(2500);
  await snap();
  if ((await page.locator(".stepper li.done").count()) >= 2) break;
}
const done = await page.locator(".stepper li.done").count();
if (done < 1) throw new Error("the order never moved past PLACED");
step(`order moved ${done} step(s) along`);
await snap("6-tracking");

// 6. the trace of the placing turn: place_order made by Genie's code, not the model
const lastTrace = page.locator(".msg.genie .trace").last();
if (!(await lastTrace.textContent())?.includes("place_order")) throw new Error("place_order not in the trace");
if (!(await lastTrace.locator("li", { hasText: "place_order" }).textContent())?.includes("Genie (code)"))
  throw new Error("place_order was not made by Genie's code");

// 7. MCP access page
await page.getByRole("link", { name: "MCP access" }).click();
await page.getByRole("button", { name: "Create token" }).click();
await page.getByText("Copy your token now").waitFor();
await snap("7-mcp-token");
step("created an MCP token");

await context.close();
await browser.close();
console.log(`frames: ${frame}, saved to ${OUT}`);
