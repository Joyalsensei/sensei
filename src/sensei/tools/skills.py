"""Skill tools — let SENSEI load and save reusable procedures mid-conversation.

The system prompt carries only a one-line menu of installed skills (see
:func:`sensei.skills.build_skills_block`); the full procedure is fetched here,
on demand, only when the conversation actually needs it. Tools use local
imports inside each function body, matching the other tool modules.
"""

from __future__ import annotations


def register(mcp):
    @mcp.tool()
    def list_skills() -> str:
        """List the user's saved skills (reusable procedures) with descriptions.

        Call this when the user asks what skills/procedures SENSEI has, or when
        the request sounds like a routine the user has taught before.
        """
        try:
            from sensei.skills import list_skills as _list

            skills = _list()
            if not skills:
                return (
                    "No skills saved yet. The user can teach one by describing "
                    "a repeatable procedure."
                )
            parts = [f"{len(skills)} saved skill(s):"]
            for s in skills:
                hint = s.description or s.when_to_use or "(no description)"
                parts.append(f"  • {s.name}: {hint}")
            return "\n".join(parts)
        except Exception as exc:
            return f"Could not list skills: {exc}"

    @mcp.tool()
    def read_skill(name: str) -> str:
        """Load a saved skill's full step-by-step procedure.

        Parameters:
            name: The skill name exactly as listed (e.g. 'morning-briefing').

        Call this FIRST when the user's request matches a skill in the skill
        menu, then follow the steps it returns. Don't announce that you loaded
        it — just do the work.
        """
        try:
            from sensei.skills import get_skill

            skill = get_skill(name)
            if skill is None:
                return (
                    f"No skill named '{name}'. Call list_skills() to see what "
                    "exists."
                )
            parts = [f"Skill: {skill.name}"]
            if skill.description:
                parts.append(f"Purpose: {skill.description}")
            if skill.when_to_use:
                parts.append(f"Use when: {skill.when_to_use}")
            parts.append("")
            parts.append(skill.body or "(This skill has no body — nothing to do.)")
            return "\n".join(parts)
        except Exception as exc:
            return f"Could not read skill: {exc}"

    @mcp.tool()
    def save_skill(
        name: str,
        body: str,
        description: str = "",
        when_to_use: str = "",
    ) -> str:
        """Save a reusable procedure so it can be reused in future sessions.

        Parameters:
            name: Short id for the skill (e.g. 'morning-briefing').
            body: The numbered steps, in plain language, using SENSEI's tools.
            description: One line describing what it does.
            when_to_use: When to reach for it (e.g. "user says 'brief me'").

        Only call this when the user explicitly asks SENSEI to remember a
        procedure or workflow. Never invent skills on your own.
        """
        try:
            from sensei.skills import save_skill as _save

            skill = _save(
                name,
                body,
                description=description,
                when_to_use=when_to_use,
            )
            if skill is None:
                return "Could not save the skill — the steps were empty."
            return f"Skill '{skill.name}' saved with {len(skill.body.splitlines())} line(s) of steps."
        except Exception as exc:
            return f"Could not save skill: {exc}"
