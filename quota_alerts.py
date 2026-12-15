"""Send enabled daily quota alerts to the configured mail relay."""

import logging

import requests
import streamlit as st

import usage_accounting as accounting

DENIAL_FIELDS = (
    "denied_user_quota", "denied_daily_budget", "denied_request_budget",
)


def check(db):
    try:
        url = st.secrets.get("QUOTA_ALERT_WEBHOOK_URL")
        token = st.secrets.get("QUOTA_ALERT_WEBHOOK_TOKEN")
        if not url or not token:
            return
        settings_snapshot = accounting.settings_ref(db).get()
        settings = settings_snapshot.to_dict() or {}
        percent = settings.get("alert_budget_percent", 0)
        limit = settings.get("alert_denial_limit", 0)
        if not percent and not limit:
            return

        day = accounting.today()
        daily = accounting.day_ref(db, day)
        snapshot = daily.get()
        data = snapshot.to_dict() or {}
        spent, _ = accounting.usage(snapshot)
        _, budget, _ = accounting.settings(settings_snapshot)
        denials = [data.get(field, 0) for field in DENIAL_FIELDS]
        total = sum(denials)
        crossings = {
            "budget": bool(percent and budget and
                           accounting.budget_comparison(spent * 100, budget * percent) >= 0),
            "denials": bool(limit and total >= limit),
        }
        for kind, crossed in crossings.items():
            sent_field = f"email_alert_{kind}_sent"
            if not crossed or data.get(sent_field):
                continue
            try:
                response = requests.post(url, json={
                    "token": token, "kind": kind, "day": day.isoformat(),
                    "spent": round(accounting.ledger_ils(spent), 2),
                    "budget": budget / accounting.MICRO_ILS,
                    "percent": percent, "limit": limit, "denials": denials,
                    "unique": data.get("unique_denied_users", 0),
                    "unique_partial": data.get("denials_with_user", 0) < total,
                }, timeout=(3, 5))
                response.raise_for_status()
                if response.json().get("ok") is True:
                    daily.set({sent_field: True}, merge=True)
                else:
                    logging.warning("Quota mail relay declined the %s alert", kind)
            except Exception:
                logging.warning("Quota mail relay failed for the %s alert", kind)
    except Exception:
        logging.warning("Could not check daily quota alerts")
