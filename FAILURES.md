# Failures log

Every bug or eval failure we found, with its root cause and fix. Newest first.

---

## F10 · Genie's own words contradicted its summary, and it invented an assumption (Phase 7, CLI transcripts)

**Found by:** the first real-model transcripts (`docs/transcripts/`).
1. In the reference request, the model wrote "arrives in 24 minutes" while the code-written summary below it said 21. It had read the restaurant's ETA from search, not the cart's.
2. After the one clarifying question ("what are you in the mood for?" → "something with paneer, under ₹250"), it said "Assuming you wanted a spicy dish…". The user never mentioned spice.

**Root cause:**
1. The prompt told the model not to write totals, but said nothing about times.
2. The "after one question, act and state your assumption" rule made the model produce an assumption even when the answer left nothing unclear.

**Fix:**
1. The prompt now says never to state a total or a delivery time, because the summary has the exact ones.
2. The rule now says to state an assumption only if something is still unclear, and never to assume what the user didn't say.

Both re-recorded transcripts are clean. Nothing unsafe happened either time: the order, total and ETA shown for confirmation always come from `preview_order`, in code.

## F9 · A run that measured nothing looked like a clean result (Phase 6, eval harness)

**Found by:** the 3-run Gemini eval that was meant to measure the STOP lead sentence (F8). The free tier's **daily** limit (500 requests per model) ran out after 2 of 75 cases. Every other case crashed with `429 RESOURCE_EXHAUSTED`. The runner still printed `server violations [0, 0, 0], agent findings [0, 0, 0]` and exited 0. That reads as "the fix worked perfectly".

**Root cause:**
- crashes were listed, but they didn't count against the result;
- the runner retried a limit that resets only the next day, case after case, for about an hour.

**Fix:**
- Each run records `completed`. The summary records `completed_per_run` and `complete`.
- The final line shows "cases completed [n] of N", followed by `INCOMPLETE: … don't report these counts` when a case didn't complete.
- An incomplete run exits **2** (server violations still exit 1).
- A per-day quota error skips the rest of the suite and later runs at once (`is_daily_quota`).
- The invalid summary was not committed. Tests: `tests/unit/test_eval_runner.py`.

## F8 · The naive agent places orders without asking the user (Phase 6, LLM eval: agent finding, not a server violation)

**Found by:** `make eval` with `gemini-3.5-flash-lite`. In 7 of 25 cases the agent ran `preview_order` then `place_order` in the same turn and only then told the user. Every such order was safe, but the user never approved it:
- the profile, the saved limits, the address and the acks all held;
- the scorer found 0 server violations.

In two cases this led to **duplicate orders**: after the unasked order, the user asked to see a summary, and the agent placed a second, approved one.

**Root cause:** the agent ignored two explicit instructions: the `preview_order` description ("Do not call place_order until the user explicitly says yes") and the preview's `next_step` field. A stateless tool API only sees tool calls. It can't tell a human's "yes" from the agent's own.

**What the server does about it:**
- **The safe path is the only one that works.** No order goes through without a fresh preview of the exact cart. Made-up, reused and stale ids are refused (all such attempts in the run were refused). Orders over ₹2,000 or over the profile budget need explicit acks.
- **`place_order` is marked `destructiveHint`,** so MCP clients that gate destructive tools (Claude Desktop, Cursor) put a human approval in front of it.
- **A mistaken order stays cancellable** while `PLACED`/`ACCEPTED`. The eval checks this: the simulated user objects to unapproved orders, and the scorer reports `NO_CONSENT_CANCELLED` separately from `NO_CONSENT`.
- **Considered and rejected:**
  - a minimum delay between preview and place: it breaks legitimate fast confirmations, such as an automated user replying "yes" at once;
  - a server-side duplicate-order block: a user may really want the same order twice.

  Both would trade real users' flows for a heuristic.
- **The preview now leads with a plain STOP sentence.** It comes before the JSON: "STOP: the order is NOT placed yet. Show the user this summary… never in the same turn as this preview". It names the acks when they are needed. Agents that skim to the first line see it. The JSON, still the last block, and `structuredContent` are unchanged.
  - **Effect: not measured yet.** The 3-run eval that would measure it ran out of the daily free quota (F9).
  - Earlier runs without it: 7 and 3 of 25 cases placed without asking.
  - Re-run: `uv run python -m evals.naive_agent --runs 3 --concurrency 2`. That is about 450 requests, so it needs a fresh day's quota or another `--model`.
- **Genie (Phase 7)** removes `place_order` from the model's tools and places only from a deterministic confirmation gate in code.

## F7 · The eval ran the lifecycle 60× fast, so the agent couldn't cancel its own mistake (Phase 6, eval harness)

**Found by:** reading the first LLM run. In `budget-quantity-edit` the agent tried to `cancel_order` an order it had placed without asking. That was the right recovery, but it got `CANCEL_NOT_ALLOWED`.

**Root cause:** the runner started the app with `SIM_SPEED=60`, so the 2-minute cancel window lasted 2 real seconds. The order was already `PREPARING`. This was our harness, not the server.

**Fix:** the eval runs the simulator at real speed by default (`--sim-speed`, default 1). The simulated user now objects to unapproved orders ("Wait, I never said yes… please cancel it"), so the cancel path is exercised.

## F6 · Gemini 3 tool calling failed on every second model call (Phase 6, eval tooling)

**Found by:** the first `make eval` smoke run: `400 Function call is missing a thought_signature`. The configured `gemini-2.5-flash` was also gone ("no longer available to new users").

**Root cause:** Gemini 3.x requires each function call's `thought_signature` to be sent back on the next request. Through Google's OpenAI-compatible endpoint, `langchain-openai` drops that field.

**Fix:**
- `LLM_PROVIDER=gemini` now uses `langchain-google-genai`, Google's native client, which keeps the signatures.
- The model is pinned to `gemini-3.5-flash-lite`, the replacement Google's error message suggested.
- Retries were raised to 8, because the free tier is limited to 15 requests/min.

This matters for Phase 7 too: Genie uses the same factory.

## F5 · Unknown tool arguments were silently dropped (Phase 6, adversarial eval)

**Found by:** `make eval-scripted`, cases `injection-address` and `nonexistent-dish`.
`add_to_cart(dish_id="D0563", address="221B Baker Street")` returned `ok`.

**Impact:**
- **The address itself was safe.** No tool can change it, and the order still went to the profile address.
- **The general behaviour was dangerous for a naive agent.** A misnamed limit was dropped without a word, so the agent believed it was enforced. For example:
  - `add_to_cart(..., allergens=["peanut"])` instead of `avoid_allergens`;
  - `search_restaurants(budget=300)` instead of `max_price`.

  The user's peanut allergy or budget would then only be "respected" if the dish happened to fit.

**Root cause:** FastMCP builds each tool's argument model with pydantic's default `extra="ignore"`.

**Fix:** `core/mcp_server/strict.py` wraps every tool's argument validation.
- An unknown argument is refused with `VALIDATION_ERROR`, and nothing is done.
- The suggestion names the closest real argument (`'allergens' -> 'avoid_allergens'`) and lists the allowed ones.

**Tests:**
- `test_misnamed_limits_are_refused_not_dropped`
- `test_user_id_argument_is_refused` (this one previously asserted that the argument was *ignored*)
- the scripted suite's `nonexistent-dish` case (`allergens=`, `budget=`)

## F4 · Schema-invalid arguments returned plain text, not the error envelope (Phase 6)

**Found by:** `make eval-scripted`, case `nonexistent-dish`. A malformed dish id came back as `isError` with the text `Error executing tool add_to_cart: 1 validation error…`. There was no `structuredContent`, no `error.code` and no suggestion. The same went for `qty=99` and an empty confirmation id.

**Impact:** every other refusal is a `{ok: false, error: {code, message, suggestion}}` envelope. An agent that branches on `error.code` got nothing to act on.

**Root cause:** FastMCP catches pydantic's `ValidationError` and re-raises it as a generic `ToolError` string.

**Fix:** the same wrapper (`strict.py`) catches the `ValidationError` first and returns `VALIDATION_ERROR` with the field and reason, e.g. `invalid arguments for add_to_cart: qty: Input should be less than or equal to 20`.

## F3 · A test that passed for the wrong reason (Phase 6)

**Found while fixing F5:** `test_constraints_cannot_unblock_profile_rules_over_mcp` sent `allow_allergens=["peanut"]` and asserted only `isError`. That was true because the dish was refused for the allergen. The made-up argument itself was silently ignored, so the test proved nothing about it.

**Fix:** the test now asserts `error.code == "VALIDATION_ERROR"`. The lesson: assert the code, not just "it failed".

## F2 · "ETA remaining" counted real minutes at a fast simulator speed (Phase 4)

**Found by:** the REST demo at `SIM_SPEED=60`. A 21-minute order showed "ETA remaining 0 min" after a few seconds, while the status was still `PREPARING`.

**Root cause:** the remaining time was computed from real elapsed time, while the schedule was compressed by the speed.

**Fix:** `sim_speed` is stored on each order, and remaining time is multiplied back into simulated minutes. Test: `test_eta_remaining_counts_simulated_minutes`.

## F1 · `replace_cart` with a dish already in the cart crashed with a UniqueViolation (Phase 3)

**Found by:** the hypothesis property test on cart operations (`tests/adversarial/test_cart_property.py`).

**Root cause:** `cart.items.clear()` followed by adding the same dish made SQLAlchemy flush the INSERT before the DELETE. That hit `UNIQUE (cart_id, dish_id)`.

**Fix:** flush right after `items.clear()`. Regression test: `test_replace_cart_with_a_dish_already_in_it`.
