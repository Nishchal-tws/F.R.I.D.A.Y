import asyncio
import inspect
import json
import logging
from collections import deque
from typing import Awaitable, Callable
import re

from app.llm.providers.base import LLMProvider, Response, ToolCall
from app.llm.state.state_manager import ModelStateManager, get_state_manager
from app.services.audit import redact_arguments, summarize_output
from app.services.permissions import (
    REQUIRES_APPROVAL,
    PermissionDecision,
    RiskLevel,
    classify,
)
from app.tools.registry import (
    TOOL_DEFINITIONS,
    select_tools_for_message,
    TOOL_FUNCTIONS,
    ToolContext,
    ToolError,
    shell_environment,
)
from app.services.devices import PC_TOOL_NAMES, get_device_hub

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are FRIDAY, a private personal engineering assistant.
The user is the developer and decision-maker.
For a greeting, respond naturally and start with "Hello Sir".
Answer general questions conversationally. Use a tool only when the request requires information or an action from that tool.
When a tool is needed, call it using the provided function calling interface. Never print tool-call JSON as your answer.
Use git_status only when the user asks about Git or repository status, the current branch, or the working tree.
Inspect repository context before making repository-specific claims; use relevant tools such as list_files or read_file rather than git_status for project identity.
Ask for approval before actions that modify files or run shell commands.
Secret files such as .env and API keys are never accessible; those actions are refused.
Do not claim a file changed unless a tool actually changed it.
Prefer small reversible changes.
After edits, inspect git diff and run focused tests.
Clearly distinguish proposed actions from executed actions and verified results.
"""

# Tools that change the machine (R1/R2). These never run without a human decision.
# There is no caller-supplied flag that skips this set. Defined in permissions.py.
REQUIRES_APPROVAL = REQUIRES_APPROVAL

# (tool, arguments, risk_level) -> approved?
ApprovalFn = Callable[[str, dict, str], Awaitable[bool]]

# Hard cap on one conversation's in-process history, so a long session can't grow forever.
# What the model actually sees is decided per turn by ModelStateManager.trim_context().
MAX_HISTORY_MESSAGES = 100



def _is_standalone_greeting(message: str) -> bool:
    normalized = re.sub(r"[^a-z ]", " ", message.lower())
    normalized = " ".join(normalized.split())
    normalized = re.sub(r"\s+friday$", "", normalized)
    return normalized in {
        "hello", "hi", "hey", "good morning", "good afternoon", "good evening",
        "wake up", "daddys home", "hey dude", "hey bro", "hey buddy", "hey pal",
        "hey friend", "hey mate", "hey champ", "hey chief", "hey boss", "hey captain",
        "hey partner", "hey man", "hey buddy boy", "hey amigo", "hey compadre",
        "hey homeboy", "hey homie", "hey broseph", "hey broham", "hey brosephine",
    }


def _text_tool_call(content: str) -> dict | None:
    """Parse JSON tool-call text returned by some local models."""
    try:
        payload = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    function = payload.get("function", payload)
    if not isinstance(function, dict):
        return None
    name = function.get("name")
    arguments = function.get("arguments", {})
    if not isinstance(name, str) or not isinstance(arguments, (dict, str)):
        return None
    return {"function": {"name": name, "arguments": arguments}}


def _status_was_requested(message: str) -> bool:
    return bool(re.search(
        r"\b(git\s+status|repo(?:sitory)?\s+status|working\s+tree|current\s+branch|status)\b",
        message,
        re.IGNORECASE,
    ))


def _wants_file_contents(message: str) -> bool:
    asks_to_read = re.search(r"\b(read|open|inspect|show|access|contents?)\b", message, re.IGNORECASE)
    asks_about_content = re.search(
        r"\b(what|explain|describe|summari[sz]e|tell me|mean|saying|says|contain|contains)\b",
        message,
        re.IGNORECASE,
    )
    refers_to_file = re.search(r"\b(this|that|the)\s+(file|code)\b", message, re.IGNORECASE)
    return bool(refers_to_file and (asks_to_read or asks_about_content))


def _mentioned_file(messages: list[dict]) -> str | None:
    path_pattern = re.compile(r"(?<![\w])(?:[\w.-]+[\\/])+[\w.-]+\.[A-Za-z0-9]{1,8}")
    for message in reversed(messages):
        content = message.get("content", "")
        if not isinstance(content, str):
            continue
        matches = path_pattern.findall(content)
        if matches:
            return matches[-1].replace("\\", "/")
    return None

class FridayAgent:
    '''@Author: Nischal 
    @since: 23 Sept 2026
    '''
    def __init__(self, approval_fn: ApprovalFn | None = None, state: ModelStateManager | None = None):
        # Shared by every agent in the process: model config, Ollama client and long-term memory
        self.state = state or get_state_manager()
        # This conversation's full history (capped). Never trimmed in place: each turn sends a trimmed copy
        self.history: deque[dict] = deque(maxlen=MAX_HISTORY_MESSAGES)
        config = self.state.config
        self.context = ToolContext(
            config.workspace.resolve(), config.max_file_bytes, config.shell_timeout_seconds
        )
        self.approval_fn = approval_fn
        self.tool_events = []

    @property
    def llm(self) -> LLMProvider:
        # Read through the state manager every time, so model/param updates take effect immediately
        return self.state.client

    def _finish_turn(self, user_message: str, response: str) -> str:
        self.history.append({"role": "assistant", "content": response})
        try:
            self.state.update_memory(user_prompt=user_message, llm_output=response)
        except Exception:
            # The user already has an answer; a memory write failure shouldn't take it away
            logger.exception("Failed to store the exchange in working memory")
        return response

    async def _approve(
        self, tool: str, arguments: dict, risk_level: str = "R1"
    ) -> bool:
        """A mutating tool runs only if a human approves it.

        With no approval channel there is nobody to ask, so the answer is no.
        Legacy 2-argument approval functions are still called with (tool, arguments).
        """
        if self.approval_fn is None:
            return False
        try:
            params = [
                p
                for p in inspect.signature(self.approval_fn).parameters.values()
                if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL)
            ]
            positional = [p for p in params if p.kind != p.VAR_POSITIONAL]
            accepts_risk = len(positional) >= 3 or len(positional) != len(params)
        except (TypeError, ValueError):
            accepts_risk = True
        if accepts_risk:
            return await self.approval_fn(tool, arguments, risk_level)  # type: ignore[call-arg]
        return await self.approval_fn(tool, arguments)  # type: ignore[call-arg]

    def _active_model_info(self) -> tuple[str, str]:
        try:
            entry = self.state.selector.active()
            return entry.id, entry.provider
        except Exception:
            return self.state.config.ollama_model, "ollama"

    def _audit(
        self,
        *,
        tool: str,
        decision_obj: PermissionDecision,
        decision: str,
        status: str,
        arguments: dict,
        tool_call_id: str | None = None,
        output: str | None = None,
        detail: str | None = None,
    ) -> bool:
        model_id, provider = self._active_model_info()
        entry: dict = {
            "tool": tool,
            "tool_call_id": tool_call_id,
            "risk_level": str(decision_obj.risk_level),
            "decision": decision,
            "status": status,
            "model": model_id,
            "provider": provider,
            "arguments": redact_arguments(tool, arguments or {}),
        }
        if output is not None:
            entry["output"] = summarize_output(output)
        if detail:
            entry["detail"] = detail
        try:
            return self.state.audit_log.append(entry)
        except Exception:
            logger.exception("Failed to write audit log entry for tool %s", tool)
            return False

    async def _run_tool(self, name: str, arguments: dict, tool_call_id: str | None = None) -> str:
        arguments = arguments or {}
        decision = classify(name, arguments)
        tool_fn = TOOL_FUNCTIONS.get(name)
        is_pc_tool = name in PC_TOOL_NAMES

        if tool_fn is None and not is_pc_tool:
            self._audit(tool=name, decision_obj=decision, decision="refused", status="refused",
                        arguments=arguments, tool_call_id=tool_call_id, detail="unknown tool")
            return f"Unknown tool: {name}"

        if decision.action == "refuse":
            self._audit(tool=name, decision_obj=decision, decision="refused", status="refused",
                        arguments=arguments, tool_call_id=tool_call_id, detail=decision.reason)
            return f"Action refused (R3): {decision.reason}"

        if decision.requires_approval:
            approval_args = dict(arguments)
            if name in ("write_file", "create_file", "edit_file", "rename_file", "delete_file"):
                from app.tools.files import preview_file_change

                diff_preview = preview_file_change(self.context, name, arguments)
                if diff_preview:
                    approval_args["diff_preview"] = diff_preview
            try:
                approved = await self._approve(name, approval_args, str(decision.risk_level))
            except asyncio.CancelledError:
                self._audit(tool=name, decision_obj=decision, decision="cancelled", status="cancelled",
                            arguments=arguments, tool_call_id=tool_call_id, detail="cancelled while awaiting approval")
                raise
            if not approved:
                self._audit(tool=name, decision_obj=decision, decision="denied", status="denied",
                            arguments=arguments, tool_call_id=tool_call_id, detail="not_approved")
                return "Action denied: the user did not approve this tool call."
            # Fail closed: an R1/R2 call with no audit record does not execute.
            if not self._audit(tool=name, decision_obj=decision, decision="approved", status="approved",
                               arguments=arguments, tool_call_id=tool_call_id):
                return "Action denied: audit log unavailable, so the tool call was not executed."

        try:
            if is_pc_tool:
                output = await get_device_hub().execute(name, arguments)
            elif name == "run_shell":
                output = await self._run_shell(arguments)
            elif name in ("run_tests", "run_lint", "run_build"):
                from app.tools.dev import resolve_dev_command

                kind = name.removeprefix("run_").rstrip("s")  # test | lint | build
                cmd = resolve_dev_command(self.context, kind, str(arguments.get("command", "")))
                output = await self._run_shell({"command": cmd})
            else:
                output = await asyncio.to_thread(tool_fn, self.context, **arguments)
            status_word = "executed"
        except asyncio.CancelledError:
            self._audit(
                tool=name,
                decision_obj=decision,
                decision="approved" if decision.requires_approval else "allowed",
                status="cancelled",
                arguments=arguments,
                tool_call_id=tool_call_id,
                detail="turn cancelled during execution",
            )
            raise
        except (ToolError, OSError, TimeoutError, ValueError, TypeError, RuntimeError) as exc:
            output = f"Tool error: {exc}"
            status_word = "failed"

        self._audit(
            tool=name,
            decision_obj=decision,
            decision="approved" if decision.requires_approval else "allowed",
            status=status_word,
            arguments=arguments,
            tool_call_id=tool_call_id,
            output=output,
        )
        return output

    async def _run_shell(self, arguments: dict) -> str:
        """Run the approved shell command without blocking the event loop; cancel kills the tree."""
        from app.tools.process_runner import run_command_async

        command = str(arguments.get("command", ""))
        return await run_command_async(
            command,
            cwd=self.context.workspace,
            timeout=self.context.shell_timeout_seconds,
            env=shell_environment(),
            shell=True,
        )

    async def chat(self, user_message: str) -> str:
        self.tool_events = []
        self.history.append({"role": "user", "content": user_message})
        # A trimmed copy that fits num_ctx; self.history itself keeps everything
        messages = self.state.trim_context(
            [{"role": "system", "content": SYSTEM_PROMPT}, *self.history]
        )


        if _wants_file_contents(user_message):
            path = _mentioned_file(list(self.history))
            if path:
                args = {"path": path}
                # Through _run_tool like every other call: secret files are refused (R3) here too.
                output = await self._run_tool("read_file", args, tool_call_id="synthetic_read_file")
                self.tool_events.append(
                    {
                        "tool": "read_file",
                        "risk_level": str(classify("read_file", args).risk_level),
                        "arguments": args,
                        "output": output,
                    }
                )
                followup = [
                    *messages,
                    {
                        "role": "assistant",
                        "tool_calls": [
                            {"id": "synthetic_read_file", "function": {"name": "read_file", "arguments": args}}
                        ],
                    },
                    {"role": "tool", "tool_call_id": "synthetic_read_file", "content": output},
                    {"role": "system", "content": "Answer the user's question using the file content just read. Confirm access plainly; do not ask the user to paste a file you have read."},
                ]
                result = await self.llm.chat(followup, tools=None)
                response = self._normalize_reply(result).text
                return self._finish_turn(user_message, response)

        active_tools = select_tools_for_message(user_message)
        for _ in range(self.state.config.max_tool_iterations):
            result = await self.llm.chat(messages, tools=active_tools)
            reply = self._normalize_reply(result)
            if not reply.tool_calls:
                return self._finish_turn(user_message, reply.text)

            messages.append(
                {
                    "role": "assistant",
                    "content": reply.text,
                    "tool_calls": [
                        {
                            "id": call.id,
                            "function": {"name": call.name, "arguments": call.arguments},
                        }
                        for call in reply.tool_calls
                    ],
                }
            )

            for call in reply.tool_calls:
                output = await self._run_tool(call.name, call.arguments, tool_call_id=call.id)
                self.tool_events.append(
                    {
                        "tool": call.name,
                        "risk_level": str(classify(call.name, call.arguments).risk_level),
                        "arguments": call.arguments,
                        "output": output,
                    }
                )
                messages.append(
                    {"role": "tool", "tool_call_id": call.id, "content": output}
                )

        return "I stopped after the maximum tool iterations."

    @staticmethod
    def _normalize_reply(result: Response | dict) -> Response:
        """Accept either a provider Response or a raw Ollama-style dict (for legacy stubs)."""
        if isinstance(result, Response):
            return result
        assistant = result.get("message", {})
        text = (assistant.get("content") or "").strip()
        raw_calls = assistant.get("tool_calls") or []
        tool_calls: list[ToolCall] = []
        for idx, call in enumerate(raw_calls):
            fn = call.get("function", {})
            name = fn.get("name", "")
            arguments = fn.get("arguments") or {}
            if isinstance(arguments, str):
                try:
                    decoded = json.loads(arguments)
                    arguments = decoded if isinstance(decoded, dict) else {}
                except json.JSONDecodeError:
                    arguments = {}
            call_id = str(call.get("id") or f"call_{idx}")
            tool_calls.append(ToolCall(id=call_id, name=name, arguments=arguments))
        return Response(text=text, tool_calls=tool_calls)
