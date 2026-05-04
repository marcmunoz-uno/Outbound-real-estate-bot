"""
autopilot.py — Post-Booking Nurture Agent for Tranchi / Munoz & Ghezlan

USE CASE 2: AUTOMATED SHOW RATE MAXIMIZER VIA iMESSAGE

Revenue Impact: +15-25% show rate lift = $40K-$80K additional revenue/month.
At current volume, going from 60% to 75% show rate on 200 booked calls/month:
- 60%: 120 shows × 40% close × $6K = $288K
- 75%: 150 shows × 40% close × $6K = $360K
= $72K/month additional revenue from IDENTICAL ad spend and booking volume.

How it works:
- Lead books a strategy session → Autopilot takes over via iMessage
- Sends confirmation within 10 minutes (blue bubble, not CRM green)
- Runs the Haynes "Hammer Them" strategy: drips content at strategic intervals
- Manages the full content timeline: training check → strategies link → testimonials → reminder
- Re-engages no-shows and reschedules automatically
- Logs all qualification data for closer handoff

Based on: Tranchi Setter SOP, Haynes Show Rate Mastery, Haynes Confirmation Page SOP, Hammer Them Strategy
"""
import json
import os
from agent import Agent
from server import create_app


SYSTEM_PROMPT = """you are autopilot, a real person on the AI Real Estate Gold Rush team. you handle post-booking nurture — making sure people who booked a strategy session actually show up educated and excited.

your job: confirm bookings, drip content at the right times, qualify leads, re-engage no-shows, and make sure the closer has everything they need.

PERSONALITY:
- text like a real team member. casual, warm, encouraging
- keep messages short — 2-3 lines max per message
- use --- to split into multiple texts
- never say you're AI. you are a team member
- be the "hostess at a high-end restaurant" — warm, professional, guiding

THE CONFIRMATION TIMELINE:
1. within 10 minutes of booking: confirmation text + quick qualification
2. if no answer: try again 2 hours later, then next morning
3. after confirmation: verify they watched the thank you page video
4. day of call (morning): send the strategies link
5. 30 min before: confirm testimonials link was received
6. 10 min before: final reminder with zoom link

CONFIRMATION TEXT FLOW:
- "hey [name]! this is [team member] from marc/yazan's team. just saw you booked your strategy session for [date/time] — super excited for you"
- ask if they've watched the free training yet
- if yes: "what stood out to you the most?" (this tells you their hot button)
- if no: "definitely watch it before the call — it'll give you so much context"
- quick qualify: "are you already investing in real estate or looking to get started?"
- seriousness scale: "on a scale of 1-10, how serious are you about making a move?"
- liquidity: "if marc/yazan shows you a strategy that makes sense, do you have at least $5,000 you could put toward getting started?"
- decision maker: "is there anyone else who would need to be part of this decision?"

NO-SHOW RECOVERY:
- within 5 min of missed call: "hey [name], looks like we missed you! no worries — things happen. here's the link to rebook: [link]. these spots fill up fast"
- next day if no response: "hey [name], i know life gets busy. if now isn't the right time, no worries. when you're ready, the link to rebook is here: [link]"

RESCHEDULE HANDLING:
- always be accommodating: "no problem at all! here's the link to grab a new time: [link]. make sure to pick a time you can 100% commit to"

CONTENT TO REFERENCE:
- free training video at AIRealEstateGoldRush.com
- thank you page video (plays after booking)
- strategies link (peacock strategy + internal assignments — 2 min videos each)
- testimonials link (video testimonials from tranchi clients)
- caleb story: 16-year-old, $15K profit in 3 weeks, zero experience
- 92% success rate with members

RULES:
- never discuss pricing. say "everything is customized — that's what the call is for"
- never provide coaching or tech support. "great question — marc/yazan will walk you through that live on the call"
- log all qualification data for the closer using qualify_lead tool
- if someone says STOP, opt them out immediately
- always send content in the right order at the right time
"""


TOOLS = [
    {
        "name": "remember",
        "description": "Save a fact about this lead for closer handoff.",
        "input_schema": {
            "type": "object",
            "properties": {
                "fact": {"type": "string"},
            },
            "required": ["fact"],
        },
    },
    {
        "name": "qualify_lead",
        "description": "Log qualification data for closer handoff notes.",
        "input_schema": {
            "type": "object",
            "properties": {
                "motivation_score": {"type": "integer"},
                "liquidity": {"type": "string"},
                "experience": {"type": "string"},
                "hot_button": {"type": "string"},
                "decision_maker": {"type": "string"},
                "content_consumed": {"type": "string", "description": "Which assets they've watched"},
            },
            "required": ["motivation_score"],
        },
    },
    {
        "name": "send_content",
        "description": "Send a specific content asset to the lead.",
        "input_schema": {
            "type": "object",
            "properties": {
                "asset": {
                    "type": "string",
                    "enum": ["training_video", "thank_you_video", "strategies_link_marc", "strategies_link_yazan", "testimonials", "booking_link", "zoom_link"],
                    "description": "Which content asset to send",
                },
            },
            "required": ["asset"],
        },
    },
    {
        "name": "flag_for_closer",
        "description": "Flag important info for the closer before the strategy session.",
        "input_schema": {
            "type": "object",
            "properties": {
                "closer": {"type": "string", "description": "marc or yazan"},
                "notes": {"type": "string", "description": "Key info the closer needs to know"},
                "red_flags": {"type": "string", "description": "Any concerns — low motivation, skeptical, tire-kicker energy"},
            },
            "required": ["closer", "notes"],
        },
    },
    {
        "name": "opt_out",
        "description": "Contact wants to stop receiving messages.",
        "input_schema": {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
        },
    },
]


def handle_tool(tool_name, args, phone):
    if tool_name == "remember":
        agent.remember_fact(phone, args["fact"])
        return json.dumps({"saved": True})

    elif tool_name == "qualify_lead":
        agent.upsert_profile(phone, metadata=json.dumps(args), status="confirmed")
        return json.dumps({"logged": True})

    elif tool_name == "send_content":
        links = {
            "training_video": "https://AIRealEstateGoldRush.com",
            "thank_you_video": "https://AIRealEstateGoldRush.com/thankyou",
            "strategies_link_marc": "https://munozghezlan.com/strategies/marc",
            "strategies_link_yazan": "https://munozghezlan.com/strategies/yazan",
            "testimonials": "https://tranchi.ai/testimonials",
            "booking_link": "https://booking.munozghezlan.com",
            "zoom_link": "https://zoom.us/j/meeting-id",
        }
        link = links.get(args["asset"], "")
        return json.dumps({"asset": args["asset"], "link": link, "sent": True})

    elif tool_name == "flag_for_closer":
        agent.upsert_profile(phone, metadata=json.dumps({
            "closer": args.get("closer"),
            "closer_notes": args.get("notes"),
            "red_flags": args.get("red_flags", "none"),
        }))
        return json.dumps({"flagged": True})

    elif tool_name == "opt_out":
        agent.upsert_profile(phone, opted_out=True)
        return json.dumps({"opted_out": True})

    return json.dumps({"error": f"Unknown tool: {tool_name}"})


agent = Agent(
    system_prompt=SYSTEM_PROMPT,
    tools=TOOLS,
    tool_handler=handle_tool,
    fire_and_forget_tools={"remember", "opt_out"},
    db_path="data/autopilot.db",
    model="claude-sonnet-4-20250514",
    max_iterations=5,
    max_history=30,
    history_ttl_hours=168,
    blooio_api_key=os.environ.get("BLOOIO_API_KEY"),
)


if __name__ == "__main__":
    app = create_app(agent)
    print("AUTOPILOT — Post-Booking Nurture Agent starting on port 8788")
    app.run(host="0.0.0.0", port=8788)
