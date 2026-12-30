/**
 * The mock data source's benchmarks: an in-memory copy of `strandly/bench/store.py` + the routes in
 * `dashboard/api/benchmarks_api.py`. Each read advances queued captures one step
 * (queued → capturing → validating → ready) so the page's live status is visible without a backend.
 */
import { ApiError } from "./errors";
import type {
  BenchCreateItem,
  BenchCreateResult,
  BenchDetail,
  BenchList,
  BenchRunList,
  BenchStatus,
  BenchTaskSummary,
  BenchVersion,
  BenchVersionSummary,
} from "./types";
import { taskIdFor } from "../features/benchmarks/data";

export const MOCK_BENCH_REPO = "example-org/example-repo";
const RULES = ["tests/**", "web/**/*.test.{mjs,ts,tsx,js}", "web/test/**"];
const NEXT: Partial<Record<BenchStatus, BenchStatus>> = { queued: "capturing", capturing: "validating", validating: "ready" };
const RETENTION_MS = 29 * 24 * 3600 * 1000;

const clone = <T>(v: T): T => JSON.parse(JSON.stringify(v)) as T;

function summarize(v: BenchVersion): BenchVersionSummary {
  const { task_id, version, repo, pr_number, pr_url, issue_number, title, status, invalid_reason, counts, warnings, created_by, created_at, updated_at, merged_at } = v;
  return { task_id, version, repo, pr_number, pr_url, issue_number, title, status, invalid_reason, counts, warnings, created_by, created_at, updated_at, merged_at };
}

function seed(): { tasks: BenchTaskSummary[]; versions: BenchVersion[] } {
  const ready: BenchVersion = {
    task_id: taskIdFor(MOCK_BENCH_REPO, 11),
    version: 1,
    repo: MOCK_BENCH_REPO,
    pr_number: 11,
    pr_url: `https://github.com/${MOCK_BENCH_REPO}/pull/11`,
    issue_number: 10,
    title: "Add a SageMaker image generator",
    status: "ready",
    counts: { tests: 341, f2p: 15, p2p: 326, flaky: 0 },
    warnings: ["thread mentions PR #11"],
    created_by: "example-maintainer",
    created_at: "2026-12-29T10:00:00Z",
    merged_at: "2026-12-20T09:00:00Z",
    base_commit: "4f2c1d0e9b8a7c6d5e4f3a2b1c0d9e8f7a6b5c4d",
    test_files: ["tests/test_sagemaker_image_generator.py", "web/src/SageMakerPicker.test.tsx"],
    source_files: ["vimax/generators/sagemaker.py", "web/src/SageMakerPicker.tsx"],
    f2p: ["py::tests.test_sagemaker_image_generator.TestSageMaker::test_generates"],
    p2p: [],
    flaky_excluded: [],
    tests_inline: true,
    artifacts_prefix: "s3://example-bucket/benchmarks/bench-example-org-example-repo-pr11/v1/",
    test_path_rules: RULES,
    setup_steps: ["uv sync --frozen --group dev", "(cd web && npm ci)"],
  };
  const invalid: BenchVersion = {
    ...clone(ready),
    task_id: taskIdFor(MOCK_BENCH_REPO, 7),
    pr_number: 7,
    pr_url: `https://github.com/${MOCK_BENCH_REPO}/pull/7`,
    issue_number: 6,
    title: "Astra Responses API",
    status: "invalid",
    invalid_reason: "no FAIL_TO_PASS tests",
    counts: { tests: 330, f2p: 0, p2p: 330, flaky: 0 },
    warnings: [],
    created_at: "2026-12-28T10:00:00Z",
    artifacts_prefix: "s3://example-bucket/benchmarks/bench-example-org-example-repo-pr7/v1/",
  };
  const versions = [ready, invalid];
  const tasks = versions.map((v) => ({
    task_id: v.task_id,
    repo: v.repo,
    pr_number: v.pr_number,
    latest_version: v.version,
    created_at: v.created_at,
    latest: summarize(v),
  }));
  return { tasks, versions };
}

export class MockBenchmarks {
  private tasks: BenchTaskSummary[];
  private versions: BenchVersion[];
  isAdmin = true;

  constructor() {
    const s = seed();
    this.tasks = s.tasks;
    this.versions = s.versions;
  }

  private tick(): void {
    for (const v of this.versions) {
      const next = NEXT[v.status];
      if (!next) continue;
      v.status = next;
      v.updated_at = new Date().toISOString();
      if (next === "ready") v.counts = { tests: 12, f2p: 2, p2p: 10, flaky: 0 };
    }
    for (const t of this.tasks) {
      const latest = this.versions.find((v) => v.task_id === t.task_id && v.version === t.latest_version);
      t.latest = latest ? summarize(latest) : null;
    }
  }

  private requireAdmin(): void {
    if (!this.isAdmin) throw new ApiError("portal admins only", 403);
  }

  private task(taskId: string): BenchTaskSummary {
    const t = this.tasks.find((x) => x.task_id === taskId);
    if (!t) throw new ApiError("task not found", 404);
    return t;
  }

  list(opts: { archived?: boolean } = {}): BenchList {
    this.tick();
    const items = this.tasks
      .filter((t) => opts.archived || !t.archived_at)
      .sort((a, b) => b.created_at.localeCompare(a.created_at));
    return { items: clone(items), viewer: { is_admin: this.isAdmin, login: "example-maintainer" }, repos: { [MOCK_BENCH_REPO]: { test_path_rules: RULES } } };
  }

  get(taskId: string): BenchDetail {
    this.tick();
    const task = this.task(taskId);
    const versions = this.versions.filter((v) => v.task_id === taskId).sort((a, b) => b.version - a.version);
    return { task: clone(task), versions: clone(versions), viewer: { is_admin: this.isAdmin } };
  }

  create(items: BenchCreateItem[]): BenchCreateResult[] {
    this.requireAdmin();
    if (!items.length || items.length > 10) throw new ApiError("between 1 and 10 PRs per request", 400);
    const now = new Date().toISOString();
    return items.map((item) => {
      const taskId = taskIdFor(item.repo, item.pr_number);
      let task = this.tasks.find((t) => t.task_id === taskId);
      const version = (task?.latest_version ?? 0) + 1;
      const record: BenchVersion = {
        task_id: taskId,
        version,
        repo: item.repo,
        pr_number: item.pr_number,
        pr_url: `https://github.com/${item.repo}/pull/${item.pr_number}`,
        status: "queued",
        interface_notes: item.interface_notes ?? "",
        created_by: "example-maintainer",
        created_at: now,
        test_path_rules: RULES,
        artifacts_prefix: `s3://example-bucket/benchmarks/${taskId}/v${version}/`,
      };
      this.versions.push(record);
      if (!task) {
        task = { task_id: taskId, repo: item.repo, pr_number: item.pr_number, latest_version: version, created_at: now, latest: null };
        this.tasks.push(task);
      }
      task.latest_version = version;
      task.latest = summarize(record);
      return { task_id: taskId, version, status: "queued" as const };
    });
  }

  archive(taskId: string): BenchTaskSummary {
    this.requireAdmin();
    const t = this.task(taskId);
    const busy = this.versions.find((v) => v.task_id === taskId && NEXT[v.status]);
    if (busy) throw new ApiError(`${taskId} v${busy.version} is still ${busy.status}`, 409);
    t.archived_at ??= new Date().toISOString();
    t.archived_by ??= "example-maintainer";
    return clone(t);
  }

  restore(taskId: string): BenchTaskSummary {
    this.requireAdmin();
    const t = this.task(taskId);
    if (t.archived_at && Date.now() - Date.parse(t.archived_at) >= RETENTION_MS) {
      throw new ApiError(`${taskId} was archived on ${t.archived_at}; its artifacts are gone`, 409);
    }
    delete t.archived_at;
    delete t.archived_by;
    return clone(t);
  }

  runs(): BenchRunList {
    return { items: [], viewer: { is_admin: this.isAdmin } };
  }
}
