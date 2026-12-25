"""Run every test as if outside an agent session: ftask derives its actor label from these (cli.derived_actor), and a
test run started from inside Claude Code or Codex would otherwise see '<folder>/claude#xxxx' and an extra stderr note."""
import os

for _k in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "TMUX", "TMUX_PANE"):
    os.environ.pop(_k, None)

# The suite's tasks mark the agents' own work with an "Agent: ..." title as well as the default project, key part and
# marker (settings.py). test_settings.py checks the defaults themselves with this cleared.
os.environ["FTASK_AGENT_TITLE_PREFIX"] = "Agent:"
for _k in ("FTASK_AGENT_PROJECT", "FTASK_AGENT_KEY_PART", "FTASK_AGENT_MARKER", "FTASK_DEFAULT_LINE", "FTASK_UNATTENDED_ACTORS"):
    os.environ.pop(_k, None)

# The clock-change cases (budget week, quiet hours, call windows) are written for one zone that has summer time.
# test_settings.py checks the timezone setting itself.
os.environ["FTASK_TIMEZONE"] = "Europe/London"
