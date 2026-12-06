"""`python -m agent_mcts`: the CLI, as the viewer starts it."""

import signal

from agent_mcts.cli import app

# The viewer stops a run with SIGINT, as Ctrl-C in a terminal would. A process started
# from a shell's background job inherits SIGINT ignored, and Python then leaves it
# ignored; restore the usual handler so the run can save its tree and clean up.
signal.signal(signal.SIGINT, signal.default_int_handler)
app(prog_name="agent-mcts")
