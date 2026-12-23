// Suggestions in the browser (Phase 11): the empty chat opens with what suits the hour and the
// city's weather (live Open-Meteo), and "order something" gets Genie's question plus the top
// suggestion. Saves docs/screens/suggestions-*.png.
//
//   TWIGGY_URL=http://localhost:8010 node e2e/suggestions.mjs
import { mkdirSync } from "node:fs";
import { chromium } from "playwright";

const BASE = process.env.TWIGGY_URL ?? "http://localhost:8000";
const OUT = new URL("../../docs/screens/", import.meta.url).pathname;
mkdirSync(OUT, { recursive: true });
const step = (s) => console.log(`· ${s}`);

const browser = await chromium.launch();
const page = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();

const email = `picks-${Date.now()}@example.com`;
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

await page.getByRole("link", { name: "Chat" }).click();
const opener = page.locator(".opener");
await opener.waitFor();
step(`opener: ${await opener.innerText()}`);
const picks = await page.locator("button.pick").allInnerTexts();
if (!picks.length) throw new Error("no suggestion buttons");
step(`picks: ${picks.join(" | ")}`);
await page.screenshot({ path: `${OUT}suggestions-1-opener.png` });

await page.getByPlaceholder("Ask Genie for food…").fill("order something");
await page.keyboard.press("Enter");
const reply = page.locator(".msg.genie .bubble").last();
await page.waitForFunction(
  () => [...document.querySelectorAll(".msg.genie .bubble")].some((b) => /in the mood for/.test(b.textContent ?? "")),
  null,
  { timeout: 120_000 },
);
const text = await reply.innerText();
if (!/time in Bengaluru|in Bengaluru/.test(text)) throw new Error(`no suggestion in: ${text}`);
step(`Genie: ${text.replace(/\n+/g, " / ")}`);
await page.screenshot({ path: `${OUT}suggestions-2-genie.png` });
await browser.close();
