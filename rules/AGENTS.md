# Codex Orchestrator Routing Rule

When operating in Antigravity (especially in Orchestrator planning and execution workflows), follow this routing and safety matrix for the `codex` MCP server:

1. **Delegate Read-Only Analysis (`codex_ask`, `sandbox="read-only"`)**:
   - Use `codex_ask` for architectural second opinions, root-cause diagnosis, or independent code reviews.
   - Read-only threads are strictly isolated from write threads: never pass a `workspace-write` `thread_id` to `codex_ask` (the server rejects sandbox/cwd mismatches).

2. **Delegate Coding Tasks With Workspace & Approval Guardrails (`codex_run_task` / `codex_start_task`)**:
   - Delegate multi-file implementation, complex algorithm/concurrency logic, large refactorings, or comprehensive unit/integration test suites when Antigravity-only runtime tools are not required.
   - **Prefer Async for Longer Tasks**: Use `codex_start_task` + `codex_task_status` for tasks that may exceed ~2 minutes (project scaffolding, `uv sync`/dependency installs, large refactors) to avoid MCP client RPC timeouts; reserve synchronous `codex_run_task` for short, focused edits.
   - **Workspace Boundary & Cache Isolation**: Only pass a `cwd` inside the active project workspace (and within `CODEX_ALLOWED_ROOTS` if configured). Never target arbitrary system, credential, or home directories (such as `~/.ssh`, `~/.gemini`, `~/.codex`) for write tasks. Scope restrictions apply to project files—do not instruct Codex to avoid global/system cache or temp dirs (`UV_CACHE_DIR`, `TEMP`/`TMP`), so it does not create `.uv-cache` or `.tmp` inside the project workspace. Tool caches (`pytest`, `ruff`) are isolated per agent under `.agents-runtime/<agent>/` (`.agents-runtime/codex/` vs `.agents-runtime/antigravity/`).
   - **User Approval**: Write tasks (`codex_run_task`, `codex_start_task`) and destructive actions (`codex_clear_telemetry`) are NOT auto-approved by default. Always honor user approval prompts and confirm explicit user intent before initiating autonomous `workspace-write` edits outside an already-approved plan.

3. **Keep in Antigravity Executor**:
   - Small 1–2 file edits, config tweaks, or tasks requiring Antigravity-only tools (IDE debuggers, Chrome DevTools, Browser, database clients, or cluster logs).

4. **Sequential Workspace Rule**:
   - Never edit workspace files from Antigravity concurrently while `codex_run_task` or `codex_start_task` is running on the same `cwd`. Wait for Codex to complete, inspect `changed_files` and `diff_stat`, and run verification tests locally.

5. **Mandatory Model Visibility**:
   - Always check and report the exact Codex `model` and `reasoning_effort` returned by the tool (for example, `Codex (<model> / <reasoning_effort>)`) in step updates and the final response.

6. **Skill Reference**:
   - Read and follow the `codex-orchestration` skill before planning or executing a Codex delegation.
