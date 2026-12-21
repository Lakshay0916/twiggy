# Failures log

Every bug or eval failure we found, with its root cause and fix. Newest first.

---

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
