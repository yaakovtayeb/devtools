"""Factory benchmarks: tasks captured from merged, human-approved PRs (spec ``tasks/005``).

A **task version** pairs an issue thread (the prompt) with the PR that closed it: the PR's
non-test changes are the reference solution (``gold.patch``), its test changes decide whether a
rerun solved the task (``test.patch``). Capture validates a version by running the tests in three
states (``base``, ``tests``, ``gold``) three times each and derives FAIL_TO_PASS / PASS_TO_PASS.

Layout:

* :mod:`~strandly.bench.model` — ids, statuses, per-repo profiles (test path rules, setup steps).
* :mod:`~strandly.bench.paths` — glob test path rules and changed-file classification.
* :mod:`~strandly.bench.eligibility` — which merged PRs may become tasks, with a reason.
* :mod:`~strandly.bench.validation` — JUnit parsing and the FAIL_TO_PASS / PASS_TO_PASS verdict.
* :mod:`~strandly.bench.prompt` — the issue thread as the agent's prompt, plus leak warnings.
* :mod:`~strandly.bench.store` — the benchmarks DynamoDB table and the S3 artifacts.
* :mod:`~strandly.bench.github` — reading a PR and its issue thread.
* :mod:`~strandly.bench.capture` — the capture pipeline (runs in the agent runtime, no model).

Everything except :mod:`~strandly.bench.capture` is standard library + boto3 only, because the
dashboard API Lambda imports it too.
"""
