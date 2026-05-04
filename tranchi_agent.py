"""
tranchi_agent.py — Tranchi AI Setter Agent

Single AI agent that handles 4 pipeline behaviors via iMessage:
1. CALL SETTING — qualify opt-ins and book strategy sessions
2. CALL NURTURING — confirm bookings, drip content, maximize show rate
3. UPSELL — convert Tranchi Pro users to Operator
4. DEAD LEAD RECOVERY — re-engage no-shows and cancellations

Built on Blue Agent (Blooio + Claude). Triggered by GHL webhooks.
"""
import json
import os
import threading
import time
import random
from datetime import datetime, timezone

from pathlib import Path

from agent import Agent
from ghl import GHLClient


# ── Load System Prompt from File ───────────────────────────────────────────
_prompt_path = Path(__file__).parent / "system_prompt.md"
SYSTEM_PROMPT = _prompt_path.read_text(encoding="utf-8")


# ── Funnel-Specific Asset Links ────────────────────────────────────────────
FUNNEL_ASSETS = {
    "marc": {
        "vsl": "https://airealestategoldrush.com/watch?el=marc_ai",
        "ty_page": "https://airealestategoldrush.com/confirmed",
        "free_course": "https://airealestategoldrush.com/free-course?el=marc_ai",
        "testimonials": "https://airealestategoldrush.com/testimonials?el=marc_ai",
    },
    "yazan": {
        "vsl": "https://airealestategoldrush.com/training?el=yazan_ai",
        "ty_page": "https://airealestategoldrush.com/booked",
        "free_course": "https://airealestategoldrush.com/freecourse?el=yazan_ai",
        "testimonials": "https://airealestategoldrush.com/testimonials?el=yazan_ai",
    },
    "main": {
        "vsl": "https://airealestategoldrush.com/training-vsl?el=main_ai",
        "ty_page": "https://airealestategoldrush.com/call-confirmed",
        "free_course": "https://airealestategoldrush.com/freecourse?el=main_ai",
        "testimonials": "https://airealestategoldrush.com/testimonials?el=main_ai",
    },
    "deeb": {
        "vsl": "https://airealestategoldrush.com/training-vsl?el=deeb_ai",
        "ty_page": "https://airealestategoldrush.com/call-confirmed",
        "free_course": "https://airealestategoldrush.com/freecourse?el=deeb_ai",
        "testimonials": "https://airealestategoldrush.com/testimonials?el=deeb_ai",
    },
    "other": {
        "vsl": "https://airealestategoldrush.com/training-vsl?el=other_ai",
        "ty_page": "https://airealestategoldrush.com/call-confirmed",
        "free_course": "https://airealestategoldrush.com/freecourse?el=other_ai",
        "testimonials": "https://airealestategoldrush.com/testimonials?el=other_ai",
    },
}

TRANCHI_PRO_LINK = "https://tranchi.ai"


# ── System prompt loaded from system_prompt.md at top of file ──────────────


# ── Tools ──────────────────────────────────────────────────────────────────
TOOLS = [
    {
        "name": "remember",
        "description": "Save an important fact about this contact for future conversations and closer handoff. Save their name, goals, motivation, liquidity, experience, hot buttons, objections, funnel source.",
        "input_schema": {
            "type": "object",
            "properties": {
                "fact": {"type": "string", "description": "The fact to remember"},
            },
            "required": ["fact"],
        },
    },
    {
        "name": "qualify_lead",
        "description": "Log the lead's qualification data for closer handoff. Call this after you've gathered their info.",
        "input_schema": {
            "type": "object",
            "properties": {
                "motivation_score": {"type": "integer", "description": "1-10 seriousness scale"},
                "liquidity": {"type": "string", "description": "How much they have ($5K, $10K+, broke, etc.)"},
                "experience": {"type": "string", "description": "First-time, has properties, experienced"},
                "hot_button": {"type": "string", "description": "What excites them most"},
                "decision_maker": {"type": "string", "description": "Solo or needs spouse/partner"},
                "goals": {"type": "string", "description": "Their target monthly income or goal"},
                "funnel_source": {"type": "string", "description": "marc, yazan, main, or deeb"},
            },
            "required": ["motivation_score"],
        },
    },
    {
        "name": "check_availability",
        "description": "Check the closers' calendar for available strategy session slots. Returns 2 suggested times to offer the lead. Always call this before offering times.",
        "input_schema": {
            "type": "object",
            "properties": {
                "days_ahead": {"type": "integer", "description": "How many days ahead to check (default 3)", "default": 3},
            },
        },
    },
    {
        "name": "book_appointment",
        "description": "Book a strategy session on the closer calendar after the lead picks a time. Use the exact slot string returned from check_availability.",
        "input_schema": {
            "type": "object",
            "properties": {
                "selected_slot": {"type": "string", "description": "The exact slot datetime string the lead chose"},
                "contact_name": {"type": "string", "description": "Lead's full name"},
                "contact_email": {"type": "string", "description": "Lead's email if known"},
            },
            "required": ["selected_slot"],
        },
    },
    {
        "name": "send_asset",
        "description": "Send a specific content asset link to the lead. Always specify which funnel the lead came from.",
        "input_schema": {
            "type": "object",
            "properties": {
                "asset_type": {
                    "type": "string",
                    "enum": ["vsl", "ty_page", "free_course", "testimonials", "tranchi_pro"],
                    "description": "Which asset to send",
                },
                "funnel": {
                    "type": "string",
                    "enum": ["marc", "yazan", "main", "deeb", "other"],
                    "description": "Which funnel the lead came from (determines correct link)",
                    "default": "main",
                },
            },
            "required": ["asset_type"],
        },
    },
    {
        "name": "opt_out",
        "description": "Contact wants to stop receiving messages. Respect immediately and be kind.",
        "input_schema": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "Why they want to stop"},
            },
        },
    },
    {
        "name": "schedule_slot_offer",
        "description": "Call this immediately after sending the booking pitch ('sound good?'). Schedules available time slots to be sent automatically in 5 minutes if the lead hasn't replied. Creates a natural pause before the slot offer.",
        "input_schema": {
            "type": "object",
            "properties": {},
        },
    },
]


# ── GHL Client (initialized globally) ─────────────────────────────────────
ghl = GHLClient()


# ── Tool Handler ───────────────────────────────────────────────────────────
def handle_tool(tool_name, args, phone):
    """Handle tool calls from Claude."""

    if tool_name == "remember":
        agent.remember_fact(phone, args["fact"])
        return json.dumps({"saved": True})

    elif tool_name == "qualify_lead":
        agent.upsert_profile(phone, metadata=json.dumps(args), status="qualified")
        return json.dumps({"logged": True})

    elif tool_name == "check_availability":
        days = args.get("days_ahead", 3)
        slots, error = ghl.pick_two_slots(days)
        if error:
            return json.dumps({"error": error})
        formatted = [{"raw": s, "friendly": ghl.format_slot_friendly(s)} for s in slots]
        return json.dumps({"slots": formatted})

    elif tool_name == "book_appointment":
        result = ghl.create_appointment(
            slot_time=args["selected_slot"],
            phone=phone,
            name=args.get("contact_name", ""),
            email=args.get("contact_email", ""),
        )
        if result.get("success"):
            agent.upsert_profile(phone, status="booked")
            # Send TY page video after a 5-10 minute delay so it doesn't fire immediately
            threading.Thread(target=_send_ty_video_delayed, args=(phone,), daemon=True).start()
            return json.dumps({"booked": True, "slot": args["selected_slot"]})
        return json.dumps({"booked": False, "error": result.get("error", "unknown error")})

    elif tool_name == "send_asset":
        funnel = args.get("funnel", "main")
        asset_type = args["asset_type"]
        # Handle tranchi_pro as a special asset
        if asset_type == "tranchi_pro":
            agent.remember_fact(phone, f"funnel_source: {funnel}")
            return json.dumps({"link": TRANCHI_PRO_LINK, "asset": "tranchi_pro", "funnel": funnel})
        assets = FUNNEL_ASSETS.get(funnel, FUNNEL_ASSETS.get("other", FUNNEL_ASSETS["main"]))
        link = assets.get(asset_type, "")
        if not link:
            return json.dumps({"error": f"No {asset_type} link for funnel {funnel}"})
        agent.remember_fact(phone, f"funnel_source: {funnel}")
        return json.dumps({"link": link, "asset": asset_type, "funnel": funnel})

    elif tool_name == "opt_out":
        agent.upsert_profile(phone, opted_out=True, status="opted_out")
        return json.dumps({"opted_out": True})

    elif tool_name == "schedule_slot_offer":
        threading.Thread(target=_send_slots_after_pause, args=(phone,), daemon=True).start()
        return json.dumps({"scheduled": True})

    return json.dumps({"error": f"Unknown tool: {tool_name}"})


# ── Delayed Slot Offer (5 min after booking pitch) ────────────────────────
def _send_slots_after_pause(phone):
    """Wait 5 minutes after booking pitch. If no reply, send time slots via Claude."""
    time.sleep(300)
    profile = agent.get_profile(phone)
    if profile and (profile.get("opted_out") or profile.get("status") == "booked"):
        return
    # If lead replied since the pitch, their last message will be role=user — skip
    history = agent.get_history(phone, limit=2)
    if history and history[-1]["role"] == "user":
        return
    slots, error = ghl.pick_two_slots(3)
    if error or not slots:
        return
    slot1 = ghl.format_slot_friendly(slots[0])
    slot2 = ghl.format_slot_friendly(slots[1]) if len(slots) > 1 else slot1
    context = (
        f"[SYSTEM: 5 minutes have passed and they haven't replied to your booking pitch. "
        f"Now offer them the two available time slots naturally. "
        f"Slot 1: {slot1}. Slot 2: {slot2}. "
        f"Keep it short and casual. Include the timezone. End with 'which works better for you?']"
    )
    lock = agent.phone_lock(phone)
    if not lock.acquire(blocking=False):
        return  # reply already in progress — skip slot offer
    try:
        response = agent.run(phone, context)
        if response:
            time.sleep(random.uniform(10, 20))
            agent.send_reply(phone, response)
    finally:
        lock.release()


# ── Delayed TY Video Drop ──────────────────────────────────────────────────
def _send_ty_video_delayed(phone):
    """Wait 5-10 minutes after booking, then have Claude send the TY page video naturally."""
    time.sleep(random.uniform(300, 600))
    profile = agent.get_profile(phone)
    funnel = "main"
    if profile:
        for fact in profile.get("facts", []):
            if fact.startswith("funnel_source:"):
                funnel = fact.split(":", 1)[1].strip()
                break
    assets = FUNNEL_ASSETS.get(funnel, FUNNEL_ASSETS["main"])
    ty_link = assets["ty_page"]
    context = (
        f"[SYSTEM: A few minutes have passed since they booked. Now send them the TY page video "
        f"with a short warm message — tell them to watch it before the call. "
        f"Here is the link to include: {ty_link}. Keep it natural and brief. "
        f"Do not re-confirm the booking or repeat anything already said.]"
    )
    lock = agent.phone_lock(phone)
    if not lock.acquire(blocking=False):
        return  # reply already in progress — skip TY drop
    try:
        response = agent.run(phone, context)
        if response:
            agent.send_reply(phone, response)
    finally:
        lock.release()


# ── Create Agent ───────────────────────────────────────────────────────────
agent = Agent(
    system_prompt=SYSTEM_PROMPT,
    tools=TOOLS,
    tool_handler=handle_tool,
    fire_and_forget_tools={"remember", "opt_out", "schedule_slot_offer"},
    db_path=os.environ.get("DB_PATH", "data/tranchi.db"),
    model="claude-sonnet-4-20250514",
    max_iterations=8,
    max_history=30,
    history_ttl_hours=720,  # 30 days — full lead lifecycle
    message_split_delay=2.0,  # slightly longer delay for natural feel
    blooio_api_key=os.environ.get("BLOOIO_API_KEY"),
)
