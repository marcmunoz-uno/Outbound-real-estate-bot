"""
agent.py — Claude tool-use agent loop for iMessage conversations.

Manages conversation history, lead profiles, and runs a configurable
tool-use loop that feels like texting a real person.

Usage:
    from agent import Agent

    agent = Agent(
        system_prompt="you are a helpful assistant over text...",
        tools=[...],
        tool_handler=my_handler,
    )
    response = agent.run("+15551234567", "hey whats up")
"""
import json
import re
import sqlite3
import os
import random
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path

from blooio import BlooioClient


def _enforce_single_question(parts):
    """Hard-enforce the one-question rule: only the last bubble may end with '?'.
    For any earlier bubble that ends with a question, strip the trailing question
    sentence so it becomes a statement. Guarantees Claude can never send multiple
    questions no matter what it generates.
    """
    if not parts:
        return parts

    q_indices = [i for i, p in enumerate(parts) if p.endswith('?')]
    if len(q_indices) <= 1:
        return parts

    # Keep only the last question; strip trailing question sentence from earlier ones
    last_q = q_indices[-1]
    result = []
    for i, part in enumerate(parts):
        if i in q_indices and i != last_q:
            # Remove the final question sentence (everything after the last '. ', '! ', or '\n')
            trimmed = re.sub(r'[\s\S]*?(?=[^.!?\n]*\?$)', '', part, flags=re.DOTALL)
            # Simpler: split on sentence-ending punctuation + space, drop last if it's a question
            sentences = re.split(r'(?<=[.!?])\s+', part.strip())
            while sentences and sentences[-1].rstrip().endswith('?'):
                sentences.pop()
            cleaned = ' '.join(sentences).strip()
            if cleaned:
                result.append(cleaned)
            # else drop the bubble entirely — it was only a question
        else:
            result.append(part)
    return [p for p in result if p]


class Agent:
    """Conversational AI agent over iMessage with tool-use support."""

    def __init__(
        self,
        system_prompt,
        tools=None,
        tool_handler=None,
        fire_and_forget_tools=None,
        db_path="data/agent.db",
        model="claude-sonnet-4-20250514",
        max_iterations=5,
        max_history=30,
        history_ttl_hours=72,
        message_split_delay=1.5,
        blooio_api_key=None,
    ):
        self.system_prompt = system_prompt
        self.tools = tools or []
        self.tool_handler = tool_handler or (lambda name, args, phone: json.dumps({"error": "no handler"}))
        self.fire_and_forget_tools = fire_and_forget_tools or set()
        self.model = model
        self.max_iterations = max_iterations
        self.max_history = max_history
        self.history_ttl_hours = history_ttl_hours
        self.message_split_delay = message_split_delay
        self.db_path = db_path

        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

        # Per-phone locks — prevent concurrent Claude calls for the same contact
        self._phone_locks: dict = {}
        self._phone_locks_meta = threading.Lock()

        if blooio_api_key:
            self.blooio = BlooioClient(api_key=blooio_api_key)
        else:
            self.blooio = None

    def _get_conn(self):
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _now(self):
        return datetime.now(timezone.utc).isoformat()

    def _init_db(self):
        conn = self._get_conn()
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                ttl_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_conv_phone ON conversations(phone);

            CREATE TABLE IF NOT EXISTS profiles (
                phone TEXT PRIMARY KEY,
                name TEXT,
                facts TEXT DEFAULT '[]',
                status TEXT DEFAULT 'new',
                opted_out BOOLEAN DEFAULT 0,
                metadata TEXT DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS message_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone TEXT NOT NULL,
                text TEXT NOT NULL,
                direction TEXT DEFAULT 'inbound',
                processed BOOLEAN DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_queue_pending ON message_queue(processed, phone);

            CREATE TABLE IF NOT EXISTS config (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS follow_up_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone TEXT NOT NULL,
                mode TEXT NOT NULL,
                follow_up_number INTEGER NOT NULL,
                scheduled_after TEXT NOT NULL,
                sent_at TEXT,
                cancelled_at TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_fup_due ON follow_up_queue(sent_at, cancelled_at, scheduled_after);

            CREATE TABLE IF NOT EXISTS reply_locks (
                lock_key TEXT PRIMARY KEY,
                created_at TEXT NOT NULL
            );
        """)
        conn.commit()
        conn.close()

    # ── Conversation History ────────────────────────────────────────────
    def add_message(self, phone, role, content):
        phone = BlooioClient.format_phone(phone)
        ttl = (datetime.now(timezone.utc) + timedelta(hours=self.history_ttl_hours)).isoformat()
        conn = self._get_conn()
        conn.execute(
            "INSERT INTO conversations (phone, role, content, created_at, ttl_at) VALUES (?, ?, ?, ?, ?)",
            (phone, role, content, self._now(), ttl))
        conn.commit()
        conn.close()

    def get_history(self, phone, limit=None):
        phone = BlooioClient.format_phone(phone)
        limit = limit or self.max_history
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT role, content FROM conversations WHERE phone = ? ORDER BY created_at DESC LIMIT ?",
            (phone, limit)).fetchall()
        conn.close()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    def clear_history(self, phone):
        """Clear all conversation history for a phone number. Used when switching modes."""
        phone = BlooioClient.format_phone(phone)
        conn = self._get_conn()
        conn.execute("DELETE FROM conversations WHERE phone = ?", (phone,))
        conn.commit()
        conn.close()

    def cleanup_expired(self):
        conn = self._get_conn()
        conn.execute("DELETE FROM conversations WHERE ttl_at < ?", (self._now(),))
        conn.commit()
        conn.close()

    # ── Profiles ────────────────────────────────────────────────────────
    def get_profile(self, phone):
        phone = BlooioClient.format_phone(phone)
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM profiles WHERE phone = ?", (phone,)).fetchone()
        conn.close()
        if row:
            profile = dict(row)
            profile["facts"] = json.loads(profile.get("facts", "[]"))
            profile["metadata"] = json.loads(profile.get("metadata", "{}"))
            return profile
        return None

    def upsert_profile(self, phone, **kwargs):
        phone = BlooioClient.format_phone(phone)
        # Serialize complex types
        for k in ("facts", "metadata"):
            if k in kwargs and not isinstance(kwargs[k], str):
                kwargs[k] = json.dumps(kwargs[k])
        now = self._now()
        conn = self._get_conn()
        existing = conn.execute("SELECT phone FROM profiles WHERE phone = ?", (phone,)).fetchone()
        if existing:
            sets = ", ".join(f"{k} = ?" for k in kwargs)
            conn.execute(f"UPDATE profiles SET {sets}, updated_at = ? WHERE phone = ?",
                         list(kwargs.values()) + [now, phone])
        else:
            kwargs.setdefault("created_at", now)
            kwargs["updated_at"] = now
            kwargs["phone"] = phone
            cols = ", ".join(kwargs.keys())
            placeholders = ", ".join("?" for _ in kwargs)
            conn.execute(f"INSERT INTO profiles ({cols}) VALUES ({placeholders})", list(kwargs.values()))
        conn.commit()
        conn.close()

    def remember_fact(self, phone, fact):
        profile = self.get_profile(phone) or {}
        facts = profile.get("facts", [])
        if fact not in facts:
            facts.append(fact)
        self.upsert_profile(phone, facts=facts)

    # ── Follow-up Queue ─────────────────────────────────────────────────
    def schedule_follow_ups(self, phone, mode, delay_hours_list):
        """Schedule a follow-up sequence. delay_hours_list = hours after now for each follow-up."""
        phone = BlooioClient.format_phone(phone)
        now = datetime.now(timezone.utc)
        conn = self._get_conn()
        for i, hours in enumerate(delay_hours_list):
            scheduled_after = (now + timedelta(hours=hours)).isoformat()
            conn.execute(
                "INSERT INTO follow_up_queue (phone, mode, follow_up_number, scheduled_after, created_at) VALUES (?, ?, ?, ?, ?)",
                (phone, mode, i + 1, scheduled_after, self._now())
            )
        conn.commit()
        conn.close()

    def get_due_follow_ups(self):
        """Return follow-ups whose scheduled_after has passed and are not sent or cancelled."""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM follow_up_queue WHERE sent_at IS NULL AND cancelled_at IS NULL AND scheduled_after <= ? ORDER BY scheduled_after ASC",
            (self._now(),)
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def claim_follow_up(self, fup_id):
        """Atomically mark a follow-up as sent. Returns True if this caller claimed it."""
        conn = self._get_conn()
        cursor = conn.execute(
            "UPDATE follow_up_queue SET sent_at = ? WHERE id = ? AND sent_at IS NULL",
            (self._now(), fup_id)
        )
        conn.commit()
        conn.close()
        return cursor.rowcount == 1

    def cancel_follow_ups(self, phone):
        """Cancel all pending follow-ups for a phone (call when lead replies or books)."""
        phone = BlooioClient.format_phone(phone)
        conn = self._get_conn()
        conn.execute(
            "UPDATE follow_up_queue SET cancelled_at = ? WHERE phone = ? AND sent_at IS NULL AND cancelled_at IS NULL",
            (self._now(), phone)
        )
        conn.commit()
        conn.close()

    # ── Agent Loop ──────────────────────────────────────────────────────
    def run(self, phone, user_message):
        """Run the Claude tool-use loop for a conversation. Returns response text or None."""
        phone = BlooioClient.format_phone(phone)

        # Check opt-out
        profile = self.get_profile(phone)
        if profile and profile.get("opted_out"):
            return None

        self.add_message(phone, "user", user_message)
        history = self.get_history(phone)

        # Build system prompt with profile context
        system = self.system_prompt
        if profile:
            facts = profile.get("facts", [])
            if facts:
                system += "\n\nwhat we know about this contact:\n" + "\n".join(f"- {f}" for f in facts)
            if profile.get("name"):
                system += f"\ntheir name is {profile['name']}"

        # Get Claude client
        client = self._get_client()
        if not client:
            return None

        messages = history.copy()
        response_texts = []

        for iteration in range(self.max_iterations):
            response = client.messages.create(
                model=self.model,
                max_tokens=1024,
                system=system,
                tools=self.tools,
                messages=messages,
            )

            for block in response.content:
                if block.type == "text" and block.text.strip():
                    response_texts.append(block.text.strip())

            tool_uses = [b for b in response.content if b.type == "tool_use"]
            print(f"[agent] iter {iteration+1} — tools: {[t.name for t in tool_uses]} text: {bool(response_texts)}")
            if not tool_uses:
                break

            tool_results = []
            has_data_tool = False
            for tool_use in tool_uses:
                result = self.tool_handler(tool_use.name, tool_use.input, phone)
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tool_use.id,
                    "content": result,
                })
                if tool_use.name not in self.fire_and_forget_tools:
                    has_data_tool = True

            messages.append({"role": "assistant", "content": response.content})
            messages.append({"role": "user", "content": tool_results})

            # Only break early if we already have text AND all tools were fire-and-forget
            if not has_data_tool and response_texts:
                break

        full_response = "\n".join(response_texts)
        if full_response:
            self.add_message(phone, "assistant", full_response)

        return full_response

    def _get_client(self):
        try:
            import anthropic
            return anthropic.Anthropic()
        except Exception:
            return None

    def phone_lock(self, phone):
        """Return the per-phone Lock for this contact. Shared across all threads in this process."""
        phone = BlooioClient.format_phone(phone)
        with self._phone_locks_meta:
            if phone not in self._phone_locks:
                self._phone_locks[phone] = threading.Lock()
            return self._phone_locks[phone]

    # ── Send Reply ──────────────────────────────────────────────────────
    def send_reply(self, phone, text):
        """Send reply via Blooio, splitting on --- for natural multi-message feel."""
        if not text or not self.blooio:
            return []

        import time
        phone = BlooioClient.format_phone(phone)
        parts = [p.strip() for p in text.split("---") if p.strip()]
        # If capping at 4 would drop a trailing question, merge it onto bubble 4
        if len(parts) > 4:
            for extra in parts[4:]:
                if extra.rstrip().endswith('?'):
                    parts[3] = parts[3].rstrip('.!?…') + ' — ' + extra
                    break
        parts = parts[:4]  # hard cap: never more than 4 bubbles
        parts = _enforce_single_question(parts)
        parts = [p[0].upper() + p[1:] if p else p for p in parts]
        parts = [p if p[-1] in '.!?…' else p + '.' for p in parts if p]
        results = []
        for i, part in enumerate(parts):
            result = self.blooio.send(phone, part)
            if not result.get("success"):
                print(f"[blooio] SEND FAILED to {phone}: {result.get('error')} (status {result.get('status_code')})")
            results.append(result)
            if i < len(parts) - 1:
                time.sleep(random.uniform(3, 8))
        return results

    # ── Status ──────────────────────────────────────────────────────────
    def get_status(self, phone=None):
        conn = self._get_conn()
        stats = {
            "total_conversations": conn.execute("SELECT COUNT(DISTINCT phone) FROM conversations").fetchone()[0],
            "total_messages": conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0],
            "queue_pending": conn.execute("SELECT COUNT(*) FROM message_queue WHERE processed = 0").fetchone()[0],
            "profiles_total": conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0],
            "opted_out": conn.execute("SELECT COUNT(*) FROM profiles WHERE opted_out = 1").fetchone()[0],
        }
        if phone:
            phone = BlooioClient.format_phone(phone)
            stats["profile"] = self.get_profile(phone)
            stats["recent_messages"] = self.get_history(phone, limit=5)
        conn.close()
        return stats
