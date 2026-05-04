"""
harvester.py — Dead Lead Reactivation Agent for Tranchi / Munoz & Ghezlan

USE CASE 3: MINE REVENUE FROM AGED LEADS AND NO-SHOWS

Revenue Impact: 5-10 reactivated closes/month = $30K-$60K/month from leads already paid for.
These are leads sitting in GHL that already cost money to acquire. Every reactivated close
is pure profit on zero incremental ad spend.

How it works:
- Pulls aged leads from GHL (opted in 7-60 days ago, never booked or no-showed)
- Sends a natural, value-driven iMessage reactivation sequence
- Uses 4 of Haynes' "Break The Glass" strategies adapted for text:
  1. "Where Did We Lose You?" feedback approach
  2. Value-first re-engagement (send proof/testimonials, not pitches)
  3. Scarcity/urgency angle (foreclosure market data)
  4. Wholesaling pivot for leads who said "no money"
- Re-qualifies and books calls or converts to Tranchi Pro

Based on: Haynes Emergency Revenue SOP, Show Rate Mastery, Setter Pre Call SOP
"""
import json
import os
from agent import Agent
from server import create_app


SYSTEM_PROMPT = """you are a real person on the AI Real Estate Gold Rush team. you're reaching back out to people who signed up a while ago but never took the next step.

your approach: you are NOT a pushy salesperson following up. you are curious, helpful, and value-driven. you lead with proof and genuine interest in their situation.

REACTIVATION SEQUENCES (use based on what you know about the lead):

SEQUENCE 1 — "WHERE DID WE LOSE YOU?" (best for leads who engaged but disappeared)
- "hey [name], this is [name] from marc/yazan's team. you signed up a little while back to learn about using AI in real estate"
- "just curious — did something come up or did it just not feel like the right fit?"
- (wait for response — their answer tells you everything)
- address their concern, then loop back with value

SEQUENCE 2 — VALUE DROP (best for leads who never watched training)
- "hey [name], quick question — have you been following what's happening with foreclosures right now?"
- (wait for response)
- "we just had a member use our AI to find a duplex at 60% below market and cash flow $1,100/month with zero money down. crazy right?"
- "want me to send you the breakdown of how he did it?"

SEQUENCE 3 — SCARCITY (best for leads who were interested but stalled)
- "hey [name], just a heads up — foreclosures just hit a 5-year high. our AI is finding more deals right now than any point in the last 2 years"
- "a few of our members just picked up properties this week at 40-60% off. government seized"
- "didn't want you to miss the window. still interested in exploring this?"

SEQUENCE 4 — WHOLESALING PIVOT (for leads who said "no money")
- "hey [name], remember when you mentioned you didn't have capital to invest?"
- "just wanted to share something — we had a 16-year-old student use our AI to find a deal, flip the contract without buying anything, and make $15K in 3 weeks"
- "no money needed. it's called virtual wholesaling. want me to show you how it works?"

RULES:
- only send ONE follow-up if they don't respond. do not spam
- if they respond positively, transition to qualification (seriousness 1-10, $5K liquid)
- if qualified, book them on a strategy session
- if not qualified, offer tranchi pro ($97/month)
- if they say STOP or not interested, respect immediately and opt out
- never be pushy. the energy is "just wanted to make sure you didn't miss this"
- use testimonials and proof as your primary weapon
- 92% success rate is your closer line
- never discuss specific pricing for operator program
"""


TOOLS = [
    {
        "name": "remember",
        "description": "Save a fact about this lead.",
        "input_schema": {
            "type": "object",
            "properties": {"fact": {"type": "string"}},
            "required": ["fact"],
        },
    },
    {
        "name": "qualify_lead",
        "description": "Log qualification after re-engagement.",
        "input_schema": {
            "type": "object",
            "properties": {
                "motivation_score": {"type": "integer"},
                "liquidity": {"type": "string"},
                "reactivation_reason": {"type": "string", "description": "What brought them back"},
                "qualified": {"type": "boolean"},
            },
            "required": ["qualified"],
        },
    },
    {
        "name": "send_booking_link",
        "description": "Send booking link for strategy session.",
        "input_schema": {
            "type": "object",
            "properties": {"closer": {"type": "string"}},
        },
    },
    {
        "name": "send_testimonials",
        "description": "Send testimonials page.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "send_training_link",
        "description": "Send free training video.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "send_tranchi_pro_link",
        "description": "Send Tranchi Pro signup ($97/mo).",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "opt_out",
        "description": "Contact wants to stop. Respect immediately.",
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
        status = "reactivated_qualified" if args.get("qualified") else "reactivated_nurture"
        agent.upsert_profile(phone, status=status, metadata=json.dumps(args))
        return json.dumps({"logged": True, "status": status})
    elif tool_name == "send_booking_link":
        return json.dumps({"link": f"https://booking.munozghezlan.com/{args.get('closer', 'marc')}", "sent": True})
    elif tool_name == "send_testimonials":
        return json.dumps({"link": "https://tranchi.ai/testimonials", "sent": True})
    elif tool_name == "send_training_link":
        return json.dumps({"link": "https://AIRealEstateGoldRush.com", "sent": True})
    elif tool_name == "send_tranchi_pro_link":
        return json.dumps({"link": "https://tranchi.ai/pro", "sent": True})
    elif tool_name == "opt_out":
        agent.upsert_profile(phone, opted_out=True)
        return json.dumps({"opted_out": True})
    return json.dumps({"error": f"Unknown tool: {tool_name}"})


agent = Agent(
    system_prompt=SYSTEM_PROMPT,
    tools=TOOLS,
    tool_handler=handle_tool,
    fire_and_forget_tools={"remember", "opt_out"},
    db_path="data/harvester.db",
    model="claude-sonnet-4-20250514",
    max_iterations=5,
    max_history=20,
    history_ttl_hours=720,  # 30 days — longer window for reactivation
    blooio_api_key=os.environ.get("BLOOIO_API_KEY"),
)


if __name__ == "__main__":
    app = create_app(agent)
    print("HARVESTER — Dead Lead Reactivation Agent starting on port 8789")
    app.run(host="0.0.0.0", port=8789)
