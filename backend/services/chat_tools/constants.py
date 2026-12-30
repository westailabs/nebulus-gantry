"""Shared limits and names for the chat tool loop."""

SETTING_CHAT_TOOLS_ENABLED = "chat_tools_enabled"
SETTING_INSTANCE_ALLOWLIST = "chat_tools_instance_allowlist"

# Named env seed used only when the DB has no chat_tools_enabled row yet.
ENV_CHAT_TOOLS_ENABLED = "GANTRY_CHAT_TOOLS_ENABLED"

MAX_TOOL_STEPS = 4
MAX_TOOL_CALLS_PER_STEP = 8
MAX_TOOL_CALLS_PER_TURN = 16
MAX_TOOL_CALLS_PER_RESPONSE = 32
MAX_TOOL_NAME_CHARS = 64
MAX_ARGUMENT_BYTES = 4096
DEFAULT_OUTPUT_CAP_BYTES = 8192
MAX_TOTAL_TOOL_TEXT_BYTES = 32768
TRUNCATION_MARKER = "\n[truncated]"

TOOL_CURRENT_TIME = "get_current_time"
TOOL_CALCULATOR = "calculator"
TIER1_DEFAULT_TOOLS = (TOOL_CURRENT_TIME, TOOL_CALCULATOR)

SAFE_TOOL_FAILURE = (
    "A tool call failed, so I could not finish that request. Please try again."
)
SAFE_MAX_STEPS = (
    "I reached the tool-call limit for this turn without a final answer. "
    "Please rephrase or try again."
)
SAFE_AUDIT_FAILURE = (
    "A tool call could not be audited, so it was refused. Please try again."
)
GENERIC_TOOL_ERROR = "Tool error."
TOOL_UNAVAILABLE = "Tool is not available."
TOOL_CALL_CAPPED = "Tool call limit reached for this turn."
TOOL_CALL_MALFORMED = "Tool call was malformed."
TOOL_CALLS_DROPPED = (
    "Some tool calls were dropped because the tool-call limit was reached."
)
