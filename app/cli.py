import asyncio
import json

from app.services.agent import FridayAgent


class FRIDAYCLI:
    ''' A class for CLI interaction with the friday agent
    @owner: Nischal Sharma
    @since : 23 sept 2026
    '''
    def __init__(self):
        self.agent = FridayAgent(approval_fn=self.approval_prompt)

    async def approval_prompt(
        self, tool: str, arguments: dict, risk_level: str = "R1"
    ) -> bool:
        """Ask the operator at the terminal. Anything but an explicit yes is no."""
        print("\n[FRIDAY APPROVAL REQUIRED]")
        print(f"Tool: {tool}  Risk: {risk_level}")
        print(json.dumps(arguments, indent=2))
        # input() blocks; keep it off the event loop so the agent stays responsive.
        answer = await asyncio.to_thread(input, "\nApprove? [y/N]: ")
        return answer.strip().lower() in {"y", "yes"}


async def main():
    cli = FRIDAYCLI()
    state = cli.agent.state
    active = state.selector.active()
    print("FRIDAY is online and ready to assist you")
    print("Model:", f"{active.label} ({active.id}, provider={active.provider})")
    if active.is_local:
        print("Ollama:", state.config.ollama_base_url)
    else:
        print(f"NOTE: cloud model active — prompts, file contents and tool outputs are sent to {active.provider}.")
    print("Workspace:", cli.agent.context.workspace)
    print("Type '/models' to list models, '/model <id>' to switch, or 'exit' to quit.")

    try:
        data = await cli.agent.llm.health()
        if active.is_local:
            models = {item.get("name") for item in data.get("models", [])}
            if state.config.ollama_model not in models:
                print(f"\nWARNING: model '{state.config.ollama_model}' is not installed locally.")
                print(f"Run: ollama pull {state.config.ollama_model}")
    except Exception as exc:
        print(f"\nWARNING: active provider '{active.provider}' health check failed.")
        if active.is_local:
            print("Start Ollama and make sure its local API is available at 127.0.0.1:11434")
        print("Details:", exc)

    while True:
        try:
            user = (await asyncio.to_thread(input, "\nYou > ")).strip()
        except (KeyboardInterrupt, EOFError):
            break

        if not user:
            continue
        if user.lower() in {"exit", "quit"}:
            break
        if user.lower() == "/models":
            active_id = state.selector.active().id
            for entry in state.registry.list_models(include_deprecated=False):
                marker = "*" if entry.id == active_id else " "
                key_note = "local" if not entry.requires_key else (
                    "key set" if state.selector.has_key_for(entry.id) else "no key"
                )
                print(f" {marker} {entry.id:28} {entry.label:22} [{entry.provider}, {key_note}]")
            continue
        if user.lower().startswith("/model "):
            target = user.split(None, 1)[1].strip()
            try:
                entry = state.set_active_model(target)
                print(f"\nFRIDAY > Switched active model to {entry.label} ({entry.id}).")
            except Exception as exc:
                print(f"\nFRIDAY ERROR > {exc}")
            continue

        try:
            answer = await cli.agent.chat(user)
            print("\nFRIDAY >", answer)
        except Exception as exc:
            print("\nFRIDAY ERROR >", exc)


if __name__ == "__main__":
    asyncio.run(main())
