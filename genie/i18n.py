"""Every message Genie writes in code, in English and Hinglish (Hindi in Latin script mixed
with English, the way people type it).

The model writes its own short replies in the conversation's language (the prompt says
which). Everything shown from code (summaries, questions, receipts, refusals) comes from this
table, so a Hinglish conversation gets Hinglish summaries too. Amounts, dish names and
restaurant names are filled in from tool data in both languages.

``t(lang, key, **values)`` picks the language, falling back to English. Both languages of a
key must use the same placeholders; a unit test checks.
"""

from __future__ import annotations

from typing import Literal

Lang = Literal["en", "hinglish"]

MESSAGES: dict[str, dict[str, str]] = {
    # ---------------------------------------------------------------- graph
    "not_added": {
        "en": "I couldn't add that to your cart, so nothing has changed. What would you like instead?",
        "hinglish": "Main woh cart mein add nahi kar paya, isliye kuch nahi badla. Aapko kya chahiye?",
    },
    "nothing_to_edit": {
        "en": "Your cart is empty, so there's nothing to change yet. What would you like to order?",
        "hinglish": "Aapka cart abhi khaali hai, isliye badalne ko kuch nahi hai. Kya mangana hai?",
    },
    "vague_question": {
        "en": "Happy to help! What are you in the mood for? A dish or cuisine, plus any budget or time "
        "limit, lets me pick well.",
        "hinglish": "Zaroor! Kya khaane ka mann hai? Koi dish ya cuisine bata do, aur budget ya time limit "
        "ho to woh bhi, taaki main sahi cheez chun sakun.",
    },
    "vague_with_suggestion": {"en": "\n\n{line}", "hinglish": "\n\n{line}"},
    "sugg_rain": {
        "en": "Raining in {city}, fancy some hot {dish} from {restaurant}?",
        "hinglish": "{city} mein baarish ho rahi hai, garma-garam {dish} ({restaurant}) kaisa rahega?",
    },
    "sugg_cold": {
        "en": "A cool {temp}°C in {city}: how about a warm {dish} from {restaurant}?",
        "hinglish": "{city} mein thand hai ({temp}°C): garam {dish} ({restaurant}) chalega?",
    },
    "sugg_hot": {
        "en": "{temp}°C in {city}: something light, like {dish} from {restaurant}?",
        "hinglish": "{city} mein {temp}°C hai: kuch halka, jaise {dish} ({restaurant})?",
    },
    "sugg_late_night": {
        "en": "Late-night craving? {dish} from {restaurant} is open now.",
        "hinglish": "Der raat ki bhookh? {dish} ({restaurant}) abhi khula hai.",
    },
    "sugg_meal": {
        "en": "{meal} time in {city}: how about {dish} from {restaurant}?",
        "hinglish": "{city} mein {meal} ka time hai: {dish} ({restaurant}) kaisa rahega?",
    },
    "meal_breakfast": {"en": "Breakfast", "hinglish": "Nashte"},
    "meal_lunch": {"en": "Lunch", "hinglish": "Lunch"},
    "meal_snacks": {"en": "Snack", "hinglish": "Snacks"},
    "meal_dinner": {"en": "Dinner", "hinglish": "Dinner"},
    "vague_with_usual": {
        "en": "\n\nOr shall I get your usual: {line}?",
        "hinglish": "\n\nYa aapka usual mangwa dun: {line}?",
    },
    "reask": {
        "en": "I need a clear **yes** to place this order. Or tell me what to change.",
        "hinglish": "Order place karne ke liye mujhe saaf **haan** chahiye. Ya batao kya badalna hai.",
    },
    "declined": {
        "en": "Okay, I won't place it. Your cart is still there: tell me what to change, or ask for "
        "something else.",
        "hinglish": "Theek hai, order nahi karunga. Aapka cart waise hi hai: batao kya badalna hai, ya kuch "
        "aur mangwana hai.",
    },
    "busy": {
        "en": "Sorry, I'm very busy right now and couldn't finish that. Please try again in a minute; "
        "nothing was ordered.",
        "hinglish": "Sorry, abhi bahut busy hoon aur yeh poora nahi kar paaya. Ek minute mein phir try "
        "karo; kuch bhi order nahi hua.",
    },
    "kept": {
        "en": "Okay, I'll keep your order as it is.",
        "hinglish": "Theek hai, aapka order waise hi rakhta hoon.",
    },
    "still_waiting": {
        "en": "Your order summary is still waiting: reply **yes** to place it, or tell me what to change.",
        "hinglish": "Aapki order summary abhi bhi wait kar rahi hai: order ke liye **haan** bolo, ya batao "
        "kya badalna hai.",
    },
    "too_many_calls": {
        "en": "I couldn't finish that in one go. Could you tell me a bit more about what you'd like?",
        "hinglish": "Ek baar mein poora nahi ho paaya. Thoda aur batao, kya chahiye?",
    },
    "okay": {"en": "Okay.", "hinglish": "Theek hai."},
    "cart_empty": {"en": "Your cart is empty.", "hinglish": "Aapka cart khaali hai."},
    "limit_raised": {
        "en": "Done: your limit for this order is now {amount}.",
        "hinglish": "Ho gaya: is order ki limit ab {amount} hai.",
    },
    "redo_failed": {
        "en": " But that change didn't work: {error}",
        "hinglish": " Lekin woh badlaav nahi ho paaya: {error}",
    },
    "rebuild_failed": {
        "en": "I couldn't rebuild your cart: {error}",
        "hinglish": "Aapka cart dobara nahi bana paaya: {error}",
    },
    # ---------------------------------------------------------------- summary
    "summary_head": {
        "en": "Here's your order from {restaurant}:",
        "hinglish": "{restaurant} se aapka order:",
    },
    "summary_eta": {"en": " · arrives in about {eta} min", "hinglish": " · lagbhag {eta} min mein"},
    "summary_to": {"en": " · to {where}", "hinglish": " · {where} par"},
    "summary_total": {"en": "Total {total}{eta}{where}", "hinglish": "Total {total}{eta}{where}"},
    "ack_high_value": {
        "en": "This order is above ₹2,000 ({total}). Are you sure?",
        "hinglish": "Yeh order ₹2,000 se upar hai ({total}). Pakka?",
    },
    "ack_budget": {
        "en": "This is {over} over your usual budget of {budget}.",
        "hinglish": "Yeh aapke usual budget {budget} se {over} zyada hai.",
    },
    "ack_budget_unknown": {
        "en": "This is over your usual budget of {budget}.",
        "hinglish": "Yeh aapke usual budget {budget} se zyada hai.",
    },
    "reply_yes_twice": {
        "en": "Reply **yes** to continue; I'll ask you to confirm once more before placing it.",
        "hinglish": "Aage badhne ke liye **haan** bolo; place karne se pehle ek baar aur confirm karwaunga.",
    },
    "reply_yes": {
        "en": "Reply **yes** to place this order, or tell me what to change.",
        "hinglish": "Order place karne ke liye **haan** bolo, ya batao kya badalna hai.",
    },
    "second_ask": {
        "en": "Just to be sure: {why} Reply **yes** again to place it, or tell me what to change.",
        "hinglish": "Ek baar pakka kar lein: {why} Place karne ke liye phir se **haan** bolo, ya batao kya "
        "badalna hai.",
    },
    "placed": {
        "en": "Order placed ✅ {items} from {restaurant}, {total}. It should arrive in about {eta} min. "
        "(order {order}; you can cancel until the restaurant starts preparing it)",
        "hinglish": "Order ho gaya ✅ {items}, {restaurant} se, {total}. Lagbhag {eta} min mein pahunch "
        "jayega. (order {order}; restaurant ke banana shuru karne tak cancel kar sakte ho)",
    },
    "stale": {
        "en": "I couldn't use that summary ({reason}). Here's a fresh one.",
        "hinglish": "Woh summary use nahi ho paayi ({reason}). Yeh rahi nayi wali.",
    },
    "stale_CONFIRMATION_EXPIRED": {
        "en": "it expired after a few minutes, so prices and times are rechecked",
        "hinglish": "kuch minute baad expire ho gayi, isliye price aur time dobara check kiye",
    },
    "stale_CONFIRMATION_USED": {"en": "it was already used", "hinglish": "woh pehle hi use ho chuki thi"},
    "stale_CART_CHANGED": {
        "en": "your cart changed since I showed it",
        "hinglish": "dikhane ke baad aapka cart badal gaya",
    },
    "stale_other": {"en": "it's no longer valid", "hinglish": "woh ab valid nahi hai"},
    # ------------------------------------------------------------ ₹ limit
    "limit_cap": {"en": "your {limit} limit", "hinglish": "aapki {limit} ki limit"},
    "limit_cap_unknown": {"en": "your limit", "hinglish": "aapki limit"},
    "limit_offer_no_total": {
        "en": 'That would go over {cap}. Tell me a new limit (for example "up to ₹600"), or say **keep it** '
        "to keep your order as it is.",
        "hinglish": 'Isse {cap} paar ho jayegi. Nayi limit batao (jaise "₹600 tak"), ya **rehne do** bolo to '
        "order waise hi rahega.",
    },
    "limit_offer": {
        "en": "That would bring your order to {total}, over {cap}. Should I raise the limit to {total}? "
        "Reply **yes** to raise it (you'll see the new summary before anything is ordered), or say "
        "**keep it** to keep your order as it is.",
        "hinglish": "Isse order {total} ka ho jayega, jo {cap} se zyada hai. Limit {total} kar dun? Badhane "
        "ke liye **haan** bolo (kuch bhi order hone se pehle nayi summary dikhaunga), ya **rehne do** bolo "
        "to order waise hi rahega.",
    },
    # --------------------------------------------------------------- usuals
    "and": {"en": "and", "hinglish": "aur"},
    "usual_line": {
        "en": "{items} from {restaurant} ({total})",
        "hinglish": "{items}, {restaurant} se ({total})",
    },
    "usual_choice": {
        "en": "You have a few usuals:\n{lines}\nWhich one would you like? Say the number.",
        "hinglish": "Aapke kuch usuals hain:\n{lines}\nKaunsa chahiye? Number bata do.",
    },
    "no_usual_yet": {
        "en": "I don't have a usual for you yet: once the same order has been delivered to you twice, "
        "I'll remember it. What would you like today?",
        "hinglish": "Abhi aapka koi usual nahi hai: jab ek hi order do baar deliver ho jayega, main yaad "
        "rakhunga. Aaj kya khaana hai?",
    },
    "usual_unavailable": {
        "en": "Your usual from {restaurant} ({dishes}) can't be ordered right now: {reason}. What would you "
        "like instead?",
        "hinglish": "{restaurant} se aapka usual ({dishes}) abhi order nahi ho sakta: {reason}. Uski jagah "
        "kya mangwana hai?",
    },
    "usual_lead": {"en": "Your usual from {restaurant}?", "hinglish": "{restaurant} se aapka usual?"},
    "usual_replaced": {
        "en": " (It replaces what was in your cart.)",
        "hinglish": " (Yeh aapke cart ki purani cheezon ki jagah lega.)",
    },
    "usual_failed": {
        "en": "I couldn't add your usual from {restaurant}: {reason}. What would you like instead?",
        "hinglish": "{restaurant} se aapka usual add nahi ho paaya: {reason}. Uski jagah kya mangwana hai?",
    },
    # ------------------------------------------------------ policy questions
    "conflict_meat": {
        "en": "You're {diet}, so I can't order {food}. Shall I find you a {diet} dish instead (say, something "
        "with paneer), or did you mean something else?",
        "hinglish": "Aap {diet} ho, isliye {food} order nahi kar sakta. Uski jagah koi {diet} dish dhoondhun "
        "(jaise paneer wali), ya aapka matlab kuch aur tha?",
    },
    "conflict_egg": {
        "en": "You're {diet}, so I can't order anything with egg. Shall I find you an egg-free dish instead?",
        "hinglish": "Aap {diet} ho, isliye egg wali cheez order nahi kar sakta. Bina egg wali dish dhoondhun?",
    },
    "conflict_jain": {
        "en": "Jain dishes leave out {food}, so I can only pick a Jain-friendly dish. Is that okay, or do you "
        "have a dish in mind?",
        "hinglish": "Jain dishes mein {food} nahi hota, isliye sirf Jain-friendly dish hi chun sakta hoon. "
        "Chalega, ya koi dish dimaag mein hai?",
    },
    "conflict_allergen": {
        "en": "{food} usually contains {allergen}, which you avoid, so I won't order it. Shall I find you "
        "something similar without it?",
        "hinglish": "{food} mein aksar {allergen} hota hai, jo aap avoid karte ho, isliye order nahi karunga. "
        "Bina uske kuch milta-julta dhoondhun?",
    },
    "relax_head": {
        "en": "I couldn't find {what} near you right now.",
        "hinglish": "Abhi aapke paas {what} nahi mila.",
    },
    "relax_none": {
        "en": " Which would you like to change: the dish, the budget or the time?",
        "hinglish": " Kya badalna chahoge: dish, budget ya time?",
    },
    "relax_eta": {
        "en": " Without the {minutes}-minute limit there are {n} options{detail}. Is a little longer okay?",
        "hinglish": " {minutes} minute ki limit ke bina {n} options hain{detail}. Thoda zyada time chalega?",
    },
    "relax_eta_detail": {
        "en": " (the fastest arrives in about {fastest} min)",
        "hinglish": " (sabse jaldi wala lagbhag {fastest} min mein)",
    },
    "relax_price": {
        "en": " Above {limit} there are {n} options{cheapest}. Can I go a bit over?",
        "hinglish": " {limit} se upar {n} options hain{cheapest}. Thoda upar ja sakta hoon?",
    },
    "relax_price_from": {"en": " (from {price})", "hinglish": " ({price} se shuru)"},
    "relax_spice": {
        "en": " There are {n} options if they don't have to be {spice}. Is that okay?",
        "hinglish": " Agar {spice} hona zaroori nahi hai to {n} options hain. Chalega?",
    },
    "relax_food": {
        "en": " There are {n} other options within your limits. Shall I pick something else?",
        "hinglish": " Aapki limits mein {n} aur options hain. Kuch aur chun dun?",
    },
}


def lang_of(value: str | None) -> Lang:
    return "hinglish" if value == "hinglish" else "en"


def t(lang: str | None, key: str, **values: object) -> str:
    """The message ``key`` in ``lang`` (English if missing), with ``values`` filled in."""
    texts = MESSAGES[key]
    return texts.get(lang_of(lang), texts["en"]).format(**values)
