# A multi-agent OpenCode template

Fork this repository to start a new OpenCode project.

**Remove `README.md`, edit `SPEC.md`, and commit before starting the agents.**

The following was the original prompt to Claude Fable 5.2 (max) to generate the other files (which were then refined manually):

---

I want you to write me `AGENTS.md`, `.opencode/agents/orchestrator.md`, and `.opencode/agents/worker.md` for my multi-agent OpenCode setup.

I use OpenCode v2.4.5 in a sandbox in YOLO mode with full internet access; the only denied command is `git push`.

The orchestrator uses `openai/gpt-6.2-sol` (defined as `gateway/orchestrator#medium` in `.opencode/opencode.jsonc`) with `reasoning_effort=medium`. The worker uses a local `unsloth/Qwen4-35B-A3B-GGUF:UD-IQ4_XS` (defined as `local/worker#high`) with `reasoning_effort=high` and a 64k context. In order to reduce paid token spending, I want to use my local LLM for any work it can handle reliably.

I want to do autonomous development in long runs with little manual intervention aside from `SPEC.md` updates. After receiving a prompt from the user, if the orchestrator thinks the specification has significant mistakes or gaps with no obvious defaults, it may ask the user follow-up questions before spawning subagents or doing other time-consuming things. The orchestrator should tell the user when there are no further questions (or if there were no questions to begin with).

Keep the three files reasonably brief. Avoid writing things that are too obvious to the LLMs. Avoid vague clauses that don't serve a specific purpose. Avoid adding multiple instructions that serve the same purpose. If an instruction applies to both agents, consider putting it in `AGENTS.md` instead of the other two files.

Make the separation of responsibilities clear and efficient for my purposes. The agents should talk to each other in a clear and direct way.

If you think the agents may forget about security or reliability, remind them about it.

Allow occasional cleanups and refactors as separate jobs without changing behavior or interfaces. The project should stay maintainable and easily readable for a human.

The orchestrator should make commits as a user "OpenCode Agent" with an email `opencode-agent[bot]@users.noreply.github.com`.

Consider different ways the workflow may go, including complicated ones, such as repeated failure loops, specification gaming, and anything else you can think of. Think about whether these two agents would be capable of getting out of such problems given your instructions only, without my intervention.

---

A follow-up prompt may include this line:

> You don't need to make an edit for each of my questions; make your own decisions and explain them to me. If you decide to update any of these three files, don't bloat them. Don't add details only to explain something to me - it's the agents who need to read them. Don't rewrite things that are already OK; it would mess with the diff. Feel free to move clauses between the files if you want to change their scope.
