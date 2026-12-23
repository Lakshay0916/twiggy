// npm test (node --test): the voice text helpers.
import assert from "node:assert/strict";
import { test } from "node:test";
import { romanize, speakable } from "./text.ts";

test("spoken Hindi yes/no comes out as the confirmation gate's exact phrases", () => {
  // genie/confirm.py YES_PHRASES / NO_PHRASES (case and punctuation are ignored there)
  assert.equal(romanize("हाँ कर दो"), "haan kar do");
  assert.equal(romanize("हां"), "haan");
  assert.equal(romanize("ठीक है कर दो"), "theek hai kar do");
  assert.equal(romanize("हाँ भेज दो"), "haan bhej do");
  assert.equal(romanize("पक्का"), "pakka");
  assert.equal(romanize("नहीं"), "nahi");
  assert.equal(romanize("मत करो"), "mat karo");
  assert.equal(romanize("अभी नहीं"), "abhi nahi");
});

test("an order in Devanagari becomes Hinglish the slot extractor reads", () => {
  assert.equal(romanize("पनीर वाला कुछ चाहिए 250 तक"), "paneer wala kuch chahiye 250 tak");
  assert.equal(romanize("मुझे दाल मखनी चाहिए"), "mujhe daal makhanee chahiye");
});

test("unknown words are romanized letter by letter", () => {
  assert.equal(romanize("समोसा"), "samosaa");
  assert.equal(romanize("बिरयानी"), "birayaanee");
  assert.equal(romanize("ज़रूर"), "zaroor");
  assert.equal(romanize("२ प्लेट"), "2 plet");
});

test("Latin text and mixed text pass through", () => {
  assert.equal(romanize("Yes, place it."), "Yes, place it.");
  assert.equal(romanize("2 paneer tikka हाँ"), "2 paneer tikka haan");
  assert.equal(romanize("हाँ।"), "haan.");
});

test("replies are read aloud without markdown, bullets, order ids or emoji", () => {
  const summary =
    "Here's your order from Sweet Corner 85:\n• 2 × Masala Dosa: ₹1,240\nTotal ₹1,302 · arrives in about 24 min · to Bengaluru\nReply **yes** to place this order.";
  assert.equal(
    speakable(summary),
    "Here's your order from Sweet Corner 85: 2 Masala Dosa: 1240 rupees. Total 1302 rupees, arrives in about 24 minutes, to Bengaluru. Reply yes to place this order.",
  );
  assert.equal(
    speakable("Order ho gaya ✅ 1 × Paneer Butter Masala, ₹184. (order db835099; restaurant ke banana shuru karne tak cancel kar sakte ho)"),
    "Order ho gaya 1 Paneer Butter Masala, 184 rupees.",
  );
});
