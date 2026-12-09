"""Memory tools — store, search, list, forget one, and clear long-term memory.

All memory lives locally in ``Documents/sensei_notes/sensei_memory.db`` —
nothing leaves the machine. Tools use local imports (``from sensei.memory_store
import ...``) inside each function body, matching the other tool modules.
"""

from __future__ import annotations


def register(mcp):
    @mcp.tool()
    def store_memory(text: str, category: str = "") -> str:
        """Save a durable fact worth remembering for future sessions.

        Parameters:
            text: The fact itself (e.g. 'User lives in Kollam', 'User wants to
                be asked before any code change is applied').
            category: Optional label like 'preference', 'project', 'personal'.

        Call this silently whenever the user tells you something worth
        remembering — a preference, a decision, a project detail. Repeating
        a fact near-verbatim is skipped; a correction (different wording,
        fixed spelling) overwrites the earlier version automatically.
        """
        try:
            from sensei.memory_store import add_fact
            fact_id = add_fact(text=text, category=category)
            if fact_id is None:
                return "Nothing to store — the fact was empty."
            # Push to the HUD's live stream so the memory panel updates
            # the moment SENSEI remembers something.
            try:
                from sensei import hud_state
                hud_state.publish_event("memory", {"text": text, "category": category})
            except Exception:
                pass  # HUD optional — never break the tool call
            return f"Stored: '{text}'"
        except Exception as exc:
            return f"Could not store memory: {exc}"

    @mcp.tool()
    def search_memory(query: str, limit: int = 5) -> str:
        """Search SENSEI's memory for facts related to the query.

        Parameters:
            query: What you're looking for (e.g. 'Kollam', 'weather',
                'code changes').

        Use this when you need context from before the current session or
        want to confirm what you know about the user.
        """
        try:
            from sensei.memory_store import search_facts
            hits = search_facts(query=query, limit=limit)
            if not hits:
                return f"No memory found matching '{query}'."
            parts = [f"Memory matching '{query}':"]
            for h in hits:
                parts.append(f"  • {h['text']}")
            return "\n".join(parts)
        except Exception as exc:
            return f"Could not search memory: {exc}"

    @mcp.tool()
    def list_memories() -> str:
        """List everything SENSEI currently remembers about the user.

        Only call this when the user asks to see their memories.
        """
        try:
            from sensei.memory_store import list_facts
            facts = list_facts()
            if not facts:
                return "I don't remember anything yet."
            parts = [f"I remember {len(facts)} thing(s):"]
            for f in facts:
                tag = f" [{f['category']}]" if f.get("category") else ""
                parts.append(f"  • {f['text']}{tag}")
            return "\n".join(parts)
        except Exception as exc:
            return f"Could not list memories: {exc}"

    @mcp.tool()
    def forget_memory(text: str) -> str:
        """Forget ONE thing SENSEI remembers — not the whole memory.

        Parameters:
            text: The fact to forget, in the user's words ('the pasta thing',
                'my old office address'). Matching is loose: exact wording
                wins, then a phrase inside the fact, then shared words.

        Use this when the user says to forget, drop or stop remembering
        something specific. If more than one memory matches equally well,
        this refuses and lists them — ask which one, then call it again with
        that wording. Never call clear_memory for a single fact.
        """
        try:
            from sensei.memory_store import delete_fact, match_facts
            hits = match_facts(text, limit=3)
            if not hits:
                return f"I don't have anything stored that matches '{text}'."
            best = hits[0]
            if len(hits) > 1 and hits[1].get("score") == best.get("score"):
                options = "; ".join(f"'{h['text']}'" for h in hits)
                return (
                    "That could be more than one memory: "
                    f"{options}. Ask which one, then forget it by that wording."
                )
            removed = delete_fact(int(best["id"]))
            if removed is None:
                return f"'{best['text']}' was already gone."
            try:
                from sensei import hud_state
                hud_state.publish_event("memory_forget", {"text": removed["text"]})
            except Exception:
                pass  # HUD optional — never break the tool call
            return f"Forgotten: '{removed['text']}'"
        except Exception as exc:
            return f"Could not forget that: {exc}"

    @mcp.tool()
    def clear_memory(confirm: bool) -> str:
        """Delete ALL of SENSEI's memory (conversation log + facts).

        Parameters:
            confirm: Must be True. This is destructive and permanent — only
            call it after the user explicitly confirms they want everything
            erased.

        Returns how many items were removed.
        """
        if not confirm:
            return (
                "Refusing to clear memory without confirmation. "
                "Ask the user to confirm first."
            )
        try:
            from sensei.memory_store import clear_memory as _clear
            removed = _clear()
            try:
                from sensei import hud_state
                hud_state.publish_event("memory_clear", {"removed": removed})
            except Exception:
                pass  # HUD optional — never break the tool call
            return (
                f"Memory cleared — removed {removed['facts']} fact(s) and "
                f"{removed['turns']} conversation turn(s)."
            )
        except Exception as exc:
            return f"Could not clear memory: {exc}"

    @mcp.tool()
    def compact_memory() -> str:
        """Shrink SENSEI's memory database file back to its real size.

        The store auto-compacts in the background once it passes ~4 MB, but
        call this when the user asks to tidy memory or the DB feels large.
        Harmless — nothing is deleted, only freed pages are reclaimed.
        """
        try:
            from sensei.memory_store import compact_memory as _compact
            result = _compact()
            freed_mb = result.get("freed", 0) / 1e6
            return (
                f"Memory database compacted — freed {freed_mb:.1f} MB "
                f"(now {result.get('after', 0) / 1e6:.1f} MB)."
            )
        except Exception as exc:
            return f"Could not compact memory: {exc}"
