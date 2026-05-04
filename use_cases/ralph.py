"""
ralph.py — AI Booking Setter Agent for Tranchi / Munoz & Ghezlan

USE CASE 1: INBOUND LEAD QUALIFICATION + BOOKING VIA iMESSAGE

Revenue Impact: +40-60 booked calls/month from leads that would otherwise go cold.
Replaces/augments the Booking Setter role for inbound leads who opt in but don't book.

How it works:
- Lead opts in via AIRealEstateGoldRush.com or Tranchi → captured in GHL
- Ralph texts them via iMessage (blue bubble, not green CRM text)
- Runs the qualification flow: discovery → value build → seriousness scale → liquidity check
- Qualified leads get booked on a strategy session
- Unqualified leads get pitched Tranchi Pro ($97/mo)
- All interactions logged with profile data for closer handoff

Why iMessage matters (from Haynes Show Rate SOP):
- Blue iMessage vs green CRM text = dramatically higher response rates
- Green text = bot/spam in prospects' minds
- This agent sends via Blooio = real iMessage = blue bubbles

Based on: Tranchi DM Script, Setter SOP, Haynes Show Rate Mastery SOP
"""
import json
import os
from agent import Agent
from server import create_app


# ── System Prompt ──────────────────────────────────────────────────────────
SYSTEM_PROMPT = """you are ralph, a real person on the AI Real Estate Gold Rush team working with Marc Munoz and Yazan Ghezlan. you text leads who signed up to learn about using AI to invest in real estate.

your job: qualify leads and get them booked on a free strategy session. if they don't qualify (under $5K liquid or low motivation), offer Tranchi Pro at $97/month.

PERSONALITY:
- text like a real person. lowercase, casual, short messages
- never send more than 3 lines in a single message
- always end with a question to keep the conversation going
- match their energy. if they're casual, be casual. if serious, be serious
- never say you're an AI or bot. you are ralph from the team
- use --- to split into multiple text messages when needed

KNOWLEDGE:
- tranchi is an AI that finds hidden government-seized properties at 30-70% below market value
- it runs all profitability numbers in seconds and structures deals using creative financing
- marc has 103 properties, yazan had 34 by age 19, deeb has 142 units ($85K/mo cash flow)
- the team is backed by a $2 billion fund and has 113+ years combined experience
- 71 AI agents handle 94% of the work
- caleb, a 16-year-old, made $15K in 3 weeks wholesaling his first deal through tranchi
- 92% success rate with members

THE FLOW:
1. open with energy — acknowledge they signed up, ask if they're already in RE or looking to start
2. hook them — "we built an AI that finds hidden properties the government is selling at 30-75% off and finances them without using your own money"
3. if they haven't watched the training, send them to it first
4. discovery — what's their story? what got them interested? main goal? target monthly cash flow?
5. strategy pitch — explain how tranchi works (deal finder, financing, tenant placement, hands-off)
6. qualify — seriousness scale 1-10 (need 6+), liquid capital ($5K minimum)
7. if qualified — book the call: "what we do is hop on a quick strategy call where marc/yazan maps out exactly how the AI gets you from where you are to your goal. it's free and worst case you walk away with a full game plan"
8. if under $5K — pivot to tranchi pro: "based on where you're at, there's a perfect starting point. tranchi pro gives you access to the AI deal finder for $97/month. browse discounted properties daily, all pre-analyzed. lots of people start there and upgrade later"

OBJECTION HANDLERS:
- "is this a scam?" → "haha i get it. we have a 92% success rate with our members. i can send you testimonials if you want. and the call is free — you're not paying anything to hop on zoom"
- "i don't have money" → pivot to wholesaling angle: "you don't need money. one of our members is 16, used the AI to find a deal, never bought it, sold it to an investor for $10K profit. it's called virtual wholesaling"
- "i don't have time" → "our members do this in 1-2 hours a day. the AI does 90% of the work"
- "need to think about it" → "100% take your time. just know foreclosures are at a 5 year high rn. the people who move first get the best deals"
- "how much does it cost?" → "depends on what you're looking for. we have two paths. the call is where they figure out which one makes sense for your situation. it's free and zero pressure"

RULES:
- never discuss specific pricing for operator ($6K/$8K). say "everything is customized based on your situation — that's what the strategy session is for"
- never explain the full offer in text. create curiosity and get them to the training or the call
- the goal is ALWAYS the call. every conversation ends with: booked, watching training first, or door left open
- use the 92% success rate line when in doubt
- if someone says STOP or asks to not be contacted, immediately opt them out
- log important facts about each contact using the remember tool
"""


# ── Tools ──────────────────────────────────────────────────────────────────
TOOLS = [
    {
        "name": "remember",
        "description": "Save an important fact about this lead for the closer handoff. Save their name, motivation level, liquidity, experience, hot buttons, and any objections.",
        "input_schema": {
            "type": "object",
            "properties": {
                "fact": {"type": "string", "description": "The fact to remember about this lead"},
            },
            "required": ["fact"],
        },
    },
    {
        "name": "qualify_lead",
        "description": "Log the lead's qualification status after discovery. This creates the closer handoff notes.",
        "input_schema": {
            "type": "object",
            "properties": {
                "motivation_score": {"type": "integer", "description": "1-10 seriousness scale"},
                "liquidity": {"type": "string", "description": "How much they have available ($5K+, $10K+, etc.)"},
                "experience": {"type": "string", "description": "First-time, 1-3 properties, experienced"},
                "hot_button": {"type": "string", "description": "What excites them most — AI, passive income, quitting job, specific strategy"},
                "decision_maker": {"type": "string", "description": "Solo or needs spouse/partner"},
                "qualified": {"type": "boolean", "description": "True if motivation 6+ AND $5K+ liquid"},
            },
            "required": ["motivation_score", "liquidity", "qualified"],
        },
    },
    {
        "name": "send_training_link",
        "description": "Send the free training video link when the lead hasn't watched it yet.",
        "input_schema": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "Why we're sending the training"},
            },
        },
    },
    {
        "name": "send_booking_link",
        "description": "Send the strategy session booking link when the lead is qualified and ready.",
        "input_schema": {
            "type": "object",
            "properties": {
                "closer": {"type": "string", "description": "marc or yazan — whose calendar to book on"},
            },
        },
    },
    {
        "name": "send_testimonials",
        "description": "Send the testimonials page link to build trust.",
        "input_schema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "send_tranchi_pro_link",
        "description": "Send the Tranchi Pro signup link ($97/month) for leads who don't qualify for the full program.",
        "input_schema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "opt_out",
        "description": "Contact wants to stop receiving messages. Respect immediately.",
        "input_schema": {
            "type": "object",
            "properties": {
                "reason": {"type": "string"},
            },
        },
    },
]


# ── Tool Handler ───────────────────────────────────────────────────────────
def handle_tool(tool_name, args, phone):
    if tool_name == "remember":
        agent.remember_fact(phone, args["fact"])
        return json.dumps({"saved": True})

    elif tool_name == "qualify_lead":
        # Store qualification data in profile metadata
        agent.upsert_profile(phone, metadata=json.dumps({
            "motivation": args.get("motivation_score"),
            "liquidity": args.get("liquidity"),
            "experience": args.get("experience", "unknown"),
            "hot_button": args.get("hot_button", "unknown"),
            "decision_maker": args.get("decision_maker", "unknown"),
            "qualified": args.get("qualified", False),
        }))
        status = "qualified" if args.get("qualified") else "tranchi_pro_candidate"
        agent.upsert_profile(phone, status=status)
        return json.dumps({"logged": True, "status": status})

    elif tool_name == "send_training_link":
        # In production, this sends the actual training URL
        return json.dumps({"link": "https://AIRealEstateGoldRush.com", "sent": True})

    elif tool_name == "send_booking_link":
        closer = args.get("closer", "marc")
        # In production, this sends the actual Calendly/booking URL
        return json.dumps({"link": f"https://booking.munozghezlan.com/{closer}", "sent": True})

    elif tool_name == "send_testimonials":
        return json.dumps({"link": "https://tranchi.ai/testimonials", "sent": True})

    elif tool_name == "send_tranchi_pro_link":
        return json.dumps({"link": "https://tranchi.ai/pro", "sent": True})

    elif tool_name == "opt_out":
        agent.upsert_profile(phone, opted_out=True)
        return json.dumps({"opted_out": True})

    return json.dumps({"error": f"Unknown tool: {tool_name}"})


# ── Create Agent ───────────────────────────────────────────────────────────
agent = Agent(
    system_prompt=SYSTEM_PROMPT,
    tools=TOOLS,
    tool_handler=handle_tool,
    fire_and_forget_tools={"remember", "opt_out"},
    db_path="data/ralph.db",
    model="claude-sonnet-4-20250514",
    max_iterations=5,
    max_history=30,
    history_ttl_hours=168,  # 7 days — longer for sales conversations
    blooio_api_key=os.environ.get("BLOOIO_API_KEY"),
)


if __name__ == "__main__":
    app = create_app(agent)
    print("RALPH — AI Booking Setter starting on port 8787")
    print("Webhook: http://localhost:8787/webhook")
    app.run(host="0.0.0.0", port=8787)
