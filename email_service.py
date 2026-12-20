import os
import logging
import smtplib
import ssl
from datetime import datetime, timedelta
from email.message import EmailMessage

from database import get_connection

logger = logging.getLogger(__name__)

PREFERENCE_COLUMNS = {
    "issue_confirmation",
    "return_confirmation",
    "due_reminders",
    "overdue_alerts",
    "reservation_alerts",
}


def create_notification(connection, user_id, title, message, *,
                        email_kind=None, email_subject=None, dedupe_key=None):
    now = datetime.utcnow().isoformat()
    cursor = connection.execute(
        """INSERT OR IGNORE INTO notifications(user_id,title,message,is_read,created_at,dedupe_key)
        VALUES(?,?,?,0,?,?)""",
        (user_id, title, message, now, dedupe_key),
    )
    if cursor.rowcount == 0:
        return

    if email_kind not in PREFERENCE_COLUMNS:
        return
    connection.execute(
        """INSERT OR IGNORE INTO notification_preferences(user_id,updated_at)
        VALUES(?,?)""",
        (user_id, now),
    )
    preferences = connection.execute(
        "SELECT email_enabled, " + email_kind + " FROM notification_preferences WHERE user_id=?",
        (user_id,),
    ).fetchone()
    if not preferences or not preferences["email_enabled"] or not preferences[email_kind]:
        return
    user = connection.execute(
        "SELECT email FROM users WHERE id=? AND is_active=1", (user_id,)
    ).fetchone()
    if not user:
        return
    event_key = dedupe_key or f"notification:{cursor.lastrowid}"
    connection.execute(
        """INSERT OR IGNORE INTO email_outbox
        (recipient,subject,body,event_key,status,attempts,next_attempt_at,created_at)
        VALUES(?,?,?,?,'pending',0,?,?)""",
        (user["email"], email_subject or title, message, event_key, now, now),
    )


def email_configuration():
    host = os.getenv("SMTP_HOST", "").strip()
    sender = os.getenv("SMTP_FROM", "").strip() or os.getenv("SMTP_USER", "").strip()
    if not host or not sender:
        return None
    try:
        port = int(os.getenv("SMTP_PORT", "587"))
    except ValueError:
        raise ValueError("SMTP_PORT must be a valid port number")
    return {
        "host": host,
        "port": port,
        "username": os.getenv("SMTP_USER", "").strip(),
        "password": os.getenv("SMTP_PASSWORD", ""),
        "sender": sender,
        "use_ssl": os.getenv("SMTP_USE_SSL", "false").strip().lower() == "true",
        "use_starttls": os.getenv("SMTP_STARTTLS", "true").strip().lower() == "true",
    }


def send_message(config, recipient, subject, body):
    message = EmailMessage()
    message["From"] = config["sender"]
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    context = ssl.create_default_context()

    if config["use_ssl"]:
        with smtplib.SMTP_SSL(config["host"], config["port"], context=context, timeout=20) as server:
            if config["username"]:
                server.login(config["username"], config["password"])
            server.send_message(message)
        return

    with smtplib.SMTP(config["host"], config["port"], timeout=20) as server:
        server.ehlo()
        if config["use_starttls"]:
            server.starttls(context=context)
            server.ehlo()
        if config["username"]:
            server.login(config["username"], config["password"])
        server.send_message(message)


def dispatch_email_outbox(batch_size=20):
    now = datetime.utcnow()
    with get_connection() as connection:
        connection.execute(
            """DELETE FROM email_outbox
            WHERE event_key LIKE 'password-reset:%'
            AND event_key NOT IN (
                SELECT 'password-reset:' || token_hash FROM password_reset_tokens
                WHERE used_at IS NULL AND expires_at>?
            )""",
            (now.isoformat(),),
        )
    config = email_configuration()
    if not config:
        return {"sent": 0, "queued": True, "configured": False}

    now = now.isoformat()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """UPDATE email_outbox SET status='pending'
            WHERE status='sending' AND created_at < ?""",
            ((datetime.utcnow() - timedelta(minutes=10)).isoformat(),),
        )
        rows = connection.execute(
            """SELECT * FROM email_outbox WHERE status='pending' AND next_attempt_at<=?
            ORDER BY id LIMIT ?""",
            (now, batch_size),
        ).fetchall()
        ids = [row["id"] for row in rows]
        for outbox_id in ids:
            connection.execute(
                "UPDATE email_outbox SET status='sending' WHERE id=? AND status='pending'",
                (outbox_id,),
            )

    sent = 0
    for row in rows:
        try:
            send_message(config, row["recipient"], row["subject"], row["body"])
        except (OSError, smtplib.SMTPException, ValueError) as error:
            attempts = row["attempts"] + 1
            delay_minutes = min(60, 2 ** min(attempts, 6))
            next_attempt = (datetime.utcnow() + timedelta(minutes=delay_minutes)).isoformat()
            status = "failed" if attempts >= 8 else "pending"
            with get_connection() as connection:
                connection.execute(
                    """UPDATE email_outbox SET status=?,attempts=?,next_attempt_at=?,last_error=?
                    WHERE id=?""",
                    (status, attempts, next_attempt, str(error)[:1000], row["id"]),
                )
            logger.warning(
                "Email delivery failed for outbox item %s; retry attempt %s",
                row["id"],
                attempts,
                exc_info=True,
            )
            continue

        with get_connection() as connection:
            connection.execute(
                """UPDATE email_outbox SET status='sent',attempts=attempts+1,sent_at=?,
                last_error=NULL,
                body=CASE WHEN event_key LIKE 'password-reset:%'
                    THEN 'Password reset email sent.' ELSE body END
                WHERE id=?""",
                (datetime.utcnow().isoformat(), row["id"]),
            )
        sent += 1
    return {"sent": sent, "queued": True, "configured": True}


def generate_due_notifications():
    now = datetime.utcnow()
    due_window = (now + timedelta(days=2)).isoformat()
    with get_connection() as connection:
        loans = connection.execute(
            """SELECT loans.id,loans.user_id,loans.due_at,books.title
            FROM loans JOIN books ON books.book_id=loans.book_id
            WHERE loans.request_status='approved' AND loans.return_status='none'
            AND loans.due_at IS NOT NULL AND loans.due_at<=?""",
            (due_window,),
        ).fetchall()
        for loan in loans:
            due = datetime.fromisoformat(loan["due_at"])
            if due > now:
                key = f"loan:{loan['id']}:due:{due.date().isoformat()}"
                create_notification(
                    connection, loan["user_id"], "Book due soon",
                    f"{loan['title']} is due on {due.strftime('%d %b %Y')}. Please return it on time.",
                    email_kind="due_reminders", email_subject="Library due-date reminder",
                    dedupe_key=key,
                )
            else:
                key = f"loan:{loan['id']}:overdue:{now.date().isoformat()}"
                days = max(1, (now.date() - due.date()).days)
                create_notification(
                    connection, loan["user_id"], "Book overdue",
                    f"{loan['title']} is {days} day(s) overdue. Please return it as soon as possible.",
                    email_kind="overdue_alerts", email_subject="Library overdue notice",
                    dedupe_key=key,
                )
    return len(loans)
