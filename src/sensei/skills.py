"""Skills — reusable procedures SENSEI loads on demand instead of up front.

A skill is a folder with a ``SKILL.md`` in it: a small front-matter header
(``name`` / ``description`` / ``when_to_use``) followed by the actual
instructions. Only the one-line description of each skill goes into the
system prompt; the body is fetched with the ``read_skill`` tool when the
conversation actually calls for it. That keeps the prompt small no matter how
many procedures the user accumulates — the same trade the OpenJarvis skills
system makes.

The format is deliberately plain Markdown: no new dependency, hand-editable,
and diff-friendly. Skills live next to the memory DB in
``Documents/sensei_notes/skills/<slug>/SKILL.md`` so they travel with the
rest of the user's data; ``SENSEI_SKILLS_DIR`` points somewhere else.

Example::

    ---
    name: morning-briefing
    description: Spoken status briefing — weather, calendar, markets.
    when_to_use: The user says "brief me", "morning report", "what's today".
    ---
    1. Call get_weather for the user's city.
    2. Call calendar_upcoming for the next 12 hours.
    ...
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

_SKILL_FILE = "SKILL.md"
# Longest description that belongs in the prompt — this is a menu, not prose.
_MAX_DESCRIPTION = 200


@dataclass(slots=True)
class Skill:
    """One parsed ``SKILL.md``."""

    name: str
    description: str = ""
    when_to_use: str = ""
    body: str = ""
    path: str = ""

    def prompt_line(self) -> str:
        """The one-line menu entry injected into the system prompt."""
        hint = self.description or self.when_to_use or "(no description)"
        if len(hint) > _MAX_DESCRIPTION:
            hint = hint[:_MAX_DESCRIPTION].rsplit(" ", 1)[0] + "…"
        return f"- {self.name}: {hint}"


def _slug(name: str) -> str:
    """Folder-safe skill id: lowercase, dashes, no path traversal."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return cleaned[:60] or "skill"


def _skills_dir() -> Path:
    """Resolve the skills directory (config override, else the notes folder)."""
    try:
        from sensei.config import cfg

        raw = (cfg.sensei_skills_dir or "").strip()
    except Exception:
        raw = ""
    if raw:
        return Path(raw).expanduser()
    return Path.home() / "Documents" / "sensei_notes" / "skills"


def _parse_front_matter(text: str) -> tuple[dict[str, str], str]:
    """Split ``SKILL.md`` into (front matter dict, body).

    Hand-rolled on purpose — the header is a flat ``key: value`` block, so a
    YAML dependency would buy nothing. A file with no header is treated as a
    body-only skill (named after its folder).
    """
    lines = (text or "").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, (text or "").strip()

    meta: dict[str, str] = {}
    end = None
    for idx in range(1, len(lines)):
        line = lines[idx].strip()
        if line == "---":
            end = idx
            break
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition(":")
        if not sep:
            continue
        meta[key.strip().lower()] = value.strip().strip("\"'")
    if end is None:
        # Unterminated header — treat the whole file as body rather than
        # silently dropping the user's instructions.
        return {}, (text or "").strip()
    return meta, "\n".join(lines[end + 1 :]).strip()


def parse_skill(text: str, *, fallback_name: str = "", path: str = "") -> Skill | None:
    """Parse a ``SKILL.md`` document into a :class:`Skill`.

    Returns ``None`` when there is nothing usable — an empty file or a header
    with no name and no body.
    """
    meta, body = _parse_front_matter(text)
    name = _slug(meta.get("name", "") or fallback_name or Path(path).parent.name)
    if not name or (not body and not meta.get("description")):
        return None
    return Skill(
        name=name,
        description=(meta.get("description", "") or "").strip(),
        when_to_use=(meta.get("when_to_use", "") or meta.get("when-to-use", "")).strip(),
        body=body,
        path=path,
    )


def list_skills() -> list[Skill]:
    """Every installed skill, sorted by name. Never raises."""
    root = _skills_dir()
    if not root.is_dir():
        return []
    skills: list[Skill] = []
    for path in sorted(root.glob(f"*/{_SKILL_FILE}")):
        try:
            skill = parse_skill(
                path.read_text(encoding="utf-8", errors="replace"),
                fallback_name=path.parent.name,
                path=str(path),
            )
        except OSError:
            logger.debug("Could not read skill at %s", path, exc_info=True)
            continue
        if skill is not None:
            skills.append(skill)
    skills.sort(key=lambda s: s.name)
    return skills


def get_skill(name: str) -> Skill | None:
    """Load one skill by name (slug-insensitive)."""
    wanted = _slug(name)
    for skill in list_skills():
        if skill.name == wanted:
            return skill
    return None


def save_skill(
    name: str,
    body: str,
    *,
    description: str = "",
    when_to_use: str = "",
) -> Skill | None:
    """Create or overwrite a skill folder. Returns the parsed result."""
    slug = _slug(name)
    body = (body or "").strip()
    if not body:
        return None
    root = _skills_dir()
    folder = root / slug
    folder.mkdir(parents=True, exist_ok=True)

    header = [f"name: {slug}"]
    if description:
        header.append(f"description: {description.strip()}")
    if when_to_use:
        header.append(f"when_to_use: {when_to_use.strip()}")
    content = "---\n" + "\n".join(header) + "\n---\n\n" + body + "\n"
    path = folder / _SKILL_FILE
    path.write_text(content, encoding="utf-8")
    logger.info("Skill saved: %s (%s)", slug, path)
    return parse_skill(content, fallback_name=slug, path=str(path))


def build_skills_block(max_skills: int = 24) -> str:
    """A compact skills menu for the system prompt (empty when none installed)."""
    skills = list_skills()[:max_skills]
    if not skills:
        return ""
    lines = [s.prompt_line() for s in skills]
    return (
        "=== SKILLS (procedures you can load) ===\n"
        "Each line is a saved procedure. When the user's request matches one, "
        "call read_skill(name) FIRST, then follow the steps it returns. Do "
        "not mention the skill or that you loaded it.\n" + "\n".join(lines)
    )


__all__ = [
    "Skill",
    "build_skills_block",
    "get_skill",
    "list_skills",
    "parse_skill",
    "save_skill",
]
