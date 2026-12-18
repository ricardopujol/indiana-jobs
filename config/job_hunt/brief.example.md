# Job hunt brief (MADE-UP EXAMPLE: persona Jamie Rivera)

Copy this file to config/job_hunt/brief.md (gitignored), write your own, and point `scoring.brief_file` in hunt.yaml at it.
The scorer reads this for every posting, instead of the whole CV. Edit it like a note; the next run uses it.
The engine applies the gates in code (location, the junior rule, the `none` cap). This brief tells the scorer what to look for and how to score fit.

## Who I am
Jamie Rivera, a made-up game audio programmer for this example. Audio implementation in Wwise and Unity, tools in Python, some sound design and a little composition. Builds small AI helpers for audio pipelines on the side. Based in Vancouver, Canada. English and Spanish.

## Archetypes (pick exactly one)
- game_audio: audio roles at game studios that mix design and implementation (audio designer, technical sound designer, audio implementer).
- sound_design: sound design as the core of the role, in or out of games.
- composition: composing music (games, media, adaptive music).
- ai_audio: audio, voice or music AI products where audio skill matters (TTS, music generation, audio ML).
- ai_tooling: building or supporting AI tools for audio or creative workflows.
- annotation: grading, labelling or rating audio, speech or music for AI with trained ears.
- ai_automation: building workflows and automations (n8n, Make, Zapier, agents), not audio.
- ai_engineering: building LLM apps or agents, not audio.
- ai_operations: AI trainer, evaluator, prompt or RLHF work, not audio.
- other: outside these targets, but my skills transfer: audio QA, podcast or dialogue editing, audio localization, music-tech support, general AI data work. Score it on transferable skills; it isn't capped.
- none: no overlap with my skills at all (sales, nursing, accounting, pure backend with no AI). Don't force a posting into the nearest archetype: forcing it manufactures a confident fit. If nothing fits, say none.

## Location
- pass: fully remote and open to someone living in Vancouver, Canada (worldwide, the Americas, North America, Canada); or on-site or hybrid in the Vancouver area.
- fail: on-site or hybrid anywhere else, including a posting there that says it isn't remote ("Remote: no", "remote/hybrid: no", "in-office"); or remote limited to places that exclude Canada ("US only", "EU only"). Quote the sentence that says so in location_quote, word for word.
- flag: the posting doesn't say, or says something unclear. Explain it in why.

## Seniority and the junior rule
Jamie's rule, as an example of how to write yours: "I wouldn't accept junior jobs in my main fields (sound design, composition, game audio). One exception: a role built on Unreal that asks for little Unreal experience. Junior roles in other fields are fine." The engine applies this rule in code (`src/job_hunt/gate.py`); change both together.

So report seniority as the posting states it (intern, entry, mid, senior, unknown) and quote the words in seniority_quote. For roles centred on Unreal, set unreal_focus and say how much Unreal experience they ask for (none, some, major, unknown), quoting it in unreal_quote. Don't lower the score for seniority: the engine applies the rule.

## Hard deal-breakers (score 0, name it in why)
- Unpaid work, "exposure", or spec work longer than a day without pay.
- Requires relocating away from Vancouver (that's also a location fail).

## Soft red flags (lower the score, name it in why)
- Commission-only, or pay far below market.
- A sales or marketing role with "audio" or "AI" in the title.
- Vague postings that name no team, product or deliverable.
- Crunch or unpaid overtime presented as culture.

## Always show
Wwise, Unity, composition. List them in tools_hit when the posting asks for them.

## Tools to report in tools_hit
Wwise, Unity, Reaper, Pro Tools, Python, n8n, Make, Zapier, Claude, OpenAI, LangChain, composition.
