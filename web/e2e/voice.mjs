// A full order by voice (Phase 11), in a real browser against the real server and models:
// the order is spoken in English, the summary is read aloud, and the "yes" is spoken in
// Hindi ("हाँ कर दो", which the page romanizes to "haan kar do") and goes through the same
// confirmation gate as a typed yes. Saves screenshots to docs/screens/voice-*.png.
//
//   TWIGGY_URL=http://localhost:8010 node e2e/voice.mjs
//
// Headless Chromium has no microphone or speakers, so the Web Speech API is replaced with a
// stand-in before the page loads: "speaking" plays a scripted transcript through the same
// result/end events Chrome fires, and spoken replies are recorded instead of played. All the
// rest (romanizing, sending, Genie, the gate) is the real app. To try the real thing, open
// the chat in Chrome, tap 🎤 and talk.
import { mkdirSync } from "node:fs";
import { chromium } from "playwright";

const BASE = process.env.TWIGGY_URL ?? "http://localhost:8000";
const OUT = new URL("../../docs/screens/", import.meta.url).pathname;
mkdirSync(OUT, { recursive: true });
const step = (s) => console.log(`· ${s}`);

function fakeSpeech() {
  window.__heard = []; // what the test will "say" next, one entry per mic tap
  window.__spoken = []; // what the page read aloud
  window.__langs = []; // the language each recognition ran in
  class FakeRecognition {
    constructor() {
      this.lang = "en-US";
      this.onresult = this.onerror = this.onend = null;
    }
    start() {
      const said = window.__heard.shift() ?? "";
      window.__langs.push(this.lang);
      const words = said.split(" ");
      const result = (text, isFinal) => ({ isFinal, 0: { transcript: text } });
      setTimeout(() => this.onresult?.({ resultIndex: 0, results: [result(words.slice(0, 2).join(" "), false)] }), 300);
      setTimeout(() => this.onresult?.({ resultIndex: 0, results: [result(said, true)] }), 900);
      setTimeout(() => this.onend?.(), 1000);
    }
    stop() {}
    abort() {}
  }
  window.SpeechRecognition = FakeRecognition;
  window.webkitSpeechRecognition = FakeRecognition;
  Object.defineProperty(window, "speechSynthesis", {
    configurable: true,
    value: {
      getVoices: () => [],
      cancel() {},
      speak: (u) => window.__spoken.push(u.text),
    },
  });
}

const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
await context.addInitScript(fakeSpeech);
const page = await context.newPage();
const shot = (name) => page.screenshot({ path: `${OUT}voice-${name}.png` });
const say = (text) => page.evaluate((t) => window.__heard.push(t), text);
const spoken = () => page.evaluate(() => window.__spoken);

// 1. a veg user with a peanut allergy, in Bengaluru
const email = `voice-${Date.now()}@example.com`;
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

// 2. a browser without the Web Speech API gets the fallback message, and typing still works
const plain = await browser.newContext({
  viewport: { width: 1280, height: 800 },
  storageState: await context.storageState(), // same signed-in user
});
await plain.addInitScript(() => {
  delete window.SpeechRecognition;
  delete window.webkitSpeechRecognition;
});
const other = await plain.newPage();
await other.goto(`${BASE}/`);
await other.getByText("What are you in the mood for?").waitFor();
await other.getByText("Voice input needs Chrome, Edge or Safari. You can still type here.").waitFor();
if (!(await other.getByRole("button", { name: "Speak to Genie" }).isDisabled())) throw new Error("mic enabled");
step("no Web Speech API: fallback message shown, mic disabled");
await other.screenshot({ path: `${OUT}voice-0-unsupported.png` });
await plain.close();

// 3. turn on spoken replies, then speak the order (English)
await page.getByRole("link", { name: "Chat" }).click();
await page.getByText("What are you in the mood for?").waitFor();
await page.getByRole("button", { name: /Read replies/ }).click();
await say("order two masala dosas from Sweet Corner 85");
await page.getByRole("button", { name: "Speak to Genie" }).click();
await page.waitForFunction(() => document.querySelector(".composer textarea")?.value === "order two");
await shot("1-listening"); // the live transcript, before the final result
const card = page.locator(".preview");
await card.waitFor({ timeout: 120_000 });
await page.locator(".msg.genie .bubble").last().waitFor();
await page.waitForFunction(() => window.__spoken.length > 0, null, { timeout: 30_000 });
const read = (await spoken()).at(-1);
if (!/rupees/.test(read) || /\*\*|₹/.test(read)) throw new Error(`summary read aloud oddly: ${read}`);
step(`heard: "${(await page.locator(".msg.user .bubble").last().innerText()).trim()}"`);
step(`read aloud: "${read.slice(0, 120)}…"`);
await shot("2-summary");

// 4. the yes, spoken in Hindi: हाँ कर दो -> "haan kar do" -> the same confirmation gate
await page.getByRole("button", { name: /Voice language/ }).click();
const before = (await spoken()).length;
await say("हाँ कर दो");
await page.getByRole("button", { name: "Speak to Genie" }).click();
await page.locator(".tracker .stepper").waitFor({ timeout: 120_000 });
const yes = (await page.locator(".msg.user .bubble").last().innerText()).trim();
if (yes !== "haan kar do") throw new Error(`the spoken yes was sent as ${JSON.stringify(yes)}`);
const langs = await page.evaluate(() => window.__langs);
if (langs.join() !== "en-IN,hi-IN") throw new Error(`recognition languages were ${langs}`);
const placed = (await page.locator(".msg.genie .bubble").last().innerText()).trim();
if (!/Order placed|Order ho gaya/.test(placed)) throw new Error(`unexpected reply: ${placed}`);
await page.waitForFunction((n) => window.__spoken.length > n, before, { timeout: 30_000 });
step(`spoken yes sent as "${yes}"; ${placed.split("\n")[0].slice(0, 80)}`);
step(`read aloud: "${(await spoken()).at(-1).slice(0, 100)}"`);
await shot("3-placed");
await browser.close();
