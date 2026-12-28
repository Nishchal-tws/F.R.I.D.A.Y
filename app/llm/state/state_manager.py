from pathlib import Path
import json
import logging
import os

from app.core.config import ModelSettings
from app.llm.keys.selector import ModelSelector
from app.llm.keys.store import EnvKeyStore, KeyStore
from app.llm.memory.manager import MemoryManager
from app.llm.providers.base import LLMProvider
from app.llm.providers.model_registry import ModelEntry, ModelRegistry
from app.services.audit import AuditLog

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

model_config_path = os.getenv('MODEL_CONFIG_PATH')
class ModelStateManager:

    def __init__(
        self,
        config_path: Path | str | None = model_config_path,
        memory: MemoryManager | None = None,
        registry: ModelRegistry | None = None,
        key_store: KeyStore | None = None,
        audit_log: AuditLog | None = None,
    ):

        self.config_path = config_path
        self.config = self.load_config()
        self.registry = registry or ModelRegistry.default()
        self.key_store = key_store or EnvKeyStore()
        self.audit_log = audit_log or AuditLog()
        self.selector = ModelSelector(self.registry, self.key_store, self.config)
        self._restore_active_model()
        self.client: LLMProvider = self.init_client()
        self.memory = self.init_memory(memory)

    def _restore_active_model(self) -> None:
        """Restore the persisted active_model if it exists and has a key; otherwise stay on default."""
        target = self.config.active_model
        if not target or target == self.registry.active().id:
            return
        try:
            self.selector.set_active(target)
        except (KeyError, Exception) as exc:
            logging.warning(
                f"Could not restore persisted active_model '{target}' ({exc}); using '{self.registry.active().id}'."
            )

    def load_config(self) -> ModelSettings:
        
        try:
            with open(self.config_path, "r") as f:
                config = ModelSettings(**json.load(f))
            
            logging.info(f'Model {config.ollama_model} is loaded successfully')
            return config
        
        except FileNotFoundError:
            logging.error(f"The file was not found!")
        
        except json.JSONDecodeError:
            logging.error(f"The file {self.config_path} was corrupted or is not valid JSON")
        
        except Exception as e:
            logging.error(f"An unexpected error occurred {e}")
        
        default_config = ModelSettings()
        logging.info(f"using default model config which is {default_config.ollama_model} with temperature {default_config.temperature} and Model context length {default_config.num_ctx}")
        return default_config
    
    def init_client(self) -> LLMProvider:
        return self.selector.resolve()

    def set_active_model(self, model_id: str) -> ModelEntry:
        """Switch the active model after verifying its API key (if required), and persist the choice."""
        entry = self.selector.set_active(model_id)
        self.config = self.config.model_copy(update={"active_model": entry.id})
        self.selector.settings = self.config
        self.client = self.selector.resolve()
        if self.config_path:
            self.save_config()
        logging.info(f"Active model switched to {entry.id} ({entry.provider})")
        return entry

    def update_client_params(self, **kwargs) -> ModelSettings:

        # Only catches typos / non-existent fields — partial updates are fine
        unknown = set(kwargs) - set(ModelSettings.model_fields)
        if unknown:
            raise ValueError(f"Unknown model settings: {', '.join(sorted(unknown))}")

        # Start from the full current config and overlay only the provided keys;
        # rebuilding through the constructor makes pydantic validate the new values
        updated_config = ModelSettings(**{**self.config.model_dump(), **kwargs})

        # Build the client first: it raises on a remote URL / cloud model, and then nothing has changed
        candidate_selector = ModelSelector(self.registry, self.key_store, updated_config)
        new_client = candidate_selector.resolve()
        self.config = updated_config
        self.selector = candidate_selector
        self.client = new_client
        self.save_config()

        logging.info(f"Model settings updated: {', '.join(f'{k}={v}' for k, v in kwargs.items())}")
        return self.config

    def save_config(self) -> None:

        config_path = Path(self.config_path)
        config_path.parent.mkdir(parents=True, exist_ok=True)

        # Write to a temp file then swap, so a crash mid-write can't corrupt the config
        tmp_path = config_path.with_suffix(config_path.suffix + ".tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(self.config.model_dump(mode="json"), f, indent=4)
        tmp_path.replace(config_path)

        logging.info(f"Model config saved to {config_path}")

    
    def init_memory(self, memory: MemoryManager | None = None) -> MemoryManager:
        """Attach long-term memory: open the DB, make sure soul.md/procedures.md exist, start the purge loop."""
        memory = memory or MemoryManager()

        try:
            memory.create_procedure_and_soul()
            logging.info("Created procedures.md and soul.md")
        except FileExistsError:
            pass  # normal on every start after the first

        memory.start_periodic_prune()
        return memory

    def update_memory(
        self,
        user_prompt: str,
        llm_output: str | None,
        keywords: list[str] | None = None,
        importance: float = 0.5,
    ) -> str:
        """Store one finished exchange in working memory; returns the new WorkingMemory id."""
        return self.memory.add_to_working_mem(
            user_prompt=user_prompt,
            llm_output=llm_output,
            keywords=keywords,
            importance=importance,
        )

    def trim_context(self, messages: list[dict]) -> list[dict]:
        """
        Return a copy of `messages` with the oldest conversation messages dropped until the
        prompt fits in num_ctx. The input list is not modified, and nothing in the DB is touched.

        System messages and the newest message are always kept. Tokens are estimated at
        ~4 characters each, which is close enough for English text with Ollama tokenizers.
        """
        num_ctx = self.config.num_ctx
        # Leave room for the reply: num_predict if it is capped, otherwise a quarter of the window
        reserve = self.config.num_predict if self.config.num_predict > 0 else num_ctx // 4
        budget = max(num_ctx - reserve, 0)

        def estimate(message: dict) -> int:
            return len(str(message.get("content") or "")) // 4 + 4  # +4 for role/formatting overhead

        system = [m for m in messages if m.get("role") == "system"]
        rest = [m for m in messages if m.get("role") != "system"]
        total = sum(estimate(m) for m in system + rest)

        while len(rest) > 1 and total > budget:
            total -= estimate(rest.pop(0))

        # Never start the history mid-exchange with an assistant reply whose question was dropped
        while len(rest) > 1 and rest[0].get("role") != "user":
            rest.pop(0)

        return system + rest

    def shutdown(self) -> None:
        self.memory.stop_periodic_prune()


_state_manager: ModelStateManager | None = None


def get_state_manager() -> ModelStateManager:
    """The process-wide ModelStateManager: one client config, one DB engine, one prune thread."""
    global _state_manager
    if _state_manager is None:
        _state_manager = ModelStateManager(model_config_path)
    return _state_manager