.PHONY: help run lint format test test-integration evaluate upload-prompts upload-dataset

# Extra words after these targets are arguments for the command, not Make targets.
#   make evaluate -- --source local
#   make evaluate ARGS="--source local"
PASSTHROUGH := evaluate upload-prompts
ifneq ($(filter $(PASSTHROUGH),$(MAKECMDGOALS)),)
  $(eval $(filter-out $(PASSTHROUGH),$(MAKECMDGOALS)):;@:)
endif

help:
	@echo "From apps/langgraph-server:"
	@echo "  make run                     Start the agent on :8080 (needs Postgres)"
	@echo "  make lint                    Ruff checks"
	@echo "  make format                  Ruff format"
	@echo "  make test                    Unit tests"
	@echo "  make test-integration        Live search tests (Postgres and an OpenAI key)"
	@echo "  make evaluate                Run the evals (Langfuse dataset if reachable, else local)"
	@echo "  make evaluate -- --source local"
	@echo "  make upload-prompts          Push the prompts to Langfuse"
	@echo "  make upload-dataset          Push the eval dataset to Langfuse"

run:
	uv run support-agent

lint:
	uv run ruff check .

format:
	uv run ruff format .

test:
	uv run pytest -q -m "not integration"

test-integration:
	RUN_INTEGRATION=1 uv run pytest -q -m integration

evaluate:
	uv run python -m support_agent.evals.run $(ARGS) $(filter-out $(PASSTHROUGH),$(MAKECMDGOALS))

upload-prompts:
	uv run python -m support_agent.prompt.upload $(ARGS) $(filter-out $(PASSTHROUGH),$(MAKECMDGOALS))

upload-dataset:
	uv run python -m support_agent.evals.upload_dataset
