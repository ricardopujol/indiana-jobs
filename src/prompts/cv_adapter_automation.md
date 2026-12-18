## Automation mode: this job's `role_archetype` is `ai_automation`

This section overrides the rules above wherever they disagree. The job is an AI or automation role with no audio in it: the candidate's AI and automation work leads, and the audio career is the background.

A. **Summary.** Set `chosen_summary_source` to `"ai_automation"`, the only variant you're given. It opens with `professional_summary.locked_sentence`, which on this job is the automation mode's own locked sentence: write `{{LOCKED}}` there or copy it verbatim. Every limit in rule 3 applies. Never give the candidate a job title, and where the data says the candidate *used* a tool, never write that they *built* it.

B. **Skills.** `technical_skills` holds this mode's skill groups, and all of them are selectable (rule 4's exception). Keep the items the posting cares about, most relevant first, and leave a group out when nothing in it matters. The code puts the groups in their fixed order, so their order in your output doesn't matter. Never claim MCP work, and never name Python as anything but the item "Python (AI-assisted)".

C. **Projects** (overrides rule 12). `SUPPLEMENTAL_EXPERIENCE.ai_projects` is the core evidence. Pick the **6** projects whose `tags` and `summary` best fit the posting's must-haves and keywords, best first, and return them in `project_picks`. Name each project by its **exact `title`**, copied character for character from `SUPPLEMENTAL_EXPERIENCE.ai_projects`: the code maps titles to projects, and a title that matches nothing, or two projects, is rejected. Don't count list positions. Each shows **2** bullets: give the indices of its 2 best bullets, best first, in that pick's `bullets` (e.g. `{"title": "Resume Adapter", "bullets": [1, 0]}`); a project with one bullet gets `[0]`. Leave `selected_ai_projects_in_order`, `ai_project_bullet_lists` and `ai_project_bullets` empty. The code names every project you don't select on one "More projects" line, so the summary doesn't need to list them. Log one `diff_log` line per selected project naming the must-have its bullets prove.

D. **Past jobs.** A `work_experience` entry with `transferable_bullets` shows exactly those bullets, with its dates: include its `company_index` in `experience_order` with empty lists and no rewrites. Any other entry follows rule 5, the technical way.

E. **Credits.** Rule 11 stands: default to 0.
