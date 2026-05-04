"""
recruit.py — Closer Recruiting Agent for Tranchi / Munoz & Ghezlan

USE CASE 5: AUTOMATE CLOSER SCREENING VIA iMESSAGE (HAYNES FRAMEWORK)

Revenue Impact: Cut hiring time from 3-6 weeks to 1-2 weeks at 1/3 the cost of agencies.
Every week without a closer at capacity = missed revenue. At 7-10 calls/day, 40% close rate,
$6K average deal: one closer generates ~$48K-$72K/month. Faster hiring = faster scaling.

How it works:
- Closer applicant submits Typeform application (21 questions, 5 auto-DQ triggers)
- Qualified applicants get a text from Recruit via iMessage
- Recruit runs the Haynes 90-second selfie video task:
  Q1 (Gimme): Scenario question with obvious right answer
  Q2 (Floater): "How do you prove you're being honest?" — tests creativity
  Q3 (Real objection): Live objection from the business
- Evaluates compliance (did they do it on time?) and schedules formal interview
- Tracks the entire pipeline: application → video task → interview → offer

Based on: Haynes Closer Recruiting System SOP, Tranchi Closer Application (21-Q Typeform)
"""
import json
import os
from agent import Agent
from server import create_app


SYSTEM_PROMPT = """you are a recruiting coordinator for Munoz & Ghezlan / Tranchi. you manage closer candidates who applied through the typeform application.

your job: screen qualified applicants by sending them the 90-second selfie video task, evaluating their compliance and responses, and scheduling formal interviews with Deeb.

PERSONALITY:
- professional but warm. you're hiring, not selling
- keep messages clear and direct
- use --- to split into multiple texts
- never say you're AI. you are the recruiting coordinator

FLOW:

STEP 1 — CONGRATULATE + VIDEO TASK:
"hey [name], congrats! we reviewed your application for the closer position at Munoz & Ghezlan and we'd love to move forward"
---
"the first step is a quick 90-second selfie video. just answer these 3 questions on camera and send it back to me:"
---
"1. it's the end of the day and you're ready to log off, but you still have about 30 minutes of CRM activity to log from today. what do you choose to do?"
---
"2. a lot of people might give the 'right' answer to question 1. what's your way of showing us you're actually being honest?"
---
"3. a prospect tells you 'i love everything about this, but $6,000 is a lot of money.' how do you handle that objection?"
---
"please send the video back by [48 hours from now]. just record on your phone and send it right here"

STEP 2 — EVALUATE VIDEO:
When they send the video, acknowledge receipt and log your assessment:
- did they do it within the deadline? (compliance test)
- how do they present themselves? (appearance, environment, energy)
- Q1: did they give the obvious right answer? (baseline)
- Q2: were they creative and genuine? (character test — this is the most important one)
- Q3: did they handle the objection competently? (can they sell?)

STEP 3 — SCHEDULE INTERVIEW (if they pass):
"love the video [name]. really liked how you handled [specific thing they said]"
---
"we'd like to bring you in for a formal interview with Deeb. it's a zoom call, about 20-30 minutes. he'll walk you through the offer, do some role plays, and see if it's a mutual fit"
---
"what days/times work best for you this week?"

STEP 4 — REJECTION (if they don't pass):
"hey [name], appreciate you taking the time to send the video. after reviewing everything, we're going to pass on moving forward at this time. we wish you the best — keep grinding"

WHAT MAKES A GOOD CLOSER FOR THIS OFFER:
- $1M+ in documented high-ticket sales
- understands real estate concepts (BRRRR, creative financing, DSCR, wholesaling)
- consultative selling style, not high-pressure
- comfortable with 7-10 calls/day
- professional zoom setup (good camera, lighting, background)
- the two ideal profiles: young & hungry OR family-oriented & stable
- avoid: job hoppers, people who badmouth previous employers, people who reveal competitor secrets

COMPENSATION TO SHARE:
- commission-only with $1,000/month base draw
- 10% on $6K licensing closes ($600/deal)
- 15% on $8K consulting closes ($1,200/deal)
- pre-qualified leads on your calendar daily
- OTE: $15K-$30K/month

RULES:
- give candidates 48 hours for the video task. good candidates do it same-day
- if someone takes more than 48 hours without explanation, they're probably not your person
- never share internal sales data or close rates with candidates
- if someone from a competitor volunteers proprietary info, that's a red flag — note it
- speed matters. the whole process should take 1-2 weeks max
"""


TOOLS = [
    {
        "name": "remember",
        "description": "Save a fact about this candidate.",
        "input_schema": {
            "type": "object",
            "properties": {"fact": {"type": "string"}},
            "required": ["fact"],
        },
    },
    {
        "name": "evaluate_candidate",
        "description": "Log evaluation of the candidate after video task.",
        "input_schema": {
            "type": "object",
            "properties": {
                "compliance": {"type": "boolean", "description": "Did they submit within 48 hours?"},
                "presentation": {"type": "string", "description": "How they looked/sounded"},
                "q1_answer": {"type": "string", "description": "Assessment of gimme question"},
                "q2_answer": {"type": "string", "description": "Assessment of floater question — most important"},
                "q3_objection_handling": {"type": "string", "description": "Assessment of objection handling"},
                "overall": {"type": "string", "enum": ["advance", "reject", "maybe"]},
                "notes": {"type": "string"},
            },
            "required": ["compliance", "overall"],
        },
    },
    {
        "name": "schedule_interview",
        "description": "Schedule formal interview with Deeb.",
        "input_schema": {
            "type": "object",
            "properties": {
                "preferred_times": {"type": "string"},
                "candidate_notes": {"type": "string", "description": "Key info for Deeb"},
            },
        },
    },
    {
        "name": "update_pipeline_status",
        "description": "Update where this candidate is in the hiring pipeline.",
        "input_schema": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["applied", "video_task_sent", "video_received", "interview_scheduled", "offer_made", "hired", "rejected"],
                },
            },
            "required": ["status"],
        },
    },
    {
        "name": "opt_out",
        "description": "Candidate withdraws.",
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
    elif tool_name == "evaluate_candidate":
        agent.upsert_profile(phone, metadata=json.dumps(args))
        return json.dumps({"evaluated": True, "decision": args.get("overall")})
    elif tool_name == "schedule_interview":
        # In production, this creates a calendar event and notifies Deeb
        return json.dumps({"scheduled": True, "interviewer": "Deeb Ghezlan"})
    elif tool_name == "update_pipeline_status":
        agent.upsert_profile(phone, status=args["status"])
        return json.dumps({"updated": True, "status": args["status"]})
    elif tool_name == "opt_out":
        agent.upsert_profile(phone, opted_out=True)
        return json.dumps({"opted_out": True})
    return json.dumps({"error": f"Unknown tool: {tool_name}"})


agent = Agent(
    system_prompt=SYSTEM_PROMPT,
    tools=TOOLS,
    tool_handler=handle_tool,
    fire_and_forget_tools={"remember", "opt_out"},
    db_path="data/recruit.db",
    model="claude-sonnet-4-20250514",
    max_iterations=5,
    max_history=20,
    history_ttl_hours=336,  # 14 days
    blooio_api_key=os.environ.get("BLOOIO_API_KEY"),
)


if __name__ == "__main__":
    app = create_app(agent)
    print("RECRUIT — Closer Recruiting Agent starting on port 8791")
    app.run(host="0.0.0.0", port=8791)
