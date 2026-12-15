// Set RELAY_TOKEN and ALERT_EMAIL in Project Settings > Script properties.
function authorizeMail() {
  MailApp.getRemainingDailyQuota();
}

function relayResult_(ok) {
  return ContentService.createTextOutput(JSON.stringify({ok: ok}))
    .setMimeType(ContentService.MimeType.JSON);
}

function doPost(e) {
  const properties = PropertiesService.getScriptProperties();
  const secret = properties.getProperty('RELAY_TOKEN');
  const recipient = properties.getProperty('ALERT_EMAIL');
  let request;
  try {
    request = JSON.parse(e.postData.contents);
  } catch (_) {
    return relayResult_(false);
  }
  if (!request || !secret || request.token !== secret || !recipient) {
    return relayResult_(false);
  }
  const today = Utilities.formatDate(new Date(), 'Asia/Jerusalem', 'yyyy-MM-dd');
  const kind = request.kind;
  if (request.day !== today || !['budget', 'denials'].includes(kind)) {
    return relayResult_(false);
  }
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(3000)) return relayResult_(false);
  try {
    const key = 'LAST_SENT_' + kind;
    if (properties.getProperty(key) === today) return relayResult_(true);
    const summary = kind === 'budget'
      ? 'ההוצאה המשוערת היום היא ' + Number(request.spent).toFixed(2) +
        ' ש״ח מתוך ' + Number(request.budget).toFixed(2) +
        ' ש״ח. סף ההתראה הוא ' + Number(request.percent) + '%.'
      : 'סף ההתראה הוא ' + Number(request.limit) + ' חסימות.';
    const counts = request.denials;
    if (!Array.isArray(counts) || counts.length !== 3 ||
        !counts.every(n => Number.isInteger(n) && n >= 0)) return relayResult_(false);
    const total = counts.reduce((sum, n) => sum + n, 0);
    const unique = request.unique_partial
      ? (request.unique ? 'לפחות ' + Number(request.unique) : 'אין נתון')
      : String(Number(request.unique));
    const title = kind === 'budget' ? 'ניצול התקציב היומי' : 'חסימות בקשות';
    MailApp.sendEmail({
      to: recipient,
      subject: 'שיבוט מחקר | ' + title,
      body: today + '\n\n' + summary +
        '\nבקשות שנחסמו: ' + total +
        '\nמכסה אישית: ' + counts[0] +
        '\nתקציב יומי נוצל: ' + counts[1] +
        '\nיתרה לא הספיקה לבקשה: ' + counts[2] +
        '\nמשתמשים ייחודיים שנחסמו: ' + unique,
    });
    properties.setProperty(key, today);
    return relayResult_(true);
  } finally {
    lock.releaseLock();
  }
}
