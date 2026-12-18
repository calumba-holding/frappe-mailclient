"""Frappe v16 declarative composition root for Mailclient."""

from __future__ import annotations

app_name = "mailclient"
app_title = "Mailclient"
app_publisher = "Frappe Mailclient Contributors"
app_description = "Keyboard-first, collaborative, AI-native email client for Frappe v16"
app_email = "dev@frappe-mailclient.local"
app_license = "MIT"
required_apps = ["frappe"]

add_to_apps_screen = [
    {
        "name": "mailclient",
        "logo": "/assets/mailclient/frontend/favicon.svg",
        "title": "Mail",
        "route": "/mailclient",
    }
]

website_route_rules = [
    {"from_route": "/mailclient/<path:app_path>", "to_route": "mailclient"},
]

doc_events = {
    "Communication": {
        "after_insert": "mailclient.mail.framework.on_communication_after_insert",
        "on_update": "mailclient.mail.framework.on_communication_on_update",
        "on_trash": "mailclient.mail.framework.on_communication_on_trash",
    },
    "ToDo": {
        "after_insert": "mailclient.mail.framework.on_todo_changed",
        "on_update": "mailclient.mail.framework.on_todo_changed",
        "on_trash": "mailclient.mail.framework.on_todo_changed",
    },
}

after_migrate = [
    "mailclient.mail.framework.on_after_migrate",
]

scheduler_events = {
    "cron": {
        "* * * * *": [
            "mailclient.mail.jobs.process_due_snoozes_and_reminders",
        ],
    },
}

extend_doctype_class = {
    "Email Queue": ["mailclient.mail.framework.MailclientEmailQueue"],
}
