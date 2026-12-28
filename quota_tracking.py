"""Firestore quotas and estimated Gemini charges for the two Shibut apps."""

import math
from datetime import date, datetime
from zoneinfo import ZoneInfo

from firebase_admin import firestore

FLASH_MODEL = "gemini-3.8-flash"
HELIUM_MODEL = "gemini-helium"
MODEL_LABELS = {
    FLASH_MODEL: "Gemini 3.8 Flash — Low",
    HELIUM_MODEL: "Gemini Helium — Low",
}
DEFAULT_MODEL = FLASH_MODEL
HELIUM_CACHE_WRITE_START = date(2027, 1, 12)
DEFAULT_MESSAGES = 10
DEFAULT_STEP_BY_STEP_BONUS = 10
DEFAULT_DAILY_ILS = 5.0
# Earlier ledger entries used 4 micro-ILS per micro-USD. Keep that storage
# scale so previously recorded and in-flight entries can be read together.
LEDGER_UNITS_PER_MICRO_USD = 4
ILS_PER_USD_10000 = 33_260  # Bank of Israel representative rate, 2026-12-11.
ILS_PER_USD = ILS_PER_USD_10000 / 10_000
MICRO_ILS = 1_000_000
LOCAL_TIME = ZoneInfo("Asia/Jerusalem")
DENIAL_COLUMNS = (
    ("denied_user_quota", "מכסה אישית מוצתה"),
    ("denied_daily_budget", "תקציב יומי נוצל"),
    ("denied_request_budget", "יתרה לא הספיקה לבקשה"),
)


class LimitReached(Exception):
    """A request could not be admitted within the configured limits."""


def today():
    return datetime.now(LOCAL_TIME).date()


def settings_ref(db):
    return db.collection("shibut_usage_settings_v1").document("limits")


def selected_model(snapshot):
    """Read the shared lecturer choice; old/missing documents keep Flash."""
    model = (snapshot.to_dict() or {}).get("active_model")
    return model if isinstance(model, str) and model in MODEL_LABELS else DEFAULT_MODEL


def save_model(db, model):
    if not isinstance(model, str) or model not in MODEL_LABELS:
        raise ValueError("Unsupported Gemini model")
    settings_ref(db).set({"active_model": model}, merge=True)


def settings(snapshot):
    data = snapshot.to_dict() or {}
    return (
        data.get("daily_messages", DEFAULT_MESSAGES),
        data.get("daily_budget_micro_ils", round(DEFAULT_DAILY_ILS * MICRO_ILS)),
        data.get("step_by_step_bonus", DEFAULT_STEP_BY_STEP_BONUS),
    )


def ledger_ils(amount):
    return amount * ILS_PER_USD / (LEDGER_UNITS_PER_MICRO_USD * MICRO_ILS)


def budget_comparison(amount, budget):
    return amount * ILS_PER_USD_10000 - budget * LEDGER_UNITS_PER_MICRO_USD * 10_000


def day_ref(db, day):
    return db.collection("shibut_usage_days_v1").document(day.isoformat())


def usage(snapshot):
    data = snapshot.to_dict() or {}
    return data.get("estimated_micro_ils", 0), data.get("reserved_micro_ils", 0)


def record_denial(transaction, daily, user, counters, reason, event):
    increments = {
        reason: firestore.Increment(1),
        "denials_with_user": firestore.Increment(1),
    }
    if not counters.get("was_denied"):
        increments["unique_denied_users"] = firestore.Increment(1)
        transaction.set(user, {"was_denied": True}, merge=True)
    transaction.set(daily, increments, merge=True)
    if event is not None:
        transaction.set(event, {"reason": reason, "created_at": firestore.SERVER_TIMESTAMP})


def claim_message(db, owner_key, *, step_by_step=False, denial_event=None):
    day = today()
    daily = day_ref(db, day)
    user = daily.collection("users").document(owner_key)

    @firestore.transactional
    def claim(transaction):
        limit, budget, bonus_limit = settings(settings_ref(db).get(transaction=transaction))
        spent, reserved = usage(daily.get(transaction=transaction))
        counters = user.get(transaction=transaction).to_dict() or {}
        if budget_comparison(spent + reserved, budget) >= 0:
            record_denial(transaction, daily, user, counters, "denied_daily_budget", denial_event)
            return "תקציב השימוש היומי של האפליקציה נוצל. אפשר לחזור מחר.", False
        count = counters.get("messages", 0)
        bonus_used = counters.get("step_by_step_bonus_used", 0)
        use_bonus = count - bonus_used >= limit
        if limit == 0 or (use_bonus and (not step_by_step or bonus_used >= bonus_limit)):
            record_denial(transaction, daily, user, counters, "denied_user_quota", denial_event)
            if limit and bonus_limit:
                if step_by_step:
                    return "מיצית את מכסת ההודעות להיום, כולל התוספת לצעד אחר צעד. המכסה מתחדשת בחצות.", False
                return f"הגעת למכסה של {limit} הודעות להיום. תוספת המכסה זמינה רק במצב צעד אחר צעד.", False
            return f"הגעת למכסה של {limit} הודעות להיום. המכסה מתחדשת בחצות.", False
        transaction.set(user, {
            "messages": count + 1,
            "step_by_step_bonus_used": bonus_used + int(use_bonus),
        }, merge=True)
        return None, use_bonus

    # Raise only after the transaction commits the denial count.
    denial, used_bonus = claim(db.transaction())
    if denial:
        raise LimitReached(denial)
    return user, used_bonus


def release_message(db, claim):
    # Called only if no generation was attempted for this message.
    user, used_bonus = claim
    user.update({
        "messages": firestore.Increment(-1),
        "step_by_step_bonus_used": firestore.Increment(-int(used_bonus)),
    })


def reserve(db, amount, day, owner_key, *, denial_event=None):
    ref = day_ref(db, day)

    @firestore.transactional
    def claim(transaction):
        _, budget, _ = settings(settings_ref(db).get(transaction=transaction))
        spent, reserved = usage(ref.get(transaction=transaction))
        if budget_comparison(spent + reserved + amount, budget) > 0:
            user = ref.collection("users").document(owner_key)
            counters = user.get(transaction=transaction).to_dict() or {}
            record_denial(transaction, ref, user, counters, "denied_request_budget", denial_event)
            return "יתרת התקציב היומי של האפליקציה אינה מספיקה לבקשה זו. אפשר לחזור מחר."
        transaction.set(ref, {"reserved_micro_ils": reserved + amount}, merge=True)

    # Raise only after the transaction commits the denial count.
    denial = claim(db.transaction())
    if denial:
        raise LimitReached(denial)
    return ref


def settle(ref, reserved, actual):
    ref.set({
        "reserved_micro_ils": firestore.Increment(-reserved),
        "estimated_micro_ils": firestore.Increment(actual),
    }, merge=True)


def rates(day, model=DEFAULT_MODEL):
    # Standard rates, USD per million tokens or token-hours.
    if model == HELIUM_MODEL:
        return 1.50, 0.075, 7.50, 0.0  # no explicit cache storage
    if model != FLASH_MODEL:
        raise ValueError("Unsupported Gemini model")
    if day.year <= 2026:
        return 0.75, 0.075, 3.75, 0.50
    return 1.50, 0.15, 7.50, 1.00


def generation_cost(day, ordinary, cached, output, model=DEFAULT_MODEL):
    input_rate, cache_rate, output_rate, _ = rates(day, model)
    # From Jan 12 Helium can charge 1.25x for new cache writes. GenerateContent
    # may not distinguish written from other uncached input in usage metadata.
    # Conservatively price all uncached input at the write rate from that date.
    if model == HELIUM_MODEL and day >= HELIUM_CACHE_WRITE_START:
        input_rate *= 1.25
    return math.ceil(LEDGER_UNITS_PER_MICRO_USD * (
        ordinary * input_rate + cached * cache_rate + output * output_rate
    ))


def storage_cost(day, tokens, hours):
    return math.ceil(LEDGER_UNITS_PER_MICRO_USD * tokens * hours * rates(day)[3])


def reported_generation_cost(day, metadata, model=DEFAULT_MODEL):
    cached = metadata.cached_content_token_count or 0
    if model == HELIUM_MODEL and not 0 <= cached <= metadata.prompt_token_count:
        # Do not claim a discount from inconsistent usage data.
        cached = 0
    ordinary = max(0, metadata.prompt_token_count - cached)
    output = (metadata.candidates_token_count or 0) + (metadata.thoughts_token_count or 0)
    return generation_cost(day, ordinary, cached, output, model)

