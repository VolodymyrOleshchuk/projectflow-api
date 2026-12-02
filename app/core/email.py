"""Small synchronous SMTP client; invoked only by background tasks."""

import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from pydantic import EmailStr, TypeAdapter

from app.core.config import Settings

_email_address = TypeAdapter(EmailStr)


class SmtpEmailService:
    """Send plain text using validated headers, TLS verification, and timeouts."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def send(self, recipient: str, subject: str, body: str) -> None:
        if any(character in recipient + subject for character in "\r\n\x00"):
            raise ValueError("Email headers cannot contain control characters")
        recipient = str(_email_address.validate_python(recipient))
        message = EmailMessage()
        message["From"] = str(self.settings.smtp_from_email)
        message["To"] = recipient
        message["Subject"] = subject
        message["Date"] = formatdate(usegmt=True)
        message["Message-ID"] = make_msgid()
        message.set_content(body)
        options = {
            "host": self.settings.smtp_host,
            "port": self.settings.smtp_port,
            "timeout": self.settings.smtp_timeout_seconds,
            "local_hostname": "projectflow",
        }
        if self.settings.smtp_ssl:
            connection = smtplib.SMTP_SSL(
                **options, context=ssl.create_default_context()
            )
        else:
            connection = smtplib.SMTP(**options)
        with connection as smtp:
            if self.settings.smtp_starttls:
                smtp.starttls(context=ssl.create_default_context())
            if self.settings.smtp_username:
                smtp.login(
                    self.settings.smtp_username,
                    self.settings.smtp_password.get_secret_value(),
                )
            smtp.send_message(message)
