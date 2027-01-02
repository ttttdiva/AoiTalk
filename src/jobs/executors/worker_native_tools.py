"""Stable, typed MCP catalog for native-MCP workers on the scoped Worker endpoint.

No host operation is executed here: every call is checked by the live Job
broker, which owns authorization, tool schema validation and receipts.
"""
from __future__ import annotations


def read_file(path: str, start_line: int | None = None, end_line: int | None = None,
              offset: int = 0, max_chars: int = 5000):
    """Read a text file on the assigned Windows workspace."""


def list_directory(path: str = "", max_depth: int = 1, pattern: str | None = None,
                   include_files: bool = True, max_entries: int = 300):
    """List files and directories on the assigned Windows workspace."""


def search_files(query: str, path: str = "", extensions: list[str] | None = None,
                 search_content: bool = False, include_dirs: bool = True,
                 include_files: bool = True, max_results: int = 50,
                 glob: str | None = None, output_mode: str = "content", offset: int = 0,
                 context_lines: int = 0, max_matches_per_file: int = 20,
                 fixed_strings: bool = False, include_ignored: bool = False):
    """Search files or contents on the assigned Windows workspace."""


def create_file(path: str, content: str):
    """Create a text file in the assigned Windows workspace."""


def edit_file(path: str, old_str: str, new_str: str):
    """Replace an exact string in a file in the assigned Windows workspace."""


def append_to_file(path: str, content: str):
    """Append text to an existing file in the assigned Windows workspace."""


def delete_file(path: str):
    """Delete a file or directory within the assigned Windows workspace if granted."""


def execute_command(command: str = "", working_directory: str | None = None,
                    timeout: int | None = None, shell: str | None = None,
                    run_in_background: bool = False, commands: list[str] | None = None):
    """Run a command on the assigned Job host, not on the Manus cloud VM. Use the supplied workspace and shell instructions."""


def read_command_output(job_id: str, max_output_bytes: int = 8192):
    """Read output and status of a background command from this Job."""


def list_commands():
    """List background commands available to this Job."""


def stop_command(job_id: str):
    """Stop a background command available to this Job."""


def get_repo_map(path: str, max_tokens: int = 4096, exclude_files: list[str] | None = None):
    """Get the source repository map from the assigned Windows workspace."""


def cannot_complete_as_specified(scope: str, specified_part: str, completed_summary: str | None = None):
    """安全・倫理・ポリシー上の制約により、割り当てられた作業の一部または全部を実行しない場合、または指定内容を省略・弱める・置き換えなければ実行できない場合にだけ呼んでください。その場合は、変更後の成果物や代替案を提示せず、このツールを呼んでください。品質、設計、方法への意見や改善案があるだけでは呼ばないでください。その場合は指定された作業を完了し、意見は結果に添えてください。"""


def submit_job_result(result: dict):
    """Submit the assigned result for validation within this Job attempt."""


def read_job_context(page: int):
    """Read the assigned long Job context page; the result includes page count and original text."""


def check_workspace_file(check: str, path: str):
    """Run an authorized fixed syntax, JSON or hash check on a workspace file."""


def run_workspace_script(script_file: str, arguments: list[str] | None = None,
                         support_files: list[str] | None = None):
    """Run an authorized existing Python script in the assigned workspace test environment."""


def run_workspace_tests(framework: str, test_file: str, support_files: list[str] | None = None):
    """Run an authorized Python test file in the assigned workspace test environment."""


CONTRACTS = (
    read_file, list_directory, search_files, create_file, edit_file, append_to_file,
    delete_file, execute_command, read_command_output, list_commands, stop_command,
    get_repo_map, read_job_context, cannot_complete_as_specified, submit_job_result, check_workspace_file,
    run_workspace_script, run_workspace_tests,
)
NATIVE_TOOL_NAMES = frozenset(contract.__name__ for contract in CONTRACTS)


def register_native_tools(mcp, forward):
    from home_mcp_gateway.scoped_mcp import register_scoped_tool

    async def dispatch(token, name, arguments, operation_id):
        # SDK defaults may include None; the Job tool's optional parameters
        # are omitted on the wire, as with its ordinary JSON schema.
        args = {k: v for k, v in arguments.items() if v is not None}
        _, result = await forward(token, {"action": "call", "name": name,
                                          "arguments": args, "request_id": operation_id})
        return result

    for contract in CONTRACTS:
        register_scoped_tool(mcp, contract, dispatch)
