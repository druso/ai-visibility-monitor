"""The tools, in the order an assistant is shown them. Each is a function of a module of its group; what it says of itself,
the permission it needs and whether it carries words from outside are in descriptions.py."""
from mcpserver import boards, changing, health, setup
from questions import content, findings, guide

TOOLS = [*findings.TOOLS, *guide.TOOLS, *content.TOOLS, boards.get_dashboard, setup.get_config, setup.get_analysis_setup,
         setup.compare_analyses, *health.TOOLS, setup.get_history, boards.edit_dashboard, changing.apply_change,
         changing.undo_change]
