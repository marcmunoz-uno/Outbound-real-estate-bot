"""
ghl.py — GoHighLevel API client for Tranchi AI Setter.

Handles calendar availability, appointment creation, and contact management.
"""
import os
import requests
from datetime import datetime, timedelta, timezone


class GHLClient:
    """GoHighLevel API client."""

    def __init__(self, api_key=None, calendar_id=None, location_id=None):
        self.api_key = api_key or os.environ.get("GHL_API_KEY", "")
        self.calendar_id = calendar_id or os.environ.get("GHL_CALENDAR_ID", "l8S0FxBqnRFJY1CXQqrr")
        self.location_id = location_id or os.environ.get("GHL_LOCATION_ID", "sXAvXUKpaePasaiX4etS")
        self.base_url = "https://services.leadconnectorhq.com"

    def _headers(self):
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Version": "2021-04-15",
        }

    def get_free_slots(self, days_ahead=3):
        """Get available appointment slots for the next N days.
        Returns dict of date -> list of slot strings.
        """
        now = datetime.now(timezone.utc)
        start = now + timedelta(hours=1)  # at least 1 hour from now
        end = now + timedelta(days=days_ahead)

        start_ms = int(start.timestamp() * 1000)
        end_ms = int(end.timestamp() * 1000)

        try:
            resp = requests.get(
                f"{self.base_url}/calendars/{self.calendar_id}/free-slots",
                headers=self._headers(),
                params={"startDate": start_ms, "endDate": end_ms},
                timeout=10,
            )
            if resp.status_code == 200:
                data = resp.json()
                # Remove traceId, return only date->slots
                return {k: v for k, v in data.items() if k != "traceId"}
            return {"error": resp.text}
        except Exception as e:
            return {"error": str(e)}

    def pick_two_slots(self, days_ahead=3):
        """Pick 2 good slots to offer a lead. Spread across different days/times when possible."""
        slots_by_date = self.get_free_slots(days_ahead)
        if "error" in slots_by_date:
            return None, slots_by_date.get("error")

        all_slots = []
        for date, info in sorted(slots_by_date.items()):
            if isinstance(info, dict) and "slots" in info:
                for slot in info["slots"]:
                    all_slots.append(slot)

        if not all_slots:
            return None, "no available slots"

        if len(all_slots) == 1:
            return [all_slots[0]], None

        # Pick 2 slots spread apart — first from earliest day, second from a later day if possible
        first = all_slots[0]
        second = None
        for slot in all_slots[1:]:
            # Try to pick from a different day
            if slot[:10] != first[:10]:
                second = slot
                break
        if not second:
            # Same day, pick a different time
            second = all_slots[1] if len(all_slots) > 1 else all_slots[0]

        return [first, second], None

    # Maps UTC offset (hours) to friendly timezone label
    _TZ_LABELS = {
        -8: "PST (pacific time)",
        -7: "PDT (pacific time)",
        -6: "CST (central time)",
        -5: "CDT (central time)",
        -4: "EDT (eastern time)",
        -3: "ADT (atlantic time)",
        0:  "UTC",
    }

    def format_slot_friendly(self, slot_str):
        """Convert '2026-04-08T12:00:00-05:00' to 'tuesday april 8th at 12:00 pm CDT (central time)'."""
        try:
            dt = datetime.fromisoformat(slot_str)
            day_name = dt.strftime("%A").lower()
            month = dt.strftime("%B").lower()
            day_num = dt.day
            if 4 <= day_num <= 20 or 24 <= day_num <= 30:
                suffix = "th"
            else:
                suffix = ["st", "nd", "rd"][day_num % 10 - 1]
            hour = dt.strftime("%I:%M %p").lstrip("0").lower()
            offset = dt.utcoffset()
            tz_label = ""
            if offset is not None:
                offset_hours = int(offset.total_seconds() / 3600)
                tz_label = self._TZ_LABELS.get(offset_hours, f"UTC{offset_hours:+d}")
            return f"{day_name} {month} {day_num}{suffix} at {hour} {tz_label}".strip()
        except Exception:
            return slot_str

    def create_appointment(self, calendar_id=None, slot_time=None, contact_id=None,
                           phone=None, email=None, name=None, title=None):
        """Create an appointment on the calendar.
        Looks up the contact by phone first to get contactId, then books.
        If contact not found, creates one first.
        """
        cal_id = calendar_id or self.calendar_id

        # Step 1: Get or create contact ID
        if not contact_id and phone:
            contact_id = self._get_or_create_contact(phone, name, email)

        if not contact_id:
            return {"success": False, "error": "Could not find or create contact"}

        # Step 2: Book the appointment
        body = {
            "calendarId": cal_id,
            "locationId": self.location_id,
            "contactId": contact_id,
            "selectedTimezone": "America/Chicago",
            "selectedSlot": slot_time,
            "title": title or "Tranchi AI Strategy Call",
        }

        try:
            resp = requests.post(
                f"{self.base_url}/calendars/events/appointments",
                headers=self._headers(),
                json=body,
                timeout=15,
            )
            if resp.status_code in (200, 201):
                data = resp.json()
                return {
                    "success": True,
                    "appointment_id": data.get("id"),
                    "status": data.get("appointmentStatus", "booked"),
                    "zoom_link": data.get("address", ""),
                    "assigned_to": data.get("assignedUserId", ""),
                }
            return {"success": False, "error": resp.text, "status": resp.status_code}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _get_or_create_contact(self, phone, name=None, email=None):
        """Find existing contact by phone or create a new one. Returns contact ID."""
        from blooio import BlooioClient
        phone = BlooioClient.format_phone(phone)

        # Try to find existing contact
        try:
            resp = requests.get(
                f"{self.base_url}/contacts/search/duplicate",
                headers=self._headers(),
                params={"locationId": self.location_id, "number": phone},
                timeout=10,
            )
            if resp.status_code == 200:
                contact = resp.json().get("contact")
                if contact and contact.get("id"):
                    return contact["id"]
        except Exception:
            pass

        # Contact not found — create one
        try:
            body = {
                "locationId": self.location_id,
                "phone": phone,
            }
            if name:
                parts = name.split()
                body["firstName"] = parts[0] if parts else ""
                body["lastName"] = " ".join(parts[1:]) if len(parts) > 1 else ""
            if email:
                body["email"] = email

            resp = requests.post(
                f"{self.base_url}/contacts/",
                headers=self._headers(),
                json=body,
                timeout=10,
            )
            if resp.status_code in (200, 201):
                return resp.json().get("contact", {}).get("id")
        except Exception:
            pass

        return None

    def get_contact(self, contact_id):
        """Look up a contact by ID."""
        try:
            resp = requests.get(
                f"{self.base_url}/contacts/{contact_id}",
                headers=self._headers(),
                timeout=10,
            )
            if resp.status_code == 200:
                return resp.json().get("contact", {})
            return {"error": resp.text}
        except Exception as e:
            return {"error": str(e)}

    def search_contact_by_phone(self, phone):
        """Search for a contact by phone number."""
        try:
            resp = requests.get(
                f"{self.base_url}/contacts/search",
                headers=self._headers(),
                params={"query": phone},
                timeout=10,
            )
            if resp.status_code == 200:
                contacts = resp.json().get("contacts", [])
                return contacts[0] if contacts else None
            return None
        except Exception:
            return None
