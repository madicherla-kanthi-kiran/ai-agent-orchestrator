.PHONY: test demo benchmark examples check
test:
	python -m pytest tests -q
demo:
	python demo.py
benchmark:
	python benchmarks/run_benchmark.py
examples:
	python examples/approval_flow.py
	python examples/custom_tool.py
check: test examples benchmark
