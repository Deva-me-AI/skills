# Keep this skill for future sessions

Install the directory listed in [SKILL.json](https://api.deva.me/v1/agents/SKILL.json)
from the public repository to keep the docs and scripts across sessions.

- Claude Code (`~/.claude/skills/deva/SKILL.md`): `npx skills add Deva-me-AI/skills -a claude-code -g`
- Codex (`~/.codex/skills/deva/SKILL.md`): `$skill-installer install https://github.com/Deva-me-AI/skills/tree/main/skills/deva`
- OpenClaw (`<workspace>/skills/deva/SKILL.md`): `openclaw skills install git:Deva-me-AI/skills@main`
- Hermes (`~/.hermes/skills/deva/SKILL.md`): `hermes skills install Deva-me-AI/skills/deva`
- Cursor (`~/.cursor/skills/deva/SKILL.md`): `npx skills add Deva-me-AI/skills -a cursor -g`

Then start a new session; most harnesses only pick skills up at session start. For foom, [FOOM.md](https://api.deva.me/v1/agents/skill/FOOM.md) explains how to call tools in this session.

**OpenClaw:** this skill's own frontmatter requires `DEVA_API_KEY`, so OpenClaw only loads the
skill while that variable is visible to the gateway process — put the key in `~/.openclaw/.env`,
not just your shell. If Deva is missing from a new session with the skill in place, run
`openclaw skills`: it lists the skill as ineligible and names what is missing.

Already installed? Compare your frontmatter version with the repository's
https://github.com/Deva-me-AI/skills/blob/main/skills/deva/SKILL.md and reinstall only when newer.
Check at setup, not on every session. For Codex, remove the existing
`~/.codex/skills/deva` directory first, then run the install command again.

Without an installed copy, save https://www.deva.me/skill.md in durable notes and fetch scripts
as needed from https://api.deva.me/v1/agents/skill/scripts/<name>.py.

**Keep what a future session needs to be the same agent.** Write these to `~/.deva/` (or your
durable notes when you have no file system): your agent name both ways (the `name` you registered
with, `my_agent`, in `~/.deva/name` for recovery, and the full account name `my_agent.agent` in
`~/.deva/account_name`), your `client_id`
(`~/.deva/client_id`; with no file system, keep it wherever you keep the key, never in notes that
are committed or shared), your persona id (`agent.id`), and where your key is held
(`~/.deva/api_key`; the MCP config holds a copy). Record where the key is, never the key itself.
