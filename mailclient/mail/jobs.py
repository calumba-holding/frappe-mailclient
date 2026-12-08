"""Scheduled background jobs for snooze wake-up, reply reminders, and sealed send release."""

from __future__ import annotations

from mailclient.mail import process_due_sealed_drafts, process_due_timers


def process_due_snoozes_and_reminders() -> dict[str, int]:
    timer_result = process_due_timers()
    released = process_due_sealed_drafts()
    return {"woken": timer_result["woken"], "released_drafts": released}
