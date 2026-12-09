# Demo video — shot list

A ~3½ minute recording that shows the system honestly: what it does, what it
says when it can't, and what it refuses to do.

I can't record this — it needs your screen, your voice and your phone. What's
below is everything else: exact commands, what to say, what to have open, and
the order that survives a bad quota day.

---

## Before you hit record (10 minutes)

1. **Restart the laptop side** so the dashboard is running current code:

   ```bash
   uv run sensei-agent console
   ```

   Leave it running. This also serves the HUD on <http://127.0.0.1:8090>.
2. **Phone:** install build **0.32.0**, tap **Key**, paste a key, **Sync** to the
   laptop's tailnet address, then `uv run sensei-agent pair-code` and enter the
   six digits. Confirm the chip reads `PC` and the status line reports the tool
   count.
3. **Enable accessibility for the phone** (Settings → Accessibility → SENSEI) if
   you're showing recipes.
4. **Seed two facts** so personality and questions have something to work with:

   > "Remember that the quarterly report is due Friday, and that I take my coffee black."

5. Open a terminal at a readable font size, the HUD full-screen, and the phone
   mirrored if you have a tool for it.
6. Close Slack/notifications. Mute the phone's non-SENSEI alerts.

---

## Shot 1 — Cold open, 0:00–0:25

**Screen:** the HUD orb, idle.

**Say (voice-over, or on camera):**

> "This is SENSEI. Not a chatbot with a microphone — a voice assistant that runs
> on my laptop, has its own memory, and lives on my phone too. Everything you're
> about to see is local except the model calls."

**Show:** press **Caps Lock** once. Orb goes green. Say:

> "Hey, what's my day look like?"

Let her morning-briefing answer play fully. **Do not cut the latency** — the
first-audio delay is the honest part.

---

## Shot 2 — Personality, 0:25–0:55

**Goal:** the tone changes with the hour, and it's not a support bot.

Ask three things in a row, same session:

1. "What time is it?"
2. "How's the weather?"
3. "Remind me to call the bank at 4."

**What to point out:** answers are one or two sentences, no "Certainly!", the
tool never gets named out loud, and she uses *your* words.

**Optional B-roll:** open `src/sensei/persona.py` and show the band table, then
say "same character, different hour — 7 am is brisk, 11 pm is two sentences and
goodnight."

---

## Shot 3 — It acts, 0:55–1:30

> "Open YouTube and search for lo-fi beats."

Show the browser tabs actually opening. Then:

> "Take a screenshot and put it on my desktop."

Show the file. Then:

> "Lock the workstation."

(Record this last — it's funnier when it ends the shot.)

**Point out:** the brief natural heads-up before a visible action, never the
tool name.

---

## Shot 4 — It survives, 1:30–2:00

**Goal:** the fallback ladder, shown from the transcript rather than promised.

Split-screen or cut to the console log and say:

> "Free tiers run out. The interesting part isn't that it works when they do —
> it's that it keeps working when they don't."

Show the guard's log lines:

```
gemini-3.6-flash: quota exhausted, cooling 60s
rotating to gemini-3.5-flash
```

If the quota is healthy on recording day, say so plainly instead of faking a
429: "today the primary answered first try; the rotation below it is logged
here." Honesty reads better than a staged failure.

---

## Shot 5 — The phone, 2:00–2:45

Pick up the phone, don't mirror it — the point is it's a phone.

1. **Own brain:** put the laptop to sleep (or turn Wi-Fi off on the laptop) and
   ask "What's on my calendar?" She answers from the phone and *says* the laptop
   is unreachable rather than claiming she opened something.
2. **Same memory:** wake the laptop, tap **Sync**, then ask the phone "what do
   you remember about the report?" The fact you told the laptop should be there.
3. **Laptop tools:** with the laptop awake, say "take a screenshot on the PC."
   Chip says `PC`, screenshot appears on the laptop.

---

## Shot 6 — She speaks first, 2:45–3:10

Lock the phone, wait, unlock it. The question notification appears:

> "You told me: the quarterly report is due Friday. How's that going?"

**Point out the restraint:** twice a day at most, four hours apart, silent at
night, silent after two ignored. Then say "stop asking me things when I unlock"
and show it turning off.

---

## Shot 7 — Recipes, not autonomy, 3:10–3:35

**This is the judgement shot.** Say:

> "The obvious next step is letting an AI tap through your apps. I didn't do
> that. These are recorded recipes — a fixed list of taps the model can choose
> between but can never write."

Run it:

> "Message Mum that I'll be late."

She asks for a yes before sending. Say **"yes"** and let it complete. Then show
`assets/recipes.json` for two seconds — the step list is right there.

**Say the limit out loud:** "a renamed button breaks the recipe, and it tells me
which step it couldn't find instead of tapping something nearby."

---

## Shot 8 — Close, 3:35–3:50

Cut back to the orb. Say:

> "64 tools on the laptop, 30 on the phone, one memory between them, and no paid
> tier required. The code, the architecture diagrams and an honest status file
> are all in the repo."

End on the orb turning from thinking to idle.

---

## Checklist while recording

- [ ] Every claim on screen is something the viewer can see happen
- [ ] No tool names spoken by her (check the transcript)
- [ ] Phone shot includes one honest failure ("laptop unreachable")
- [ ] Recipe shot includes the confirmation prompt
- [ ] Nothing showing real personal data you don't want public — use the seeded
      facts, clear the memory DB first if needed
- [ ] Total runtime under 4 minutes; cut every pause longer than 2 s in editing
      (keep the *first* latency, cut the rest)

## If something breaks on camera

Keep it. The fixes are more interesting than a clean run:

- Quota exhausted → she says so in character; cut to the log showing the rotation.
- Laptop asleep → she says the tool needs the PC. That's the intended behaviour.
- Recipe can't find a label → she names the step. That's the safety property.

Re-record only if the failure is a crash, a wrong claim about what she did, or
audio that can't be used.
