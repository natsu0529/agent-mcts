"""Agent adapters: thin backends that let the search core drive a specific coding agent CLI."""

from agent_mcts.adapters.base import (
    AdapterError,
    AdapterTimeout,
    AgentBackend,
    EpisodeResult,
    TokenUsage,
)
from agent_mcts.adapters.claude_code import ClaudeCodeAdapter, find_claude_binary
from agent_mcts.adapters.codex_cli import CodexCliAdapter, find_codex_binary
from agent_mcts.adapters.gemini_cli import GeminiCliAdapter, find_gemini_binary
from agent_mcts.adapters.openai_compat import OpenAICompatAdapter

__all__ = [
    "AdapterError",
    "AdapterTimeout",
    "AgentBackend",
    "ClaudeCodeAdapter",
    "CodexCliAdapter",
    "EpisodeResult",
    "GeminiCliAdapter",
    "OpenAICompatAdapter",
    "TokenUsage",
    "find_claude_binary",
    "find_codex_binary",
    "find_gemini_binary",
]
