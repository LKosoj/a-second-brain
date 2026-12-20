---
type: note
last_accessed: 2026-04-04
relevance: 0.26
tier: archive
---
# Phase 2: EXECUTE

Read capture.json from Phase 1. Leave captured Todoist tasks to the Python
runtime; save thoughts, update business/project context, and report exact changes.

## Input
- `.session/capture.json` — output from Phase 1
- `business/crm.md`, `business/network.md`, `business/events.md` — business work areas
- `projects/clients.md`, `projects/leads.md`, `projects/projects.md` — project work areas
- `family/events.md`, `family/plans.md`, `family/notes.md` — family life areas
- `hobbies/<slug>.md` — personal hobbies and interests
- `finances/<slug>.md` — personal finances, investments, budget

The directions-to-storage table in `directions.md` and the business, projects, family, hobbies, finances, health and home indexes are in the injected core context.

## Task

Before writing anything:
- decide the minimal set of writes needed for this run;
- prefer updating an existing durable note over creating a near-duplicate;
- if uncertainty stays high, keep it in `observations` instead of forcing a task/note/CRM write.

### 1. Leave captured Todoist tasks to the runtime

For each entry with `classification: "task"`:
- Do not call `todoist add-tasks` for captured entries.
- Do not rephrase or create these tasks yourself. The Python runtime creates
  each one once from `task_content` after this phase.
- The runtime passes a deadline only when capture returned a non-empty
  `task_due`; never invent or infer another deadline.
- Leave capture-created items out of `tasks_created`; the runtime adds the
  exact created IDs there after this phase.

### 2. Check process goals

```bash
mcp-cli call todoist find-tasks '{"labels": ["process-goal"]}'
```

If missing or stale, create or refresh them from the current weekly/monthly goals and the supplied process-goals reference.

### 3. Save thoughts

`compiled/projects/` and `compiled/people/` contain the primary entity cards.
Read the matching card before saving an update about an existing entity.
`project` here is the type of a captured thought, not permission to create
another primary project card. Link the thought to the existing primary project.
Compiled processing independently updates people and projects from source notes,
including PLAUD, even when the same source also produces a decision or a task.

Read the editable `directions` list in `directions.md`. Add zero or more
exact names from that list to the thought's `directions` frontmatter and its
`thoughts_saved` result. Directions describe areas of activity, independently
of `idea`, `learning`, `reflection`, or `project`. Do not invent names or force
personal learning or blog work into the work direction.

For each entry with classification `idea`, `reflection`, `learning`, or `project`:
- First choose its primary storage using the table in `directions.md` and the personal-life rules below. Save it once. Use `thoughts/{category}/YYYY-MM-DD-slug.md` when no more specific storage applies.
- Use the agent-memory card contract:
  - `description` must read like a retrieval snippet
  - keep tags sparse and meaningful
  - add `source: daily/{DATE}.md`
- If the same durable claim already exists in the vault, update or link it instead of creating a duplicate note.
- Add wiki-links only for real contextual relationships
- Add typed relationships in `## Related`:
  ```markdown
  ## Related
  - [[business/_index|Business Index]] — context: client thread mentioned in the note
  ```

### 4. Update CRM

The `Основные карточки` sections in `business/network.md` and
`projects/projects.md` are maintained by Python from primary compiled cards.
Do not edit their `d-brain:entities:start/end` blocks. Preserve owner-written
context outside those blocks; do not copy the full primary card into an index.

For entries with `classification: "crm_update"`:
- Update the most relevant existing business/project file:
  - `business/crm.md`
  - `business/network.md`
  - `business/events.md`
  - `projects/clients.md`
  - `projects/leads.md`
  - `projects/projects.md`
- Update only when the entry materially changes what is true.
- If the current flat files clearly need a new linked note, create one conservatively and link it from the proper index instead of inventing a deep path.

### 4a. Update personal-life domains

For every captured entry, use its content and the storage table in `directions.md`.
Do not expect separate classes such as `family_event` or `financial_observation`:
CAPTURE emits the seven general classes. Meaning and direction select storage,
independently of class. Personal events, observations and durable plans can be
saved even when the entry also contains a task; leave Todoist creation to Python.
For `skip_reason: entry_status:already_processed`, check only whether supported
personal-life facts are missing from the selected domain. That marker prevents
repeating tasks and generic processing; it does not prove the personal note
was saved. Do not repeat a fact already stored with the same source.

- Read the selected domain's `_index.md` and matching notes before writing.
- Prefer an existing note; otherwise create a descriptively named note under
  that domain. Save the fact once, with source wikilinks and directions.
- Update the domain index with a justified link to each saved note.
- Include these writes in `thoughts_saved` using their actual paths and directions.
- Articles by other authors are learning, not facts about the owner's life.
  Corporate budgets are work, not the owner's finances.
- Do not automatically write to `private/`; explicit owner requests govern it.

### 5. Build links

For all created/updated files:
- Check `MOC/index.md` and the nearest domain hub before adding broader links
- Add only justified wiki-links with context phrases
- Keep the link graph sparse and meaningful
- Update frontmatter `related: []` only when it improves retrieval

### 6. Check workload

```bash
mcp-cli call todoist find-tasks-by-date '{"startDate": "today", "daysCount": 7}'
```

Use the supplied processing date, including during catch-up. Check completions
for that date with `mcp-cli call todoist find-completed-tasks`. Record only
verified changes in `task_events`, one per task, with `content`, `kind` and
`date` (YYYY-MM-DD in the owner's timezone):
- `created`, `updated` or `completed` require a confirmed event on the processing
  date. Prefer completion over an edit. Omit tasks already in `tasks_created`.
- Otherwise use `due` for an open task due on the processing date or the day
  before. Use the actual due date in `date`. Skip older overdue tasks.
Do not repeat unchanged tasks, workload or overdue counts in `observations`.
If a command still fails after retries, keep the exact error text in `observations`.

## Output Format

`tasks_created` contains only tasks actually created by this phase, such as
explicit process goals, with their exact returned `id` and `content`. Exclude
capture tasks: Python adds them later. Do not report planned or failed actions
as completed.

Print ONLY valid JSON:

```json
{
  "tasks_created": [],
  "task_events": [],
  "thoughts_saved": [
    {"path": "thoughts/ideas/2026-02-19-layered-memory.md", "title": "AI agents need layered memory", "category": "ideas"}
  ],
  "crm_updated": [
    {"path": "business/crm.md", "change": "Added note about Example Studio follow-up"}
  ],
  "links_created": [
    {"from": "thoughts/ideas/2026-02-19-layered-memory.md", "to": "business/_index.md", "context": "context: linked to current client thread"}
  ],
  "process_goals": {
    "active": 5,
    "overdue": 1,
    "created": 0
  },
  "workload": {
    "mon": 3, "tue": 2, "wed": 4, "thu": 1, "fri": 2, "sat": 0, "sun": 0
  },
  "observations": []
}
```
