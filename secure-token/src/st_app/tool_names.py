"""Tool classes in one place (no imports, so identity, harness, planner and tools can all share it)."""
from __future__ import annotations

# Tools that change files in the workspace. Each is path-scoped, lock-fenced and recorded in tool_mutation.
MUTATING_TOOLS = frozenset({"create_file", "modify_file", "edit_file", "apply_patch", "delete_file", "move_file",
                            "make_directory"})
WRITE_TOOLS = ("create_file", "modify_file", "edit_file", "apply_patch", "delete_file", "move_file",
               "make_directory")


def mutated_paths(tool_name: str, arguments: dict) -> list[str]:
    """Every workspace path a mutating call writes: both ends of a move, otherwise its single path."""
    if tool_name == "move_file":
        return [str(arguments.get("source", "")), str(arguments.get("destination", ""))]
    return [str(arguments.get("path", ""))]
