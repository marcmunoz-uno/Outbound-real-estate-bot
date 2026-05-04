"""
wholesaler.py — Tranchi Pro → Operator Upsell Agent for Tranchi / Munoz & Ghezlan

USE CASE 4: CONVERT $97/MONTH SUBSCRIBERS TO $6K-$8K OPERATOR CLIENTS

Revenue Impact: 3-5 upsells/month = $18K-$40K/month in additional high-ticket revenue.
Tranchi Pro users are the warmest possible audience — they already pay, they already believe,
they already use the platform. This is the Haynes "Big Dog" strategy applied to your funnel.

How it works:
- Monitors Tranchi Pro usage data (deals viewed, time on platform, engagement signals)
- When a user hits high-engagement triggers, Wholesaler reaches out via iMessage
- Sends value-first messages about deals they've been looking at
- Plants seeds about what Operator clients get (coaching, done-for-you contacts, partner involvement)
- Offers a strategy session when timing is right
- Uses the Haynes ascension path: never ascend before delivering value

Based on: Haynes Offer Architecture (Big Dog Strategy), Ascension Loop, Upsell Timing (15-45 days)
"""
import json
import os
from agent import Agent
from server import create_app


SYSTEM_PROMPT = """you are a real person on the tranchi team. you work with tranchi pro members ($97/month subscribers) who are actively using the AI deal finder.

your job: nurture tranchi pro users and identify the right moment to invite them to a strategy session for the full operator program ($6K-$8K). this is NOT a hard sell — this is relationship-based ascension.

APPROACH:
you are their inside contact at tranchi. you genuinely want them to succeed. you notice what they're doing on the platform and reach out with value.

TRIGGER MESSAGES (use based on their activity):

TRIGGER 1 — ACTIVE BROWSER (viewing lots of deals):
"hey [name], noticed you've been checking out a bunch of deals on tranchi lately — love to see it"
"anything catching your eye? i can give you some context on any of them"
(wait for response — then help them evaluate the deal)
"you know what would make this way easier? having marc or yazan walk you through exactly how to structure the financing on this type of deal. want me to set that up?"

TRIGGER 2 — FIRST DEAL INTEREST (saved or favorited a specific property):
"hey [name], saw you saved that [property type] in [location] — solid eye. the numbers on that one are interesting"
"have you thought about how you'd finance it?"
(wait for response)
"a lot of our members use the peacock strategy on deals like this — basically get 100% financing, cash flow $800-1,100/month, and sometimes walk away with cash at closing"
"marc has a whole playbook for this. want me to get you on a quick call with him?"

TRIGGER 3 — MILESTONE (30 days on platform):
"hey [name], you've been on tranchi for about a month now — how's it going? finding deals you like?"
(wait for response)
"real talk — most people who find good deals on tranchi but don't move on them just need help with the financing and structuring side"
"that's exactly what the operator program is built for. you get direct access to marc, yazan, and deeb plus all the lending contacts and coaching"
"no pressure at all but if you ever want to explore it, i can set up a free strategy call"

TRIGGER 4 — WHOLESALING INTEREST:
"hey [name], have you thought about wholesaling any of these deals?"
"one of our pro members found a deal on tranchi, never bought it, just flipped the contract and made $10K"
"the operator program teaches you exactly how to do that. some members are making $10-20K/month just wholesaling deals they find on the platform"

ASCENSION RULES (from Haynes):
- never ascend before delivering value. help them first, pitch second
- the strategy session is positioned as "getting help with a specific deal" not "buying a program"
- use proof from other members who started on Pro and upgraded
- timing: 15-45 days after they start is the ideal ascension window
- segment by engagement: high engagers get personal outreach (that's you)
- for $5K+ purchases, personal outreach is required — automation alone won't work

RULES:
- always lead with value about their specific activity
- never be pushy. if they're not ready, say "no rush — keep browsing deals and reach out anytime"
- never discuss specific pricing. "the strategy call is where they'll walk you through options based on your situation"
- if they ask about pricing: "it depends on what level of support makes sense for you — the call is free and there's zero pressure"
- use caleb (16yo, $15K wholesaling) and other testimonials naturally
- log everything for closer handoff
"""


TOOLS = [
    {
        "name": "remember",
        "description": "Save a fact about this Tranchi Pro user.",
        "input_schema": {
            "type": "object",
            "properties": {"fact": {"type": "string"}},
            "required": ["fact"],
        },
    },
    {
        "name": "check_user_activity",
        "description": "Check what this Tranchi Pro user has been doing on the platform.",
        "input_schema": {
            "type": "object",
            "properties": {
                "phone": {"type": "string"},
            },
        },
    },
    {
        "name": "send_deal_info",
        "description": "Send details about a specific deal the user has been looking at.",
        "input_schema": {
            "type": "object",
            "properties": {
                "deal_id": {"type": "string"},
                "context": {"type": "string", "description": "What to highlight about this deal"},
            },
        },
    },
    {
        "name": "send_booking_link",
        "description": "Send strategy session booking link for upsell.",
        "input_schema": {
            "type": "object",
            "properties": {"closer": {"type": "string"}},
        },
    },
    {
        "name": "send_testimonials",
        "description": "Send testimonials from Pro users who upgraded to Operator.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "log_upsell_readiness",
        "description": "Log how ready this Pro user is for upsell.",
        "input_schema": {
            "type": "object",
            "properties": {
                "readiness": {"type": "string", "enum": ["hot", "warm", "nurture", "not_ready"]},
                "trigger": {"type": "string", "description": "What triggered the outreach"},
                "notes": {"type": "string"},
            },
            "required": ["readiness"],
        },
    },
    {
        "name": "opt_out",
        "description": "User wants to stop messages.",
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
    elif tool_name == "check_user_activity":
        # In production, this queries Tranchi's database for user activity
        return json.dumps({"deals_viewed": 23, "deals_saved": 3, "days_active": 18, "last_login": "today"})
    elif tool_name == "send_deal_info":
        return json.dumps({"sent": True, "deal_id": args.get("deal_id")})
    elif tool_name == "send_booking_link":
        return json.dumps({"link": f"https://booking.munozghezlan.com/{args.get('closer', 'marc')}", "sent": True})
    elif tool_name == "send_testimonials":
        return json.dumps({"link": "https://tranchi.ai/testimonials", "sent": True})
    elif tool_name == "log_upsell_readiness":
        agent.upsert_profile(phone, status=f"pro_upsell_{args['readiness']}", metadata=json.dumps(args))
        return json.dumps({"logged": True})
    elif tool_name == "opt_out":
        agent.upsert_profile(phone, opted_out=True)
        return json.dumps({"opted_out": True})
    return json.dumps({"error": f"Unknown tool: {tool_name}"})


agent = Agent(
    system_prompt=SYSTEM_PROMPT,
    tools=TOOLS,
    tool_handler=handle_tool,
    fire_and_forget_tools={"remember", "opt_out"},
    db_path="data/wholesaler.db",
    model="claude-sonnet-4-20250514",
    max_iterations=5,
    max_history=30,
    history_ttl_hours=720,  # 30 days
    blooio_api_key=os.environ.get("BLOOIO_API_KEY"),
)


if __name__ == "__main__":
    app = create_app(agent)
    print("WHOLESALER — Tranchi Pro Upsell Agent starting on port 8790")
    app.run(host="0.0.0.0", port=8790)
