"""plugins/son_mesajlar.py - the messages waiting in Windows' notification centre:
WhatsApp, and the phone's own through Phone Link. Read only when the user asks.
Opens no chat, so nothing is marked as read; sees only notifications not yet cleared."""
import asyncio
import threading

PLUGIN = {
    "name": "recent_messages",
    "description": ("Lists the user's latest incoming messages from Windows notifications: WhatsApp, SMS and "
                    "phone notifications that come through Phone Link. Use ONLY when the user asks, such as "
                    "'son mesajlar\u0131m\u0131 listele', 'WhatsApp'a bak', 'telefonuma ne geldi'. Reads, never "
                    "replies."),
    "parameters": {"type": "OBJECT", "properties": {
        "source": {"type": "STRING", "description": "whatsapp | phone | all"},
        "count": {"type": "INTEGER", "description": "How many, 1 to 15. Default 5."}}, "required": []},
}
PHONE = ("telefon ba\u011flant\u0131s\u0131", "phone link", "your phone")
CHAT = ("whatsapp", "telegram", "messages", "mesajlar") + PHONE
DENIED = ("Windows does not let Jarvis read notifications. Tell the user: Windows Settings, Privacy & "
          "security, Notifications: allow apps to access notifications.")


def pick(items: list, source: str, count: int) -> list:
    """items: (app, time, [lines]). Newest first, only from message apps."""
    def wanted(app, lines):
        a = app.lower()
        phone = any(p in a for p in PHONE)
        if source == "whatsapp":
            return "whatsapp" in a or (phone and "whatsapp" in " ".join(lines).lower())
        return phone if source == "phone" else any(c in a for c in CHAT)
    good = [i for i in items if i[2] and wanted(i[0], i[2])]
    return sorted(good, key=lambda i: i[1], reverse=True)[:max(1, min(15, count))]


async def _fetch():
    from winrt.windows.ui.notifications import NotificationKinds
    from winrt.windows.ui.notifications.management import (UserNotificationListener,
                                                           UserNotificationListenerAccessStatus)
    listener = UserNotificationListener.current
    if await listener.request_access_async() != UserNotificationListenerAccessStatus.ALLOWED:
        return None
    out = []
    for n in await listener.get_notifications_async(NotificationKinds.TOAST):
        try:
            binding = n.notification.visual.get_binding("ToastGeneric")
            lines = [t.text for t in binding.get_text_elements() if t.text] if binding else []
            out.append((n.app_info.display_info.display_name, n.creation_time, lines))
        except Exception:
            continue                 # an app that has been removed since
    return out


def run(parameters: dict, player=None, session_memory=None) -> str:
    box = {}

    def work():
        try:
            box["items"] = asyncio.run(_fetch())
        except ImportError:
            box["error"] = ("The notification library is missing. Tell the user to run: "
                            "py -3.12 jarvis_ayar.py")
        except Exception as e:
            box["error"] = f"Notifications could not be read: {e}"
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(12)
    if "error" in box:
        return box["error"]
    if "items" not in box:
        return "Windows did not answer in time."
    if box["items"] is None:
        return DENIED
    try:
        count = int(parameters.get("count") or 5)
    except (TypeError, ValueError):
        count = 5
    source = str(parameters.get("source") or "all").lower()
    found = pick(box["items"], source if source in ("whatsapp", "phone") else "all", count)
    if not found:
        return ("No waiting message notifications were found. Tell the user that only notifications still in "
                "the Windows notification centre can be seen, and that WhatsApp or Phone Link must be open.")
    text = "\n\n".join(f"{when.astimezone():%d.%m %H:%M}  [{app}]  " + " | ".join(lines)[:300]
                       for app, when, lines in found)
    if player:
        try:
            player.show_content("SON MESAJLAR", text)
        except Exception:
            pass
    from core import outcome
    return ("List who wrote and the gist, briefly. They are also on the screen.\n"
            + outcome.untrusted("messages", text))
