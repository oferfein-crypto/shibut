"""Private lecturer console for the Shibut Mehkar teaching assistant."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import altair as alt
import streamlit as st

import chat_store_v2 as chat_store
import quota_tracking_v2 as usage_limits
from lecturer_instructions import (
    github_settings,
    load_lecturer_instructions_record,
    save_lecturer_instructions,
)


st.set_page_config(page_title="שיבוט מחקר | ניהול למרצה", page_icon="📚", layout="wide")
st.markdown(
    """
    <style>
    [data-testid="stMain"] {
        direction: rtl;
        text-align: right;
    }
    [data-testid="stMain"] :is(p, h1, h2, h3, label, textarea, input) {
        direction: rtl;
        text-align: right;
    }
    [data-testid="stDialog"] [role="dialog"] {
        direction: rtl;
        text-align: right;
    }
    [data-testid="stDialog"] [role="dialog"] h2 {
        justify-content: flex-start;
        padding-inline-end: 3.5rem;
    }
    [data-testid="stDialog"] [role="dialog"] [data-testid="stAlert"] p {
        direction: rtl;
        text-align: right;
    }
    [data-testid="stDialog"] [role="dialog"] button[aria-label="Close"] {
        left: 1.5rem;
        right: auto;
    }
    /* Keep transcript text and list markers aligned at every nesting level. */
    .stChatMessage [data-testid="stMarkdownContainer"],
    .stChatMessage [data-testid="stMarkdownContainer"] :is(
        p, h1, h2, h3, h4, h5, h6, blockquote, ul, ol, li
    ) {
        direction: rtl !important;
        text-align: right !important;
    }
    .stChatMessage [data-testid="stMarkdownContainer"] :is(ul, ol) {
        margin-inline: 0 !important;
        padding-inline-start: 1.6rem !important;
        padding-inline-end: 0 !important;
        list-style-position: outside;
    }
    [data-testid="stVegaLiteChart"] {
        direction: ltr;
    }
    </style>
    """,
    unsafe_allow_html=True,
)
st.title("שיבוט מחקר | ניהול למרצה")

try:
    allowed_emails = {
        email.strip().casefold()
        for email in st.secrets.get("LECTURER_EMAIL", "").split(",")
        if email.strip()
    }
    auth_configured = bool(st.secrets.get("auth"))
except Exception:
    allowed_emails = set()
    auth_configured = False
if not allowed_emails or not auth_configured:
    st.info("יש להשלים את הגדרות הכניסה של אפליקציית המרצה.")
    st.stop()

if not st.user.is_logged_in:
    if st.button("התחבר באמצעות Google", type="primary"):
        st.login()
    st.stop()

if st.button("התנתק"):
    st.logout()
if (
    st.user.get("email_verified") is not True
    or str(st.user.get("email", "")).strip().casefold() not in allowed_emails
):
    st.error("לחשבון Google זה אין גישה לאפליקציית המרצה.")
    st.stop()


def edit_instructions():
    if github_settings() is None:
        st.info("יש להגדיר את המאגר הפרטי של ההנחיות ב-Secrets של אפליקציית המרצה.")
        return
    if st.session_state.pop("instructions_saved", False):
        st.session_state.pop("instructions_draft", None)
        st.success("ההנחיות נשמרו. האפליקציה לסטודנטים תטען אותן ברענון הבא בתוך כדקה.")
    if st.button("טען מחדש מ-GitHub והשלך טיוטה"):
        load_lecturer_instructions_record.clear()
        st.session_state.pop("instructions_record", None)
        st.session_state.pop("instructions_draft", None)
    if "instructions_record" not in st.session_state:
        try:
            st.session_state.instructions_record = load_lecturer_instructions_record()
        except Exception:
            st.error("טעינת ההנחיות נכשלה. בדוק את המאגר, הענף והרשאת הקריאה.")
            return
    instructions, sha = st.session_state.instructions_record
    with st.form("edit_instructions"):
        draft = st.text_area("הנחיות נוספות לכל הסטודנטים", value=instructions, height=400,
                             key="instructions_draft")
        submitted = st.form_submit_button("שמור הנחיות", type="primary")
    if submitted:
        try:
            save_lecturer_instructions(draft, sha)
        except RuntimeError as exc:
            st.error(str(exc))
        except Exception:
            st.error("שמירת ההנחיות נכשלה. בדוק שלחשבון ה-GitHub יש הרשאת כתיבה.")
        else:
            st.session_state.pop("instructions_record", None)
            st.session_state.instructions_saved = True
            st.rerun()


@st.cache_resource(show_spinner=False)
def get_chat_db(credential_json):
    return chat_store.firestore_client(credential_json)


@st.dialog("ריקון מאגר השיחות הכללי")
def confirm_archive_clear(chat_db, cutoff):
    st.warning(
        "כל השיחות הנוכחיות יוסרו מלוח המרצה ומהייצוא הכללי. "
        "הסטודנטים ימשיכו לראות את השיחות ששמרו בחשבון שלהם. "
        "נתוני המקור יישארו ב-Firestore. לא ניתן לבטל את הריקון דרך ממשק המרצה."
    )
    confirm, cancel = st.columns(2)
    if cancel.button("ביטול"):
        st.rerun()
    if confirm.button("כן, רוקן את המאגר הכללי", type="primary"):
        try:
            cleared = chat_store.clear_lecturer_archive(chat_db, cutoff)
        except Exception:
            st.error("לא ניתן היה לרוקן את המאגר. רענן את הלוח ובדוק את מצבו לפני ניסיון נוסף.")
            return
        if not cleared:
            st.warning("המאגר כבר רוקן מאז פתיחת החלון. לחץ על ביטול כדי לרענן את הלוח.")
            return
        st.session_state.admin_archive_cleared = True
        st.rerun()


def conversation_time(stamp):
    if stamp is None:
        return "אין נתון"
    return stamp.astimezone(ZoneInfo("Asia/Jerusalem")).strftime("%d/%m/%Y %H:%M:%S")


def show_conversations():
    credential_json = st.secrets.get("FIREBASE_SERVICE_ACCOUNT_JSON", "")
    try:
        chat_db = get_chat_db(credential_json) if credential_json else None
    except Exception:
        chat_db = None
    st.subheader("📚 מאגר השיחות — לוח בקרה למרצה")
    if chat_db is None:
        st.error("Firestore אינו מחובר. הגדר FIREBASE_SERVICE_ACCOUNT_JSON ב-Secrets.")
    else:
        try:
            cutoff = chat_store.lecturer_archive_cutoff(chat_db)
            if cutoff != st.session_state.get("admin_archive_cutoff"):
                st.session_state.admin_archive_cutoff = cutoff
                for key in ("admin_export_data", "admin_content_results",
                            "admin_content_search_term", "admin_content_filter",
                            "admin_date_start", "admin_date_end", "admin_thread_select_by_creation"):
                    st.session_state.pop(key, None)
            if st.session_state.pop("admin_archive_cleared", False):
                st.success("מאגר השיחות הכללי רוקן. שיחות חדשות יופיעו כאן.")
            recent = sorted(
                chat_store.all_threads(chat_db, after=cutoff),
                key=lambda row: row.get("updated_at") or datetime.min.replace(tzinfo=timezone.utc),
                reverse=True,
            )
            if recent and st.button("רוקן את מאגר השיחות הכללי"):
                confirm_archive_clear(chat_db, cutoff)
            total_recent = len(recent)
            google_recent = sum(row.get("auth_mode") == "google" for row in recent)
            guest_recent = total_recent - google_recent
            c1, c2, c3 = st.columns(3)
            c1.metric("שיחות שמורות", total_recent)
            c2.metric("עם Google", google_recent)
            c3.metric("שיחות אורח", guest_recent)
            if recent:
                per_day = {}
                for row in recent:
                    stamp = row.get("created_at")
                    if stamp:
                        day = stamp.astimezone(ZoneInfo("Asia/Jerusalem")).date()
                        per_day[day] = per_day.get(day, 0) + 1
                if per_day:
                    st.caption("שיחות חדשות לפי יום")
                    daily_counts = [
                        {"day": day.strftime("%d/%m/%Y"), "count": per_day[day]}
                        for day in sorted(per_day)
                    ]
                    chart = alt.Chart(alt.Data(values=daily_counts)).mark_bar().encode(
                        x=alt.X(
                            "day:O",
                            title="תאריך",
                            sort=[row["day"] for row in daily_counts],
                            axis=alt.Axis(labelAngle=0, labelOverlap="greedy", labelPadding=8),
                        ),
                        y=alt.Y("count:Q", title="שיחות", axis=alt.Axis(tickMinStep=1)),
                        tooltip=[
                            alt.Tooltip("day:O", title="תאריך"),
                            alt.Tooltip("count:Q", title="שיחות"),
                        ],
                    )
                    st.altair_chart(chart, width="stretch")

                filter_mode = st.selectbox("סוג התחברות", ["הכול", "Google", "אורח"])
                title_query = st.text_input("חיפוש בכותרת השיחה", "").strip().lower()
                with st.expander("סינון לפי תאריכים"):
                    earliest = min(
                        (r["created_at"].astimezone(ZoneInfo("Asia/Jerusalem")).date()
                         for r in recent if r.get("created_at")),
                        default=datetime.now(ZoneInfo("Asia/Jerusalem")).date(),
                    )
                    start_date = st.date_input("מתאריך", value=earliest, key="admin_date_start")
                    end_date = st.date_input(
                        "עד תאריך", value=datetime.now(ZoneInfo("Asia/Jerusalem")).date(),
                        key="admin_date_end",
                    )
                display_rows = [
                    row for row in recent
                    if (filter_mode == "הכול" or
                        row.get("auth_mode") == ("google" if filter_mode == "Google" else "guest"))
                    and (not title_query or title_query in row.get("title", "").lower())
                    and (not row.get("created_at") or
                         start_date <= row["created_at"].astimezone(ZoneInfo("Asia/Jerusalem")).date() <= end_date)
                ]
                with st.expander("חיפוש בטקסט של שיחות"):
                    st.caption("החיפוש עובר על כל השיחות שנכללות בסינון, "
                               "והוא עשוי לצרוך קריאות נוספות במסד הנתונים.")
                    term = st.text_input("מילה או ביטוי מתוך ההודעות", key="admin_fulltext_term")
                    if st.button("חפש בתמלילים", key="admin_fulltext_search") and term.strip():
                        results = []
                        for row in display_rows:
                            if any(term.casefold() in str(msg.get("content", "")).casefold()
                                   for msg in chat_store.read_messages(chat_db, row["id"])):
                                results.append(row["id"])
                        st.session_state.admin_content_results = results
                        st.session_state.admin_content_search_term = term
                    if "admin_content_results" in st.session_state:
                        st.caption(
                            f"נמצאו {len(st.session_state.admin_content_results)} שיחות המכילות "
                            f"'{st.session_state.get('admin_content_search_term', '')}' "
                            "(בהתאם למסננים בזמן ביצוע החיפוש)."
                        )
                        if st.checkbox("הצג להלן רק שיחות שנמצאו בחיפוש", key="admin_content_filter"):
                            matches = set(st.session_state.admin_content_results)
                            display_rows = [row for row in display_rows if row["id"] in matches]

                st.caption(f"נמצאו {len(display_rows)} שיחות לאחר הסינון")
                if display_rows:
                    newest_first = sorted(
                        display_rows,
                        key=lambda row: row.get("created_at") or datetime.min.replace(tzinfo=timezone.utc),
                        reverse=True,
                    )
                    choices = {row["id"]: row for row in newest_first}
                    chosen = st.selectbox(
                        "עיון בתמליל שיחה", list(choices), index=0,
                        format_func=lambda ident: (
                            f"{conversation_time(choices[ident].get('created_at'))} · "
                            f"{choices[ident].get('title','שיחה')[:70]} — "
                            f"{'Google' if choices[ident].get('auth_mode') == 'google' else 'אורח'}"
                        ),
                        key="admin_thread_select_by_creation",
                    )
                    if chosen:
                        selected = choices[chosen]
                        st.caption("מזהה משתמש אנונימי: " + selected.get("owner_key", ""))
                        messages = list(chat_store.read_messages(chat_db, chosen))
                        try:
                            blocked = [
                                row.to_dict() for row in chat_db.collection(chat_store.COLLECTION)
                                .document(chosen).collection("quota_denials").order_by("created_at").stream()
                            ]
                        except Exception:
                            blocked = []
                            st.warning("לא ניתן לטעון כרגע את החסימות של השיחה.")
                        timeline = [(item, False) for item in messages] + [(item, True) for item in blocked]
                        timeline.sort(key=lambda entry: entry[0].get("created_at")
                                      or datetime.min.replace(tzinfo=timezone.utc))
                        latest = max(
                            (stamp for stamp in [selected.get("updated_at"),
                                                  *(row.get("created_at") for row in blocked)]
                             if stamp is not None), default=None,
                        )
                        st.caption(f"נפתחה ב־{conversation_time(selected.get('created_at'))} · "
                                   f"פעילות אחרונה ב־{conversation_time(latest)} · שעון ישראל")
                        for item, is_blocked in timeline:
                            timestamp = conversation_time(item.get("created_at"))
                            if is_blocked:
                                reason = dict(usage_limits.DENIAL_COLUMNS).get(item.get("reason"), "בקשה נחסמה")
                                st.warning(f"{timestamp} · {reason}")
                                continue
                            with st.chat_message("user" if item.get("role") == "user" else "assistant"):
                                model_label = usage_limits.MODEL_LABELS.get(item.get("model"))
                                st.caption(
                                    f"{timestamp} · {model_label}" if model_label else timestamp
                                )
                                st.markdown(item.get("content", ""))
                                if item.get("graphic"):
                                    st.caption("התשובה כוללת גרף או שקופית. נתוני התצוגה נשמרו.")
                        st.download_button(
                            "הורד שיחה זו (CSV)",
                            chat_store.transcript_csv(chat_db, [selected]),
                            file_name=f"shibut_thread_{chosen}.csv",
                            mime="text/csv",
                        )
            if recent and st.button("הכן ייצוא של כל השיחות (CSV)", key="admin_export_all"):
                with st.spinner("מייצא את כל השיחות השמורות; פעולה זו צורכת קריאות Firestore..."):
                    st.session_state.admin_export_data = chat_store.transcript_csv(
                        chat_db, recent
                    )
            if st.session_state.get("admin_export_data"):
                st.download_button(
                    "הורד את כל השיחות", st.session_state.admin_export_data,
                    file_name="shibut_all_conversations.csv", mime="text/csv",
                    key="admin_download_all",
                )
        except Exception:
            st.error("לא ניתן לטעון כרגע את נתוני מאגר השיחות. בדוק את חיבור Firestore.")
    st.markdown("---")

def manage_model():
    st.subheader("בחירת מודל")
    try:
        db = get_chat_db(st.secrets["FIREBASE_SERVICE_ACCOUNT_JSON"])
        current = usage_limits.selected_model(usage_limits.settings_ref(db).get())
    except Exception:
        st.error("לא ניתן לקרוא את הגדרת המודל מ-Firestore.")
        return
    if st.session_state.pop("model_choice_saved", False):
        st.success("בחירת המודל נשמרה ותחול על השאלות הבאות.")
    st.success(f"המודל הפעיל: {usage_limits.MODEL_LABELS[current]}")
    st.caption("הבחירה חלה על כלל משתמשי שיבוט מחקר, גם בשיחות שכבר פתוחות. "
               "רק בקשה חדשה תשתמש במודל שנבחר; תשובות קודמות אינן משתנות.")
    options = list(usage_limits.MODEL_LABELS)
    with st.form("choose_model"):
        choice = st.radio(
            "מודל למענה על שאלות", options, index=options.index(current),
            format_func=lambda model: usage_limits.MODEL_LABELS[model],
        )
        st.caption("שני המודלים פועלים ברמת חשיבה Low. "
                   "עד 31.12 מחיר הקלט והפלט של 3.8 Flash נמוך יותר. "
                   "ב-Helium המטמון אוטומטי וההנחה אינה מובטחת.")
        if st.form_submit_button("שמור בחירת מודל", type="primary"):
            try:
                usage_limits.save_model(db, choice)
            except Exception:
                st.error("שמירת בחירת המודל נכשלה.")
            else:
                st.session_state.model_choice_saved = True
                st.rerun()


def manage_usage():
    st.subheader("מכסות והוצאות")
    try:
        db = get_chat_db(st.secrets["FIREBASE_SERVICE_ACCOUNT_JSON"])
        ref = usage_limits.settings_ref(db)
        settings_snapshot = ref.get()
        messages, budget, step_bonus = usage_limits.settings(settings_snapshot)
        alert_settings = settings_snapshot.to_dict() or {}
        day = usage_limits.today()
        billing_ref = db.collection("shibut_google_billing_v1").document(day.strftime("%Y-%m"))
        billing = billing_ref.get().to_dict() or {}
        refs = [usage_limits.day_ref(db, day.replace(day=i)) for i in range(1, day.day + 1)]
        snapshots = {snapshot.id: snapshot for snapshot in db.get_all(refs)}
        rows = {key: usage_limits.usage(snapshot) for key, snapshot in snapshots.items()}
    except Exception:
        st.error("לא ניתן לקרוא את הגדרות השימוש ואת נתוני ההוצאה.")
        return

    scale = usage_limits.MICRO_ILS
    cutoff = billing.get("through", "")
    reported_ils = billing.get("billed_micro_ils", 0) / scale
    month_spend = sum(spend for date_key, (spend, _) in rows.items() if date_key > cutoff)
    month_reserved = sum(reserved for date_key, (_, reserved) in rows.items() if date_key > cutoff)
    today_spend = rows.get(day.isoformat(), (0, 0))[0]
    month_ils = reported_ils + usage_limits.ledger_ils(month_spend)
    col_month, col_day = st.columns(2)
    label = "הוצאה מתחילת החודש" if cutoff else "הוצאה משוערת מאז תחילת המדידה"
    col_month.metric(label, f"{month_ils:,.2f} ש״ח")
    col_day.metric("הוצאה משוערת היום", f"{usage_limits.ledger_ils(today_spend):,.2f} ש״ח")
    if cutoff:
        st.caption(
            f"חיוב לפי דוח Google עד {cutoff}: {reported_ils:,.2f} ש״ח. "
            f"אומדן לימים שאחריו: {usage_limits.ledger_ils(month_spend):,.2f} ש״ח."
        )
    else:
        st.info("כדי לכלול חיובים מוקדמים יותר, הזן את הסכום המצטבר מדוח Google מתחת למכסות.")
    if month_reserved:
        st.caption(
            f"סכום שמור לבקשות בתהליך או ללא נתוני שימוש: "
            f"{usage_limits.ledger_ils(month_reserved):,.2f} ש״ח."
        )
    st.caption(
        f"האומדן והתקרה מחושבים לפי {usage_limits.ILS_PER_USD:.4f} ש״ח לדולר "
        "(שער יציג ל־11.12.2026). סכומים מדוח Google מוזנים בשקלים כפי שהם. "
        "ההוצאה מחושבת לפי המודל ששימש בכל בקשה. החל מ־12.1.2027 "
        "אומדן Helium מניח באופן שמרני תעריף כתיבה למטמון לכל הקלט שלא נקרא מהמטמון."
    )
    with st.form("usage_limits"):
        new_messages = st.number_input("מספר הודעות מרבי למשתמש ביום", min_value=0,
                                       value=messages, step=1)
        new_step_bonus = st.number_input(
            "הודעות נוספות במצב צעד אחר צעד", min_value=0, value=step_bonus, step=1,
        )
        st.caption("התוספת זמינה במצב צעד אחר צעד לאחר ניצול מכסת הבסיס המשותפת.")
        new_budget = st.number_input("תקרת הוצאה יומית לכל האפליקציה (ש״ח)", min_value=0.0,
                                     value=budget / scale, step=0.5, format="%.2f")
        st.caption("המכסות מתחדשות בחצות לפי שעון ישראל. ערך 0 עוצר שליחת הודעות חדשות.")
        if st.form_submit_button("שמור מכסות", type="primary"):
            try:
                ref.set({
                    "daily_messages": int(new_messages),
                    "step_by_step_bonus": int(new_step_bonus),
                    "daily_budget_micro_ils": round(new_budget * scale),
                }, merge=True)
            except Exception:
                st.error("שמירת המכסות נכשלה.")
            else:
                st.success("המכסות נשמרו ויחולו על בקשות חדשות.")


    st.subheader("התראות במייל")
    with st.form("quota_email_alerts"):
        alert_percent = st.number_input(
            "התראה בניצול התקציב היומי (%)", min_value=0, max_value=100,
            value=alert_settings.get("alert_budget_percent", 0), step=1,
        )
        alert_denials = st.number_input(
            "התראה במספר חסימות ביום", min_value=0,
            value=alert_settings.get("alert_denial_limit", 0), step=1,
        )
        st.caption("0 מכבה את ההתראה. כל סוג התראה נשלח פעם ביום לאחר חיבור שירות הדוא״ל.")
        if st.form_submit_button("שמור התראות"):
            try:
                ref.set({
                    "alert_budget_percent": int(alert_percent),
                    "alert_denial_limit": int(alert_denials),
                }, merge=True)
            except Exception:
                st.error("שמירת ספי ההתראה נכשלה.")
            else:
                st.success("ספי ההתראה נשמרו.")

    st.subheader("בקשות שנחסמו לפי יום")
    st.caption(
        "מתחילת החודש, לפי שעון ישראל. כל ניסיון שנחסם נספר פעם אחת, "
        "לפי ההודעה שהוצגה. אפס מציין שלא נרשמו חסימות; הספירה החלה עם העדכון. "
        "ההוצאות הן אומדן לפי רישומי האפליקציה (ללא סכומים ששוריינו לבקשות שטרם הסתיימו); "
        "אפס מציין שלא נרשמה הוצאה. הסכום המצטבר מדוח Google אינו מחולק לימים."
    )
    denials = []
    for day_number in range(day.day, 0, -1):
        date_key = day.replace(day=day_number).isoformat()
        snapshot = snapshots.get(date_key)
        data = (snapshot.to_dict() or {}) if snapshot else {}
        counts = {
            "מכסה אישית מוצתה": data.get("denied_user_quota", 0),
            "תקציב יומי נוצל": data.get("denied_daily_budget", 0),
            "יתרה לא הספיקה לבקשה": data.get("denied_request_budget", 0),
        }
        total = sum(counts.values())
        unique_users = data.get("unique_denied_users", 0)
        if data.get("denials_with_user", 0) < total:
            unique_label = f"לפחות {unique_users}" if unique_users else "אין נתון"
        else:
            unique_label = str(unique_users)
        denials.append({
            "תאריך": date_key,
            "הוצאה יומית (ש״ח)": round(usage_limits.ledger_ils(rows.get(date_key, (0, 0))[0]), 2),
            **counts, "סה״כ חסימות": total,
            "משתמשים ייחודיים שנחסמו": unique_label,
        })
    st.dataframe(
        denials, hide_index=True, width="stretch",
        column_order=[
            "משתמשים ייחודיים שנחסמו", "סה״כ חסימות",
            "יתרה לא הספיקה לבקשה", "תקציב יומי נוצל", "מכסה אישית מוצתה",
            "הוצאה יומית (ש״ח)", "תאריך",
        ],
        column_config={
            "הוצאה יומית (ש״ח)": st.column_config.NumberColumn(format="%.2f"),
        },
    )

    st.subheader("השלמת הוצאות מדוח Google")
    month_start = day.replace(day=1)
    yesterday = day - timedelta(days=1)
    if yesterday < month_start:
        st.caption("אפשר להזין חיובים מצטברים לאחר סיום היום הראשון של החודש.")
        return
    with st.form("google_billing_month_to_date"):
        until = st.date_input(
            "היום האחרון שנכלל בסכום",
            value=datetime.fromisoformat(cutoff).date() if cutoff else yesterday,
            min_value=month_start, max_value=yesterday,
        )
        billed = st.number_input(
            "סך חיובי Gemini מתחילת החודש עד היום שנבחר (ש״ח)",
            min_value=0.0, value=reported_ils, step=0.5, format="%.2f",
        )
        st.caption(
            "בחר ימים שהסתיימו והזן סכום מצטבר עבור הפרויקט של שיבוט מחקר. "
            "הסכום יחליף את אומדן האפליקציה עד התאריך שנבחר. "
            "אם הדוח מוצג בשעון Pacific, ייתכן פער בשעות סביב יום המעבר."
        )
        if st.form_submit_button("שמור סכום מדוח Google"):
            try:
                billing_ref.set({
                    "through": until.isoformat(),
                    "billed_micro_ils": round(billed * scale),
                })
            except Exception:
                st.error("שמירת הסכום מדוח Google נכשלה.")
            else:
                st.rerun()


section = st.radio("תצוגה", ["עריכת הנחיות", "לוח שיחות", "מכסות והוצאות", "בחירת מודל"], horizontal=True)
if section == "עריכת הנחיות":
    edit_instructions()
elif section == "לוח שיחות":
    show_conversations()
elif section == "בחירת מודל":
    manage_model()
else:
    manage_usage()

