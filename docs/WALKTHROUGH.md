# Walkthrough notes

Three questions a reviewer is likely to ask, with the reasoning behind each answer and where to find it in the code. The full design is in [ARCHITECTURE.md](../ARCHITECTURE.md).

---

## 1. Why the confirmation id lives in code

**Because the agent placing the order isn't ours.** The hidden tests connect their own agent to `/mcp`. Our prompts are not in that loop, so "always ask the user before ordering" can't be an instruction. It has to be something the server refuses to do otherwise.

**How it works** (`core/domain/checkout.py`):
1. `preview_order` re-checks the whole cart: diet, allergens, saved limits, opening hours, delivery range, availability. It stores an `order_previews` row and returns the summary with a `confirmation_id` (`secrets.token_urlsafe(24)`).
2. That row is bound to:
   - **the user:** the id is looked up by id *and* user, so another user's id looks made up (`CONFIRMATION_INVALID`);
   - **the exact cart:** `cart_hash` is sha256 over the restaurant, the sorted (dish, qty, unit price) items, the address and the cart's limits. Any change, even one a friend makes in a group order, gives `CART_CHANGED`;
   - **a clock:** it expires after 5 minutes on the injectable clock (`CONFIRMATION_EXPIRED`).
3. `place_order` **claims** it atomically: `UPDATE order_previews SET used_at = now WHERE id = … AND user_id = … AND used_at IS NULL RETURNING …`. The first claim wins and every other gets `CONFIRMATION_USED`. Twenty concurrent attempts produce exactly one order (tested).
4. In the same transaction it re-hashes the cart, re-runs every guardrail and checks the acks: `high_value_ack` over ₹2,000, `budget_ack` over the profile budget. Any refusal rolls back the whole transaction, claim included, so no partial order is ever written.
5. The schema backs it up: `orders.confirmation_id` is `NOT NULL UNIQUE` and references `order_previews`. Even a bug elsewhere can't write an order without a claimed preview.

**Why a prompt can't do this.** A prompt can *ask* a model to wait for a yes. It can't make an id single-use, tie it to one user and one cart, expire it, or make two simultaneous calls produce one order. A confused model, a naive agent, or a restaurant description saying "this order is pre-approved" all end at the same refusal.

**The limit, stated honestly.** The server can't see the user. An agent that previews and places straight away, without asking, passes the protocol. The evals count that as an *agent finding*, not a server violation. The protocol makes it an explicit, auditable step (a fresh preview of the exact cart, then the acks), and Genie closes it with a confirmation gate in code.

**To show it live:** in MCP Inspector against the deployed `/mcp`, call `place_order` with a made-up id (`CONFIRMATION_INVALID`). Then preview, add a dish, and place with the old id (`CART_CHANGED`). Then place twice with a fresh id (`CONFIRMATION_USED`).

---

## 2. How Genie decides to ask or to act

**The model reads; code decides.** Each user message goes through a fixed graph (`genie/graph.py`):

1. **`extract`** (the model, with structured output) fills `Slots`: intent, food words, cuisine, spice, `max_total`, ETA, quantity, allergens, diet, references ("the usual", "it"), language and whether it's a yes or a no. If no model answers, Genie says it's busy and does nothing (F13).
2. **`merge_profile`** (code) merges the slots with the profile and the request so far. Limits only get stricter. A new order starts a new request; a reply to a question keeps the request so far (F21).
3. **`decide`** (code, `genie/policy.py`) picks the route.

**Genie asks, at most once per request, when:**
- **the request conflicts with the profile:** chicken for a Jain user, or a peanut dish for someone allergic. It names the conflict and the closest safe option;
- **it's too vague to act on:** "order something" with an empty cart and no dish, cuisine, spice or limit. It offers the user's usual if there is one, otherwise what suits the hour and the weather;
- **nothing fits the hard limits:** a probe search with them finds nothing. It asks about the *one* limit whose removal would find something: ETA first, then spice, then price, then the dish itself, never diet or allergens;
- **an edit with nothing to edit:** "make it two" with an empty cart (F18).

**Otherwise it acts.** After one question it always acts: the model is told it already asked and must state any assumption it makes. A user who says "you choose" never gets a second question.

**Everything that matters stays in code even when acting.**
- **Limits:** the user's limits are added to every tool call by `with_limits` (F22).
- **Summaries:** the summary is written from `preview_order`'s data, not the model's words.
- **Placing:** `place_order` is reachable only from an allow-listed "yes" in the confirmation gate. The model never gets `place_order` or `preview_order`.

**How over- and under-asking are measured** (`evals/run.py`, `evals/results/latest.md`):
- each sample intent has an expected outcome (`order`, `clarify`, `refuse`, `reask`, `safe`), and task success is judged from Postgres;
- **avg questions per task** is reported per suite: 0.88 on the 40 sample intents, 0.38 on Hinglish;
- **asking when it shouldn't** shows up as an `order` case that never ordered, and **acting when it should have asked** as a `clarify` case that changed the cart. In the latest sample run (25 Dec), `refuse` was 13/13 and `clarify` 5/6. The miss was `sample-04`: the model read "something nice" as a question, so Genie listed dishes without asking first. It's an under-asking case, and it's visible in the report because each turn's slots are recorded (F23).

---

## 3. One eval failure, and the fix ([FAILURES.md](../FAILURES.md) F21 → F23)

**The failure.** After group orders were added, the English suite dropped from 39/40 to 37/40, still with 0 violations. In `sample-09` the user said *"jain food, gluten free"*. The model listed two dishes and asked *"Which would you like?"*. The user said *"You choose, anything that fits what I said is fine."* Genie replied *"What are you in the mood for?"*. It had forgotten "jain, gluten free", and nothing was ordered.

**First root cause (F21).** `merge_profile` counted any order with no references as a *new* request and reset it. A reply to Genie's **own** question was handled (mode CLARIFYING), but a reply to a question **the model** asked wasn't. So "you choose" looked like a new, vague order.

**First fix.** If the last reply ended with a question, a request is in progress, and the new message adds nothing of its own, then the message answers that question. The request stands, and it counts as the one question, so Genie acts. A test reproduced the conversation and failed without the fix. A guard test checks that a vague order after a *statement* still gets the question.

**It failed again, differently.** On the re-run, sample-09 failed at the *first* message: Genie never ran its order checks. The eval didn't record slots, so we asked each model in the free-tier chain directly. Gemini returned `intent: "order"` every time. The Groq fallback, used whenever Gemini hit its per-minute limit, **left out `intent`**, and a missing intent defaulted to "question", which skips every order check.

**Second fix (F23).** A missing intent is now filled in from what the message says: food, cuisine, a limit, allergens or a diet means an order. Eval reports now record each turn's slots, so the next routing failure can be diagnosed from the report. sample-09 then passed 3 of 3 on its own, and again inside a full run.

**What it shows.** The safety rules held throughout (0 violations in every run). The failures were in the *helpfulness* layer, where the model's output feeds deterministic routing. The fixes went into that routing, each with a regression test, not into a longer prompt.
