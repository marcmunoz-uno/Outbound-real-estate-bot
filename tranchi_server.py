"""
tranchi_server.py — Webhook server for Tranchi AI Setter.

Receives webhooks from:
1. Blooio — inbound iMessages from leads
2. GHL — form submissions, appointment bookings, tag additions, no-shows/cancellations

Each GHL webhook injects a context message telling the agent which mode to operate in,
then the agent handles the conversation naturally from there.

Usage:
    python tranchi_server.py                    # Start on port 8787
    python tranchi_server.py --port 9000        # Custom port
    python tranchi_server.py --register-webhook URL  # Register Blooio webhook
"""
import threading
import json
import argparse
import os
import hmac
import hashlib as _hashlib
import functools
import random
import time
from datetime import datetime, timezone, timedelta

from flask import Flask, request, jsonify

from tranchi_agent import agent, ghl
from blooio import BlooioClient

# ── Webhook Secrets ────────────────────────────────────────────────────────
GHL_WEBHOOK_SECRET = os.environ.get("GHL_WEBHOOK_SECRET", "")
BLOOIO_SIGNING_SECRET = os.environ.get("BLOOIO_SIGNING_SECRET", "")

# ── Follow-up Schedules (hours after initial contact) ─────────────────────
# Mode 1: 15 follow-ups across 7 days per the call-setting sequence
MODE1_DELAYS = [2, 4, 7, 10, 18, 24, 28, 32, 44, 48, 52, 68, 72, 116, 140]
# Mode 4: 3 follow-ups across 7-10 days per the dead-lead recovery sequence
MODE4_DELAYS = [24, 96, 168]

# ── Inbound Debounce (batches rapid back-to-back messages) ────────────────
# When a lead sends 2 bubbles quickly, Blooio fires 2 webhooks. Without a
# debounce we'd send 2 independent replies. Instead, we buffer for 4s and
# process everything in one Claude turn.
DEBOUNCE_SECONDS = 8
_debounce_lock = threading.Lock()
_debounce_timers: dict = {}   # phone -> threading.Timer
_debounce_buffer: dict = {}   # phone -> list[str]

# Valid send windows: (start, end) as decimal hours in Eastern Time
# Morning 8-10am, Midday 11:30am-1pm, Afternoon 3-5pm, Evening 6:30-8:30pm
SEND_WINDOWS = [(8.0, 10.0), (11.5, 13.0), (15.0, 17.0), (18.5, 20.5)]


def _eastern_hour():
    """Current hour (decimal) in US Eastern time. Uses EDT (UTC-4) as default."""
    now_et = datetime.now(timezone.utc) + timedelta(hours=-4)
    return now_et.hour + now_et.minute / 60.0


def _in_send_window():
    h = _eastern_hour()
    return any(start <= h < end for start, end in SEND_WINDOWS)


def _next_window_str():
    h = _eastern_hour()
    for start, end in SEND_WINDOWS:
        if h < start:
            hour = int(start)
            mins = int((start % 1) * 60)
            return f"{hour}:{mins:02d} {'AM' if hour < 12 else 'PM'} ET"
    return "8:00 AM ET (tomorrow)"


def require_ghl_auth(f):
    """Decorator: reject GHL webhook requests without valid API key."""
    @functools.wraps(f)
    def decorated(*args, **kwargs):
        if not GHL_WEBHOOK_SECRET:
            return f(*args, **kwargs)  # No secret configured = skip auth (dev mode)
        # Check header
        provided = request.headers.get("X-Webhook-Secret", "")
        if not provided:
            provided = request.args.get("key", "")
        if not hmac.compare_digest(provided, GHL_WEBHOOK_SECRET):
            return jsonify({"error": "Unauthorized"}), 401
        return f(*args, **kwargs)
    return decorated


def verify_blooio_signature():
    """Verify Blooio webhook HMAC signature. Returns True if valid or no secret configured."""
    if not BLOOIO_SIGNING_SECRET:
        return True
    sig = request.headers.get("X-Blooio-Signature", "")
    if not sig:
        return False
    body = request.get_data()
    expected = hmac.new(BLOOIO_SIGNING_SECRET.encode(), body, _hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


CHAT_HTML = """<!DOCTYPE html>
<html>
<head>
  <title>Tranchi Test Chat</title>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
      background: #000;
      color: #fff;
      height: 100vh;
      display: flex;
      flex-direction: column;
    }
    .header {
      background: #1c1c1e;
      padding: 12px 16px;
      border-bottom: 1px solid #2c2c2e;
      display: flex;
      align-items: center;
      gap: 10px;
    }
    .header .avatar {
      width: 36px; height: 36px; border-radius: 50%;
      background: #0a84ff;
      display: flex; align-items: center; justify-content: center;
      font-size: 18px; flex-shrink: 0;
    }
    .header .info { flex: 1; }
    .header .info .name { font-weight: 600; font-size: 15px; }
    .header .info .sub { font-size: 12px; color: #8e8e93; }
    .header input {
      background: #2c2c2e; border: none; border-radius: 8px;
      color: #fff; padding: 7px 11px; font-size: 13px; width: 130px;
    }
    .header input::placeholder { color: #636366; }
    .modes {
      background: #1c1c1e;
      padding: 8px 12px;
      display: flex;
      gap: 7px;
      border-bottom: 1px solid #2c2c2e;
      overflow-x: auto;
    }
    .modes::-webkit-scrollbar { display: none; }
    .mode-btn {
      background: #2c2c2e; border: none; border-radius: 14px;
      color: #fff; padding: 6px 13px; font-size: 12px;
      cursor: pointer; white-space: nowrap; transition: opacity .15s;
    }
    .mode-btn:hover { opacity: .8; }
    .mode-btn.primary { background: #0a84ff; }
    .mode-btn.danger { background: #3a3a3c; color: #ff453a; }
    .chat {
      flex: 1; overflow-y: auto; padding: 16px 12px;
      display: flex; flex-direction: column; gap: 6px;
    }
    .chat::-webkit-scrollbar { width: 4px; }
    .chat::-webkit-scrollbar-thumb { background: #3a3a3c; border-radius: 4px; }
    .label {
      text-align: center; color: #636366; font-size: 12px;
      padding: 6px 0; user-select: none;
    }
    .row { display: flex; }
    .row.user { justify-content: flex-end; }
    .row.bot  { justify-content: flex-start; }
    .bubble {
      max-width: 72%; padding: 9px 13px;
      border-radius: 18px; font-size: 15px; line-height: 1.45;
      word-wrap: break-word; white-space: pre-wrap;
    }
    .bubble.user { background: #0a84ff; border-bottom-right-radius: 4px; }
    .bubble.bot  { background: #2c2c2e; border-bottom-left-radius: 4px; }
    .typing-row { display: flex; }
    .typing {
      display: flex; align-items: center; gap: 4px;
      padding: 11px 14px; background: #2c2c2e;
      border-radius: 18px; border-bottom-left-radius: 4px;
    }
    .typing span {
      width: 7px; height: 7px; background: #8e8e93;
      border-radius: 50%; animation: bounce 1.2s infinite;
    }
    .typing span:nth-child(2) { animation-delay: .2s; }
    .typing span:nth-child(3) { animation-delay: .4s; }
    @keyframes bounce {
      0%,60%,100% { transform: translateY(0); }
      30% { transform: translateY(-6px); }
    }
    .input-area {
      background: #1c1c1e; padding: 10px 12px;
      border-top: 1px solid #2c2c2e;
      display: flex; gap: 9px; align-items: flex-end;
    }
    .input-area textarea {
      flex: 1; background: #2c2c2e; border: 1px solid #3a3a3c;
      border-radius: 18px; color: #fff; padding: 9px 14px;
      font-size: 15px; font-family: inherit; resize: none;
      max-height: 110px; line-height: 1.4; outline: none;
    }
    .input-area textarea::placeholder { color: #636366; }
    .send-btn {
      background: #0a84ff; border: none; border-radius: 50%;
      width: 35px; height: 35px; cursor: pointer;
      display: flex; align-items: center; justify-content: center; flex-shrink: 0;
    }
    .send-btn:disabled { background: #2c2c2e; cursor: default; }
    .send-btn svg { fill: #fff; }
  </style>
</head>
<body>
  <div class="header">
    <div class="avatar">🤖</div>
    <div class="info">
      <div class="name">Tranchi AI</div>
      <div class="sub" id="statusText">ready</div>
    </div>
    <input type="text" id="nameInput" placeholder="Your name" value="Taimour">
    <input type="text" id="phoneInput" placeholder="+1..." value="+923182703272" style="width:150px">
  </div>

  <div class="modes">
    <button class="mode-btn primary" onclick="triggerMode('opt-in')">🚀 New Opt-in</button>
    <button class="mode-btn" onclick="triggerMode('booked')">📅 Booked</button>
    <button class="mode-btn" onclick="triggerMode('pro-user')">⚡ Pro User</button>
    <button class="mode-btn" onclick="triggerMode('no-show')">👻 No-Show</button>
    <button class="mode-btn danger" onclick="clearChat()" style="margin-left:auto">Clear</button>
  </div>

  <div class="chat" id="chat">
    <div class="label">Pick a mode above to start, or just type a message below</div>
  </div>

  <div class="input-area">
    <textarea id="msgInput" placeholder="iMessage" rows="1"
      onkeydown="handleKey(event)" oninput="autoResize(this)"></textarea>
    <button class="send-btn" id="sendBtn" onclick="sendMessage()">
      <svg width="14" height="14" viewBox="0 0 24 24"><path d="M2 21L23 12 2 3v7l15 2-15 2z"/></svg>
    </button>
  </div>

<script>
  const params = new URLSearchParams(location.search);
  const KEY = params.get('key') || '';

  function headers() {
    const h = { 'Content-Type': 'application/json' };
    if (KEY) h['X-Webhook-Secret'] = KEY;
    return h;
  }

  function getPhone() { return document.getElementById('phoneInput').value.trim(); }
  function getName()  { return document.getElementById('nameInput').value.trim(); }
  function setStatus(t) { document.getElementById('statusText').textContent = t; }

  function addBubble(text, side) {
    const chat = document.getElementById('chat');
    const row = document.createElement('div');
    row.className = 'row ' + side;
    const b = document.createElement('div');
    b.className = 'bubble ' + side;
    b.textContent = text;
    row.appendChild(b);
    chat.appendChild(row);
    chat.scrollTop = chat.scrollHeight;
  }

  function addLabel(text) {
    const chat = document.getElementById('chat');
    const d = document.createElement('div');
    d.className = 'label';
    d.textContent = text;
    chat.appendChild(d);
    chat.scrollTop = chat.scrollHeight;
  }

  function showTyping() {
    const chat = document.getElementById('chat');
    if (document.getElementById('typing')) return;
    const row = document.createElement('div');
    row.className = 'typing-row';
    row.id = 'typing';
    row.innerHTML = '<div class="typing"><span></span><span></span><span></span></div>';
    chat.appendChild(row);
    chat.scrollTop = chat.scrollHeight;
  }

  function hideTyping() {
    const t = document.getElementById('typing');
    if (t) t.remove();
  }

  function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }
  function rand(a, b) { return a + Math.random() * (b - a); }

  async function showBubbles(bubbles) {
    for (let i = 0; i < bubbles.length; i++) {
      hideTyping();
      addBubble(bubbles[i], 'bot');
      if (i < bubbles.length - 1) {
        await sleep(rand(800, 1800));
        showTyping();
        await sleep(rand(1200, 2800));
      }
    }
    hideTyping();
  }

  function setLoading(on) {
    document.getElementById('sendBtn').disabled = on;
    document.getElementById('msgInput').disabled = on;
    setStatus(on ? 'typing...' : 'ready');
  }

  async function sendMessage() {
    const input = document.getElementById('msgInput');
    const text = input.value.trim();
    if (!text) return;
    input.value = '';
    autoResize(input);
    addBubble(text, 'user');
    setLoading(true);
    showTyping();
    try {
      const res = await fetch('/simulate', {
        method: 'POST',
        headers: headers(),
        body: JSON.stringify({ phone: getPhone(), text })
      });
      const data = await res.json();
      hideTyping();
      if (data.bubbles && data.bubbles.length) {
        showTyping();
        await sleep(rand(600, 1400));
        await showBubbles(data.bubbles);
      } else {
        addLabel(data.error ? '❌ ' + data.error : '(no response)');
      }
    } catch(e) {
      hideTyping();
      addLabel('❌ connection error');
    }
    setLoading(false);
  }

  async function triggerMode(mode) {
    const labels = {
      'opt-in':   '🚀 Starting fresh as new opt-in...',
      'booked':   '📅 Triggering booked nurture sequence...',
      'pro-user': '⚡ Triggering Pro upsell sequence...',
      'no-show':  '👻 Triggering dead lead recovery...'
    };
    document.getElementById('chat').innerHTML = '<div class="label">' + (labels[mode] || '...') + '</div>';
    setLoading(true);
    showTyping();
    try {
      const res = await fetch('/simulate/mode', {
        method: 'POST',
        headers: headers(),
        body: JSON.stringify({ phone: getPhone(), name: getName(), mode, funnel: 'main' })
      });
      const data = await res.json();
      hideTyping();
      if (data.bubbles && data.bubbles.length) {
        showTyping();
        await sleep(rand(600, 1200));
        await showBubbles(data.bubbles);
      } else {
        addLabel(data.error ? '❌ ' + data.error : '(no response)');
      }
    } catch(e) {
      hideTyping();
      addLabel('❌ connection error');
    }
    setLoading(false);
  }

  async function clearChat() {
    document.getElementById('chat').innerHTML = '<div class="label">cleared. pick a mode or type a message.</div>';
    await fetch('/simulate/clear', {
      method: 'POST', headers: headers(),
      body: JSON.stringify({ phone: getPhone() })
    });
  }

  function handleKey(e) {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMessage(); }
  }

  function autoResize(el) {
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight, 110) + 'px';
  }
</script>
</body>
</html>"""


def create_app():
    """Create Flask app with all webhook endpoints."""
    app = Flask(__name__)

    # ── Health Check ───────────────────────────────────────────────────
    @app.route("/health", methods=["GET"])
    @require_ghl_auth
    def health():
        status = agent.get_status()
        ghl_status = "connected" if ghl.api_key else "no api key"
        blooio_status = "connected" if agent.blooio else "no api key"
        return jsonify({
            "status": "ok",
            "agent": "tranchi-ai-setter",
            "ghl": ghl_status,
            "blooio": blooio_status,
            **status,
        })

    # ── Blooio Webhook (Inbound iMessages) ─────────────────────────────
    @app.route("/webhook", methods=["POST"])
    def blooio_webhook():
        """Handle inbound iMessages from leads."""
        if not verify_blooio_signature():
            return jsonify({"error": "Invalid signature"}), 401
        data = request.json
        if not data:
            return jsonify({"error": "No data"}), 400

        phone = data.get("from", data.get("phone_number", data.get("sender", "")))
        text = data.get("text", data.get("message", data.get("body", "")))
        is_from_me = data.get("is_from_me", False)
        direction = data.get("direction", data.get("type", "inbound"))

        if is_from_me or direction in ("outbound", "sent"):
            return jsonify({"status": "skipped", "reason": "outbound"})

        if not phone or not text:
            return jsonify({"status": "skipped", "reason": "missing phone or text"})

        phone = BlooioClient.format_phone(phone)

        # Enqueue
        conn = agent._get_conn()
        conn.execute(
            "INSERT INTO message_queue (phone, text, direction, created_at) VALUES (?, ?, ?, ?)",
            (phone, text, "inbound", agent._now()))
        conn.commit()
        conn.close()

        # Buffer and debounce — wait 4s for more bubbles before processing
        _schedule_reply(phone, text)

        return jsonify({"status": "queued"})

    # ── GHL Webhook: New Opt-In (Form Submission) ──────────────────────
    @app.route("/webhook/opt-in", methods=["POST"])
    @require_ghl_auth
    def ghl_opt_in():
        """New lead opted in — trigger CALL SETTING mode."""
        data = request.json or {}
        phone, name, email, funnel = _extract_contact(data)

        if not phone:
            return jsonify({"error": "No phone number"}), 400

        # Store profile
        agent.upsert_profile(phone, name=name, status="new_opt_in")
        agent.remember_fact(phone, f"funnel_source: {funnel}")
        if name:
            agent.remember_fact(phone, f"name: {name}")
        if email:
            agent.remember_fact(phone, f"email: {email}")

        # Inject context and trigger agent
        context = (
            f"[SYSTEM: MODE 1 — CALL SETTING. New opt-in from {funnel} funnel. "
            f"Contact name: {name or 'unknown'}. Phone: {phone}. "
            f"This is a brand new lead who just signed up. Start the conversation — "
            f"introduce yourself as tranchi AI and begin qualifying them. "
            f"Use {funnel} funnel links for any assets you send.]"
        )

        threading.Thread(target=_process_outbound, args=(phone, context), daemon=True).start()
        agent.cancel_follow_ups(phone)
        agent.schedule_follow_ups(phone, "call_setting", MODE1_DELAYS)

        return jsonify({"status": "triggered", "mode": "call_setting", "phone": phone})

    # ── GHL Webhook: Appointment Booked ────────────────────────────────
    @app.route("/webhook/booked", methods=["POST"])
    @require_ghl_auth
    def ghl_booked():
        """Lead booked a strategy session — trigger CALL NURTURING mode."""
        data = request.json or {}
        phone, name, email, funnel = _extract_contact(data)
        appointment_time = data.get("appointment_time", data.get("selectedSlot", data.get("startTime", "unknown")))

        if not phone:
            return jsonify({"error": "No phone number"}), 400

        agent.upsert_profile(phone, status="booked")

        context = (
            f"[SYSTEM: MODE 2 — CALL NURTURING. This lead just booked a strategy session. "
            f"Contact name: {name or 'unknown'}. Phone: {phone}. "
            f"Appointment time: {appointment_time}. Funnel: {funnel}. "
            f"Start the nurture sequence — confirm the booking, build excitement, "
            f"send the TY page video, check if they watched the training, and begin qualifying. "
            f"Use {funnel} funnel links for any assets.]"
        )

        threading.Thread(target=_process_outbound, args=(phone, context), daemon=True).start()

        return jsonify({"status": "triggered", "mode": "call_nurturing", "phone": phone})

    # ── GHL Webhook: Tagged as Tranchi Pro User ────────────────────────
    @app.route("/webhook/pro-user", methods=["POST"])
    @require_ghl_auth
    def ghl_pro_user():
        """Contact tagged as Tranchi Pro User — trigger UPSELL mode."""
        data = request.json or {}
        phone, name, email, funnel = _extract_contact(data)

        if not phone:
            return jsonify({"error": "No phone number"}), 400

        agent.upsert_profile(phone, status="pro_user")

        context = (
            f"[SYSTEM: MODE 3 — UPSELL. This contact is a Tranchi Pro subscriber ($97/month). "
            f"Contact name: {name or 'unknown'}. Phone: {phone}. "
            f"Reach out to learn about their experience with Pro, understand their goals and pain points, "
            f"and build the value gap between Pro (deals only) and Operator (deals + auto offer placing + "
            f"tenant/buyer placement + contacts + education + 1-on-1 founder access). "
            f"Goal is to get them on a strategy session when the timing is right. "
            f"Use {funnel or 'main'} funnel links for any assets.]"
        )

        threading.Thread(target=_process_outbound, args=(phone, context), daemon=True).start()

        return jsonify({"status": "triggered", "mode": "upsell", "phone": phone})

    # ── GHL Webhook: No-Show or Cancellation ───────────────────────────
    @app.route("/webhook/no-show", methods=["POST"])
    @require_ghl_auth
    def ghl_no_show():
        """Lead no-showed or canceled — trigger DEAD LEAD RECOVERY mode."""
        data = request.json or {}
        phone, name, email, funnel = _extract_contact(data)
        event_type = data.get("event_type", data.get("status", "no-show"))

        if not phone:
            return jsonify({"error": "No phone number"}), 400

        agent.upsert_profile(phone, status=f"dead_lead_{event_type}")

        if "cancel" in str(event_type).lower():
            situation = "canceled their strategy session"
        else:
            situation = "didn't show up to their strategy session"

        context = (
            f"[SYSTEM: MODE 4 — DEAD LEAD RECOVERY. This lead {situation}. "
            f"Contact name: {name or 'unknown'}. Phone: {phone}. Funnel: {funnel or 'unknown'}. "
            f"Re-engage them — be empathetic, find out what happened, "
            f"re-spark curiosity with proof and testimonials, and try to rebook. "
            f"Max 2 follow-ups total. If no response after 2 attempts, leave the door open and stop. "
            f"Use {funnel or 'main'} funnel links for any assets.]"
        )

        threading.Thread(target=_process_outbound, args=(phone, context), daemon=True).start()
        agent.cancel_follow_ups(phone)
        agent.schedule_follow_ups(phone, "dead_lead_recovery", MODE4_DELAYS)

        return jsonify({"status": "triggered", "mode": "dead_lead_recovery", "phone": phone})

    # ── Manual Send (Testing) ──────────────────────────────────────────
    @app.route("/send", methods=["POST"])
    @require_ghl_auth
    def send():
        """Manual send for testing."""
        data = request.json or {}
        phone = data.get("phone", "")
        text = data.get("text", "")
        if not phone or not text:
            return jsonify({"error": "phone and text required"}), 400
        result = agent.send_reply(phone, text)
        return jsonify({"results": result})

    # ── Test Mode Trigger (Testing) ────────────────────────────────────
    @app.route("/test/<mode>", methods=["POST"])
    @require_ghl_auth
    def test_mode(mode):
        """Manually trigger a mode for testing. Send JSON with phone, name, funnel."""
        data = request.json or {}
        phone = data.get("phone", "")
        if not phone:
            return jsonify({"error": "phone required"}), 400

        # Route to the correct webhook handler
        if mode == "opt-in":
            return ghl_opt_in()
        elif mode == "booked":
            return ghl_booked()
        elif mode == "pro-user":
            return ghl_pro_user()
        elif mode == "no-show":
            return ghl_no_show()
        return jsonify({"error": f"Unknown mode: {mode}"}), 400

    # ── View Conversation ──────────────────────────────────────────────
    @app.route("/conversation/<phone>", methods=["GET"])
    @require_ghl_auth
    def conversation(phone):
        history = agent.get_history(phone, limit=50)
        profile = agent.get_profile(phone)
        return jsonify({"phone": phone, "profile": profile, "messages": history})

    # ── Chat UI ────────────────────────────────────────────────────────
    @app.route("/chat")
    @require_ghl_auth
    def chat_ui():
        return CHAT_HTML, 200, {"Content-Type": "text/html"}

    # ── Simulate: Reply ────────────────────────────────────────────────
    @app.route("/simulate", methods=["POST"])
    @require_ghl_auth
    def simulate():
        data = request.json or {}
        phone = data.get("phone", "+10000000001")
        text = data.get("text", "")
        if not text:
            return jsonify({"error": "text required"}), 400
        response = agent.run(phone, text)
        bubbles = [b.strip() for b in response.split("---") if b.strip()] if response else []
        return jsonify({"response": response or "", "bubbles": bubbles})

    # ── Simulate: Mode Trigger ─────────────────────────────────────────
    @app.route("/simulate/mode", methods=["POST"])
    @require_ghl_auth
    def simulate_mode():
        data = request.json or {}
        phone = data.get("phone", "+10000000001")
        name = data.get("name", "")
        mode = data.get("mode", "opt-in")
        funnel = data.get("funnel", "main")

        agent.clear_history(phone)

        contexts = {
            "opt-in": (
                f"[SYSTEM: MODE 1 — CALL SETTING. New opt-in from {funnel} funnel. "
                f"Contact name: {name or 'unknown'}. Phone: {phone}. "
                f"This is a brand new lead who just signed up. Start the conversation — "
                f"introduce yourself as tranchi AI and begin qualifying them. "
                f"Use {funnel} funnel links for any assets you send.]"
            ),
            "booked": (
                f"[SYSTEM: MODE 2 — CALL NURTURING. This lead just booked a strategy session. "
                f"Contact name: {name or 'unknown'}. Phone: {phone}. "
                f"Appointment time: tomorrow at 2pm ET. Funnel: {funnel}. "
                f"Start the nurture sequence — confirm the booking, build excitement, "
                f"send the TY page video. Use {funnel} funnel links.]"
            ),
            "pro-user": (
                f"[SYSTEM: MODE 3 — UPSELL. This contact is a Tranchi Pro subscriber ($97/month). "
                f"Contact name: {name or 'unknown'}. Phone: {phone}. "
                f"Reach out to learn about their experience with Pro and build toward a strategy session. "
                f"Use {funnel or 'main'} funnel links.]"
            ),
            "no-show": (
                f"[SYSTEM: MODE 4 — DEAD LEAD RECOVERY. This lead didn't show up to their strategy session. "
                f"Contact name: {name or 'unknown'}. Phone: {phone}. Funnel: {funnel}. "
                f"Re-engage them empathetically, find out what happened, and try to rebook. "
                f"Use {funnel or 'main'} funnel links.]"
            ),
        }

        context = contexts.get(mode)
        if not context:
            return jsonify({"error": f"Unknown mode: {mode}"}), 400

        # Schedule follow-ups just like the real webhook handlers do
        agent.cancel_follow_ups(phone)  # clear any old ones first
        if mode == "opt-in":
            agent.schedule_follow_ups(phone, "call_setting", MODE1_DELAYS)
        elif mode == "no-show":
            agent.schedule_follow_ups(phone, "dead_lead_recovery", MODE4_DELAYS)

        response = agent.run(phone, context)
        bubbles = [b.strip() for b in response.split("---") if b.strip()] if response else []
        return jsonify({"response": response or "", "bubbles": bubbles})

    # ── Simulate: Clear History ────────────────────────────────────────
    @app.route("/simulate/clear", methods=["POST"])
    @require_ghl_auth
    def simulate_clear():
        data = request.json or {}
        phone = data.get("phone", "+10000000001")
        agent.clear_history(phone)
        agent.cancel_follow_ups(phone)
        return jsonify({"cleared": True})

    # ── Debug: Follow-up Queue ─────────────────────────────────────────
    @app.route("/debug/follow-ups", methods=["GET"])
    @require_ghl_auth
    def debug_follow_ups():
        phone = request.args.get("phone", "")
        conn = agent._get_conn()
        query = "SELECT * FROM follow_up_queue"
        params = []
        if phone:
            query += " WHERE phone = ?"
            params.append(BlooioClient.format_phone(phone))
        query += " ORDER BY scheduled_after ASC"
        rows = [dict(r) for r in conn.execute(query, params).fetchall()]
        conn.close()
        now_et = datetime.now(timezone.utc) + timedelta(hours=-4)
        return jsonify({
            "now_et": now_et.strftime("%Y-%m-%d %I:%M %p ET"),
            "in_send_window": _in_send_window(),
            "next_window": _next_window_str(),
            "follow_ups": rows,
        })

    # ── Start Follow-up Scheduler ──────────────────────────────────────
    threading.Thread(target=_run_follow_up_scheduler, daemon=True).start()

    return app


# ── Helper: Extract Contact from GHL Webhook Data ─────────────────────────
def _extract_contact(data):
    """Extract phone, name, email, and funnel from GHL webhook payload.
    GHL sends data in various shapes — handle them all.
    """
    # Phone
    phone = (
        data.get("phone", "") or
        data.get("contact", {}).get("phone", "") or
        data.get("contact_phone", "") or
        data.get("phoneNumber", "") or
        ""
    )

    # Name
    name = (
        data.get("contact_name", "") or
        data.get("full_name", "") or
        data.get("name", "") or
        ""
    )
    if not name:
        first = data.get("first_name", data.get("contact", {}).get("firstName", ""))
        last = data.get("last_name", data.get("contact", {}).get("lastName", ""))
        name = f"{first} {last}".strip()

    # Email
    email = (
        data.get("email", "") or
        data.get("contact", {}).get("email", "") or
        data.get("contact_email", "") or
        ""
    )

    # Funnel source
    funnel = (
        data.get("funnel", "") or
        data.get("source", "") or
        data.get("funnel_source", "") or
        data.get("utm_source", "") or
        "main"
    ).lower()

    # Normalize funnel name
    if "marc" in funnel:
        funnel = "marc"
    elif "yazan" in funnel:
        funnel = "yazan"
    elif "deeb" in funnel:
        funnel = "deeb"
    else:
        funnel = "main"

    if phone:
        phone = BlooioClient.format_phone(phone)

    return phone, name, email, funnel


# ── Follow-up Scheduler ───────────────────────────────────────────────────
def _run_follow_up_scheduler():
    """Background thread: every 60s check for due follow-ups and fire them if in a send window."""
    while True:
        time.sleep(60)
        try:
            if not _in_send_window():
                continue
            for fup in agent.get_due_follow_ups():
                phone = fup["phone"]
                profile = agent.get_profile(phone)
                # Skip opted-out leads
                if profile and profile.get("opted_out"):
                    agent.cancel_follow_ups(phone)
                    continue
                # Cancel Mode 1 follow-ups once lead has booked
                if fup["mode"] == "call_setting" and profile and profile.get("status") == "booked":
                    agent.cancel_follow_ups(phone)
                    continue
                # Atomically claim this follow-up — prevents double-send across gunicorn workers
                if not agent.claim_follow_up(fup["id"]):
                    continue
                threading.Thread(
                    target=_fire_follow_up,
                    args=(phone, fup["mode"], fup["follow_up_number"]),
                    daemon=True
                ).start()
        except Exception as e:
            print(f"[scheduler] error: {e}")


def _fire_follow_up(phone, mode, follow_up_number):
    """Generate and send a follow-up message via Claude + iMessage."""
    # Skip if the lead is already being replied to — don't double-send
    lock = agent.phone_lock(phone)
    if not lock.acquire(blocking=False):
        print(f"[follow-up] skipping #{follow_up_number} for {phone} — reply in progress")
        return
    try:
        # Also skip if lead replied since this was scheduled
        history = agent.get_history(phone, limit=1)
        if history and history[-1]["role"] == "user":
            return
        mode_label = mode.replace("_", " ")
        context = (
            f"[SYSTEM: FOLLOW-UP #{follow_up_number}. The lead has not replied to your previous message. "
            f"Send follow-up #{follow_up_number} from the {mode_label} sequence. "
            f"Do NOT repeat what you already said — change the angle, add new value, end with one question. "
            f"Keep it natural and short. No pressure, just value.]"
        )
        response = agent.run(phone, context)
        if response:
            time.sleep(random.uniform(2, 5))
            agent.send_reply(phone, response)
    finally:
        lock.release()


# ── Processing Functions ──────────────────────────────────────────────────
def _schedule_reply(phone, text):
    """Buffer an inbound message and debounce — wait for rapid follow-up bubbles."""
    with _debounce_lock:
        _debounce_buffer.setdefault(phone, []).append(text)
        existing = _debounce_timers.pop(phone, None)
        if existing:
            existing.cancel()
        t = threading.Timer(DEBOUNCE_SECONDS, _flush_reply, args=(phone,))
        _debounce_timers[phone] = t
        t.daemon = True
        t.start()


def _flush_reply(phone):
    """Fire once the debounce window closes — combine all buffered bubbles into one turn."""
    with _debounce_lock:
        messages = _debounce_buffer.pop(phone, [])
        _debounce_timers.pop(phone, None)
    if not messages:
        return

    # DB-level window lock: only one instance/thread can process this phone in a 30s window.
    # Prevents duplicate replies when Render rolls a deploy (two instances briefly run together)
    # or when two debounce timers fire in quick succession for the same phone.
    window = int(time.time()) // 30
    lock_key = _hashlib.sha256(f"{phone}:{window}".encode()).hexdigest()
    conn = agent._get_conn()
    conn.execute("INSERT OR IGNORE INTO reply_locks (lock_key, created_at) VALUES (?, ?)",
                 (lock_key, agent._now()))
    claimed = conn.execute("SELECT changes()").fetchone()[0]
    conn.commit()
    conn.close()
    if not claimed:
        print(f"[dedup] skipping reply for {phone} — already processing in this window")
        return

    combined = "\n".join(messages)
    _process_reply(phone, combined)


def _process_reply(phone, text):
    """Process an inbound iMessage — lead texted us back."""
    # Acquire per-phone lock — block until any concurrent run finishes
    lock = agent.phone_lock(phone)
    lock.acquire()
    try:
        # Lead replied — cancel all pending follow-ups for this phone
        agent.cancel_follow_ups(phone)

        response = agent.run(phone, text)
        if response:
            time.sleep(random.uniform(2, 5))
            agent.send_reply(phone, response)

        conn = agent._get_conn()
        conn.execute("UPDATE message_queue SET processed = 1 WHERE phone = ? AND processed = 0", (phone,))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"ERROR processing reply from {phone}: {e}")
    finally:
        lock.release()


def _process_outbound(phone, context_message):
    """Process an outbound trigger — we're initiating contact with the lead.
    Clears old conversation history so the agent starts fresh in the new mode.
    """
    try:
        # Small random stagger so simultaneous opt-ins don't all hit SQLite at once
        time.sleep(random.uniform(0, 3))
        # Cancel any pending debounce — old replies from a previous conversation
        # must not fire into the fresh history we're about to create
        with _debounce_lock:
            existing = _debounce_timers.pop(phone, None)
            if existing:
                existing.cancel()
            _debounce_buffer.pop(phone, None)
        lock = agent.phone_lock(phone)
        lock.acquire()
        try:
            agent.clear_history(phone)
            response = agent.run(phone, context_message)
            if response:
                agent.send_reply(phone, response)
        finally:
            lock.release()
    except Exception as e:
        print(f"ERROR processing outbound to {phone}: {e}")


# ── Main ──────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Tranchi AI Setter Server")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--register-webhook", metavar="URL",
                        help="Register Blooio webhook at this URL")
    parser.add_argument("--api-key", default=None,
                        help="Blooio API key (or set BLOOIO_API_KEY env var)")
    args = parser.parse_args()

    if args.register_webhook:
        api_key = args.api_key or os.environ.get("BLOOIO_API_KEY", "")
        if not api_key:
            print("ERROR: --api-key or BLOOIO_API_KEY required")
            return
        client = BlooioClient(api_key=api_key)
        result = client.register_webhook(args.register_webhook)
        print(f"Webhook registered: {json.dumps(result, indent=2)}")
        return

    app = create_app()

    print("=" * 60)
    print("  TRANCHI AI SETTER — LIVE")
    print("=" * 60)
    print()
    print("  Blooio webhook (inbound iMessages):")
    print(f"    POST http://localhost:{args.port}/webhook")
    print()
    print("  GHL webhooks (set these in GoHighLevel):")
    print(f"    POST http://YOUR_DOMAIN:{args.port}/webhook/opt-in")
    print(f"    POST http://YOUR_DOMAIN:{args.port}/webhook/booked")
    print(f"    POST http://YOUR_DOMAIN:{args.port}/webhook/pro-user")
    print(f"    POST http://YOUR_DOMAIN:{args.port}/webhook/no-show")
    print()
    print("  Testing:")
    print(f"    POST http://localhost:{args.port}/test/opt-in")
    print(f"    POST http://localhost:{args.port}/test/booked")
    print(f"    POST http://localhost:{args.port}/test/pro-user")
    print(f"    POST http://localhost:{args.port}/test/no-show")
    print()
    print(f"  Health: http://localhost:{args.port}/health")
    print("=" * 60)

    app.run(host=args.host, port=args.port)


# Module-level app for gunicorn: `gunicorn tranchi_server:app`
app = create_app()


if __name__ == "__main__":
    main()
