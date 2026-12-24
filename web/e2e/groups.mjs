// Group orders in the browser (Phase 11): the owner shares their cart; a friend opens the link
// while signed out, signs up, and lands in the group; the menu leaves out what doesn't fit both
// of them; the friend's dish shows up live in the owner's cart, tagged with who added it; the
// owner places the order and the friend's page says so. No LLM: the owner's first dish and the
// order go through the REST API, as the chat's confirm button does. Saves docs/screens/group-*.png.
//
//   TWIGGY_URL=http://localhost:8010 node e2e/groups.mjs
import { mkdirSync } from "node:fs";
import { chromium } from "playwright";

const BASE = process.env.TWIGGY_URL ?? "http://localhost:8000";
const OUT = new URL("../../docs/screens/", import.meta.url).pathname;
mkdirSync(OUT, { recursive: true });
const step = (s) => console.log(`· ${s}`);
const fail = (s) => {
  throw new Error(s);
};

const browser = await chromium.launch();
const viewport = { width: 1280, height: 800 };
const owner = await (await browser.newContext({ viewport })).newPage();
const friend = await (await browser.newContext({ viewport })).newPage(); // separate cookies

// The owner: veg, allergic to peanuts, in Bengaluru, with a dosa from Sweet Corner 85.
const stamp = Date.now();
await owner.goto(`${BASE}/signup`);
await owner.getByLabel("Email").fill(`asha-${stamp}@example.com`);
await owner.getByLabel("Password").fill("password123");
await owner.getByLabel("Diet").selectOption("veg");
await owner.getByRole("button", { name: "Peanut" }).click();
await owner.getByRole("button", { name: "Create account" }).click();
await owner.getByRole("heading", { name: "Profile" }).waitFor();
await owner.getByLabel("City", { exact: true }).selectOption("Bengaluru");
await owner.getByLabel("Address line").fill("12 MG Road");
await owner.getByRole("button", { name: "Save" }).click();
await owner.getByText("Saved.").waitFor();
const call = (page, method, path, body) =>
  page.evaluate(
    async ([method, path, body]) => {
      const r = await fetch(path, {
        method,
        headers: body ? { "Content-Type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined,
      });
      return { status: r.status, body: await r.json().catch(() => null) };
    },
    [method, path, body],
  );
const added = await call(owner, "POST", "/api/cart/items", { dish_id: "D2114" });
if (added.status !== 200) fail(`owner's add: ${JSON.stringify(added)}`);
step("owner signed up (veg, peanut) with a Mysore Masala Dosa in the cart");

await owner.getByRole("link", { name: "Chat" }).click();
await owner.getByRole("button", { name: "Share cart" }).click();
const link = await owner.getByLabel("Invite link").inputValue();
if (!/\/group\/[0-9a-f]{32}\.\d+\.[\w-]+$/.test(link)) fail(`odd invite link: ${link}`);
step(`invite: ${link.replace(/\.[\w-]+$/, ".…")}`);
await owner.screenshot({ path: `${OUT}group-1-share.png` });

// The friend opens the link signed out: sign up first, then straight into the group.
await friend.goto(link.replace(/^https?:\/\/[^/]+/, BASE));
await friend.getByText("A friend invited you to a group order").waitFor();
await friend.getByRole("link", { name: "Create an account" }).click();
await friend.getByLabel("Email").fill(`ravi-${stamp}@example.com`);
await friend.getByLabel("Password").fill("password123");
await friend.getByLabel("Diet").selectOption("nonveg");
await friend.getByRole("button", { name: "Create account" }).click();
await friend.getByRole("heading", { name: /group order · Sweet Corner 85/ }).waitFor();
if (!/\/groups\/[0-9a-f-]{36}$/.test(friend.url())) fail(`friend landed on ${friend.url()}`);
step(`friend signed up (nonveg) and joined: ${await friend.locator(".group-head h2").innerText()}`);

// The menu fits both: no chicken (owner is veg), no lemon rice (owner's peanut allergy).
const menu = await friend.locator(".menu .name").allInnerTexts();
if (!menu.length) fail("empty group menu");
if (menu.some((n) => /Chicken|Lemon Rice/.test(n))) fail(`menu shows a dish the owner can't eat: ${menu}`);
const hidden = await friend.getByText(/hidden because they don't fit/).innerText();
step(`menu: ${menu.length} dishes; ${hidden}`);
// and the server refuses one anyway, if asked directly
const gid = friend.url().split("/").pop();
const refused = await call(friend, "POST", `/api/groups/${gid}/items`, { dish_id: "D2121", qty: 1 });
if (refused.status !== 409 || refused.body.error.code !== "DIET_CONFLICT") fail(JSON.stringify(refused));
step(`direct add of Chettinad Chicken: ${refused.body.error.code}: ${refused.body.error.message}`);

await friend.getByRole("button", { name: "Add Masala Dosa", exact: true }).click();
await friend.locator(".lines li", { hasText: "Masala Dosa" }).filter({ hasText: "you" }).waitFor();
await friend.getByRole("button", { name: "One more Masala Dosa", exact: true }).click();
await friend.locator(".lines li", { hasText: "2 ×" }).waitFor();
step(`friend's cart: ${(await friend.locator(".cart .lines").innerText()).replace(/\s*\n\s*/g, " ")}`);
await friend.screenshot({ path: `${OUT}group-2-friend.png` });

// Live on the owner's side: the friend's dish, tagged, and the friend in the members list.
await owner.locator(".cart .lines li", { hasText: "added by ravi" }).waitFor({ timeout: 10_000 });
await owner.locator(".group .members", { hasText: "ravi" }).waitFor();
if ((await owner.getByLabel("Invite link").inputValue()) !== link) fail("the invite link changed after a live update (F20)");
step(`owner's cart, live: ${(await owner.locator(".cart .lines").innerText()).replace(/\s*\n\s*/g, " ")}`);
await owner.screenshot({ path: `${OUT}group-3-owner-live.png` });

// The friend can't check out the group cart: their own checkout is their own (empty) cart.
const theirs = await call(friend, "POST", "/api/checkout/preview");
if (theirs.body?.error?.code !== "CART_EMPTY") fail(`friend preview: ${JSON.stringify(theirs)}`);
step("friend's checkout: CART_EMPTY (only the owner can place)");

// The owner places: the friend's page shows it, and adding is closed.
const preview = await call(owner, "POST", "/api/checkout/preview");
if (preview.status !== 200) fail(`owner preview: ${JSON.stringify(preview)}`);
const order = await call(owner, "POST", "/api/orders", {
  confirmation_id: preview.body.confirmation_id,
  high_value_ack: preview.body.requires_high_value_ack,
  budget_ack: preview.body.requires_budget_ack,
});
if (order.status !== 201) fail(`place: ${JSON.stringify(order)}`);
step(`owner placed ${order.body.order_id}: ${order.body.items.map((i) => `${i.qty} × ${i.name}`).join(", ")}`);
await friend.getByText(/placed the order/).waitFor({ timeout: 10_000 });
const disabled = await friend.getByRole("button", { name: /^Add / }).first().isDisabled();
if (!disabled) fail("Add still enabled after the order was placed");
step(`friend sees: ${await friend.locator(".banner").innerText()}`);
await friend.screenshot({ path: `${OUT}group-4-placed.png` });
await browser.close();
